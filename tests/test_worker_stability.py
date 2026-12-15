"""D1/D2/D14 regressions: lease grace, active background actions, terminal roots,
claim filtering, projection cleanup, incremental stale-flow sweep, graph cache."""
from __future__ import annotations

import fcntl
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from types import MethodType, SimpleNamespace

from partner.event_fabric.flows import EventFlowState, EventFlowStore
from partner.index.job_repository import init as init_jobs
from partner.index.sqlite_base import get_connection
from partner.kernel.jobs import JobRecord
from partner.kernel.tasks import TaskGraph
from partner.orchestration.job_bridge import JobTaskBridge
from partner.orchestration.scheduler import TaskScheduler
from partner.orchestration.task_store import JsonTaskStore
from partner.runtime.background_actions import identity
from partner.runtime.worker_sweeps import SweepMixin
from partner.runtime.worker_taskgraph import (
    _close_projection_nodes,
    _scheduler_task_claimable,
)
from partner.web.executor import recover_stale_jobs

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _job(**overrides) -> JobRecord:
    data = {"job_id": "job_stability", "status": "queued", "request": "r",
            "flow_id": "flow_stability", "flow_type": "project_iteration",
            "channel": "web", "created_at": _now_iso(), "updated_at": _now_iso()}
    data.update(overrides)
    return JobRecord(**data)


def _write_job(jobs_dir: Path, job: JobRecord) -> Path:
    jobs_dir.mkdir(parents=True, exist_ok=True)
    path = jobs_dir / f"{job.job_id}.json"
    path.write_text(json.dumps(job.to_dict(), ensure_ascii=False), encoding="utf-8")
    return path


def _make_worker(root: Path, jobs_dir: Path, *, store=None, scheduler=None,
                 bridge=None) -> SimpleNamespace:
    from partner.runtime.event_worker import EventWorker

    store = store or JsonTaskStore(root)
    scheduler = scheduler or TaskScheduler(store, worker_id="w-test")
    bridge = bridge or JobTaskBridge(root, store=store)
    worker = SimpleNamespace()
    worker.root = root
    worker.jobs_dir = jobs_dir
    worker.store = EventFlowStore(root)
    worker.instance_id = "shared-0"
    worker.shared_mode = True
    worker.scheduler_mode = True
    worker._scheduler_lease = None
    worker._scheduler_obj = scheduler
    worker._task_bridge = bridge
    worker._lock_held = None
    worker._lease_lost = False
    worker._db_lease_owner = ""
    worker._db_lease_token = None
    worker._db_lease_job_id = None
    worker._try_acquire_lock = lambda job_id: (
        setattr(worker, "_lock_held", job_id) or True)
    worker._release_claim = lambda: setattr(worker, "_lock_held", None)
    for name in ("_load_job", "_save_job", "_task_scheduler", "_task_graph_bridge",
                 "_task_status_for_job", "_claim_scheduled_job", "_finish_scheduled_job",
                 "_repair_terminal_task_graphs"):
        setattr(worker, name, MethodType(getattr(EventWorker, name), worker))
    return worker


# ---------------------------------------------------------------------------
# D1: NULL-lease grace + background-action liveness
# ---------------------------------------------------------------------------
def _mark_job(ws: Path, job_id: str, *, owner="shared-0", expiry=None,
              updated_at: float | None = None) -> None:
    conn = get_connection(init_jobs(ws).db_path)
    stamp = time.time() if updated_at is None else updated_at
    conn.execute(
        "UPDATE jobs SET status='running', lease_owner=?, lease_expiry=?, "
        "updated_at=?, current_event_id='promote' WHERE job_id=?",
        (owner, expiry, stamp, job_id),
    )
    conn.commit()


def _live_action(ws: Path, job_id: str, task_id: str = "action_live") -> Path:
    folder = ws / "state/event_runtime/background" / task_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "task.json"
    path.write_text(json.dumps({
        "task_id": task_id, "job_id": job_id, "status": "running",
        "created_at": time.time(), "deadline": time.time() + 600,
        "pid": os.getpid(), "process_start": identity(os.getpid()),
        "work": str(ws),
    }), encoding="utf-8")
    return path


def test_null_lease_recent_job_is_not_recovered(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = init_jobs(ws)
    job_id = repo.submit(project_id="p", request="r", channel="web")
    _mark_job(ws, job_id, owner=None, expiry=None, updated_at=time.time() - 10)
    assert recover_stale_jobs(ws) == 0
    assert init_jobs(ws).get(job_id)["status"] == "running"


def test_null_lease_old_job_is_recovered(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = init_jobs(ws)
    job_id = repo.submit(project_id="p", request="r", channel="web")
    _mark_job(ws, job_id, owner=None, expiry=None, updated_at=time.time() - 200)
    assert recover_stale_jobs(ws) == 1
    record = init_jobs(ws).get(job_id)
    assert record["status"] == "failed"
    assert record["error"] == "interrupted: worker lost"


def test_live_background_action_protects_old_null_lease_job(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = init_jobs(ws)
    job_id = repo.submit(project_id="p", request="r", channel="web")
    _mark_job(ws, job_id, owner=None, expiry=None, updated_at=time.time() - 200)
    action = _live_action(ws, job_id)
    assert recover_stale_jobs(ws) == 0
    assert init_jobs(ws).get(job_id)["status"] == "running"
    # Once the action is terminal, the same job is truly orphaned and reclaimed.
    row = json.loads(action.read_text())
    row["status"] = "completed"
    action.write_text(json.dumps(row), encoding="utf-8")
    assert recover_stale_jobs(ws) == 1
    assert init_jobs(ws).get(job_id)["status"] == "failed"


def test_expired_lease_job_is_still_recovered(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = init_jobs(ws)
    job_id = repo.submit(project_id="p", request="r", channel="web")
    _mark_job(ws, job_id, expiry=time.time() - 200)
    assert recover_stale_jobs(ws) == 1


# ---------------------------------------------------------------------------
# D2: terminal root task closure, claim filtering, projection cleanup
# ---------------------------------------------------------------------------
def _seed_graph(store: JsonTaskStore, job: JobRecord, *, ready_only: bool = False) -> TaskGraph:
    graph = TaskGraph.from_job_record(job)
    for task in graph.tasks.values():
        if task.status in {"pending", "blocked"} or (ready_only and task.status == "running"):
            task.transition("ready")
    graph.refresh_readiness()
    store.save_task_graph(graph)
    return graph


def test_terminal_job_root_task_is_closed_not_claimed(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    jobs_dir = root / "state/application/jobs"
    job = _job(job_id="job_terminal", status="queued")
    _write_job(jobs_dir, job)
    store = JsonTaskStore(root)
    _seed_graph(store, job, ready_only=True)
    # The Job terminalised elsewhere (e.g. recover/operator) while the root
    # task was still ready: it must be closed, never claimed/released.
    job.status = "completed"
    _write_job(jobs_dir, job)
    worker = _make_worker(root, jobs_dir, store=store)
    assert worker._claim_scheduled_job() is None
    graph = store.load_task_graph("job_terminal")
    task = graph.tasks["job_terminal"]
    assert task.status == "succeeded" and task.lease_owner == ""


def test_running_job_waiting_live_action_is_not_reclaimed_by_scheduler(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    jobs_dir = root / "state/application/jobs"
    job = _job(job_id="job_waiting", status="running", flow_id="flow_waiting")
    _write_job(jobs_dir, job)
    store = JsonTaskStore(root)
    _seed_graph(store, job, ready_only=True)
    flow_store = EventFlowStore(root)
    flow_store.save(EventFlowState(
        flow_id="flow_waiting", flow_type="project_iteration",
        definition_version="1", catalog_version="1", task_id="job_waiting",
        project_id="p", instance_id="01", status="running",
        waiting_task_id="action_live"))
    _live_action(root, "job_waiting", "action_live")
    worker = _make_worker(root, jobs_dir, store=store)
    assert worker._claim_scheduled_job() is None
    graph = store.load_task_graph("job_waiting")
    assert graph.tasks["job_waiting"].status == "ready"
    assert graph.tasks["job_waiting"].attempts == 0


def test_other_worker_job_lease_skips_task_without_release_spin(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    jobs_dir = root / "state/application/jobs"
    job = _job(job_id="job_owned", status="running")
    _write_job(jobs_dir, job)
    store = JsonTaskStore(root)
    _seed_graph(store, job, ready_only=True)
    repo = init_jobs(root)
    repo.upsert_from_record(job.to_dict(), actor="test")
    # claim the DB row for another live worker (owner string differs from worker)
    conn = get_connection(repo.db_path)
    conn.execute("UPDATE jobs SET status='running', lease_owner='other-worker', "
                 "lease_expiry=?, fencing_token=1 WHERE job_id=?",
                 (time.time() + 300, job.job_id))
    conn.commit()
    worker = _make_worker(root, jobs_dir, store=store)
    assert worker._claim_scheduled_job() is None
    graph = store.load_task_graph("job_owned")
    assert graph.tasks["job_owned"].status == "ready"
    assert graph.tasks["job_owned"].attempts == 0
    assert graph.tasks["job_owned"].lease_owner == ""


def test_projection_flow_node_is_closed_not_claimed(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    jobs_dir = root / "state/application/jobs"
    job = _job(job_id="job_proj", status="running")
    _write_job(jobs_dir, job)
    store = JsonTaskStore(root)
    graph = TaskGraph.from_job_record(job)
    graph.tasks["job_proj"].transition("running")
    graph.add_projection([{"node_id": "understand", "event_type": "x", "depends_on": []}])
    graph.refresh_readiness()
    store.save_task_graph(graph)
    worker = _make_worker(root, jobs_dir, store=store)
    projection = graph.tasks["job_proj:understand"]
    assert projection.kind == "flow" and projection.metadata.get("projection")
    assert _scheduler_task_claimable(worker, projection) is False
    # Startup repair closes leftover projection nodes instead of claiming them.
    assert _close_projection_nodes(worker, graph) >= 1
    fresh = store.load_task_graph("job_proj")
    assert fresh.tasks["job_proj:understand"].status in {"skipped", "failed", "cancelled"}
    assert fresh.tasks["job_proj:understand"].error


def test_unsupported_flow_graph_node_is_terminalised(tmp_path):
    """A flow task claimed by the generic scheduler is failed explicitly."""
    root = tmp_path / "ws"
    root.mkdir()
    jobs_dir = root / "state/application/jobs"
    job = _job(job_id="job_flow", status="running")
    _write_job(jobs_dir, job)
    store = JsonTaskStore(root)
    graph = TaskGraph.from_job_record(job)
    graph.tasks["job_flow"].transition("running")
    graph.add_projection([{"node_id": "understand", "event_type": "x", "depends_on": []}])
    graph.refresh_readiness()
    store.save_task_graph(graph)
    bridge = JobTaskBridge(root, store=store)
    worker = _make_worker(root, jobs_dir, store=store, bridge=bridge)
    task = graph.tasks["job_flow:understand"]
    # scheduler dispatch="job" refuses projection nodes; if one is ever claimed,
    # graph_node rejects kind=flow instead of crashing the worker loop.
    from partner.runtime.graph_node import execute_claimed_node
    from partner.orchestration.scheduler import TaskLease

    graph.tasks["job_flow:understand"].status = "running"
    graph.tasks["job_flow:understand"].lease_owner = "w-test"
    store.save_task_graph(graph)
    lease = TaskLease(root_job_id="job_flow", graph_id="", task_id="job_flow:understand",
                      worker_id="w-test", lease_seconds=120, task=task)
    result = execute_claimed_node(workspace=root, scheduler=worker._scheduler_obj,
                                  bridge=bridge, lease=lease, task=task)
    assert result["status"] == "failed"
    assert "unsupported step kind: flow" in result["error"]


# ---------------------------------------------------------------------------
# D14: incremental shared stale-flow sweep and graph cache
# ---------------------------------------------------------------------------
class _ReadCounter:
    def __init__(self):
        self.paths: list[str] = []

    def __call__(self, original):
        def wrapper(path, *args, **kwargs):
            self.paths.append(str(path))
            return original(path, *args, **kwargs)
        return wrapper


def _flow_worker(root: Path) -> SimpleNamespace:
    from partner.runtime.event_worker import EventWorker
    jobs_dir = root / "state/application/jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    worker = SimpleNamespace(root=root, jobs_dir=jobs_dir,
                             store=EventFlowStore(root), shared_mode=True)
    worker._load_job = MethodType(EventWorker._load_job, worker)
    return worker


def _write_flow(root: Path, flow_id: str, *, status: str, updated: float,
                job_id: str) -> Path:
    (root / "state/event_flows").mkdir(parents=True, exist_ok=True)
    path = root / "state/event_flows" / f"{flow_id}.json"
    payload = EventFlowState(
        flow_id=flow_id, flow_type="project_iteration", definition_version="1",
        catalog_version="1", task_id=job_id, project_id="p", instance_id="01",
        status=status,
        updated_at=datetime.fromtimestamp(updated, timezone.utc).isoformat(),
    ).to_dict()
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.utime(path, (updated, updated))
    return path


def _terminal_job(root: Path, job_id: str, status: str = "failed") -> None:
    jobs_dir = root / "state/application/jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    (jobs_dir / f"{job_id}.json").write_text(json.dumps(
        {"job_id": job_id, "status": status, "flow_id": "flow_x"}), encoding="utf-8")


def test_sweep_reads_unchanged_flows_once_and_reaps_only_stale(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    root.mkdir()
    now = time.time()
    _terminal_job(root, "job_old")
    old_stale = _write_flow(root, "flow_stale", status="running", updated=now - 2000,
                            job_id="job_old")
    _write_flow(root, "flow_recent", status="running", updated=now - 5, job_id="job_old")
    _write_flow(root, "flow_done", status="completed", updated=now - 5000, job_id="job_old")
    worker = _flow_worker(root)
    reads = _ReadCounter()
    original = Path.read_text
    monkeypatch.setattr(Path, "read_text", reads(original))
    assert SweepMixin._sweep_stale_flows(worker) is True
    reaped = json.loads(old_stale.read_text())
    # EventFlowState has no persisted error field; status is authoritative.
    assert reaped["status"] == "failed"
    assert json.loads((root / "state/event_flows/flow_recent.json").read_text())["status"] == "running"
    assert json.loads((root / "state/event_flows/flow_done.json").read_text())["status"] == "completed"
    flow_reads_first = [p for p in reads.paths if "/state/event_flows/" in p]
    assert any("flow_stale" in p for p in flow_reads_first)
    # Warm cache: a second sweep (after clearing the shared last-sweep stamp)
    # must stat but not re-read unchanged flow files.
    cache_path = root / "state/event_runtime/flow_sweep_cache.json"
    cache = json.loads(cache_path.read_text())
    cache["last_sweep_at"] = 0
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    reads.paths.clear()
    assert SweepMixin._sweep_stale_flows(worker) is False
    assert [p for p in reads.paths if "/state/event_flows/" in p] == []


def test_sweep_leaves_running_job_flow_and_reaps_missing_job(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    now = time.time()
    _write_flow(root, "flow_live_job", status="running", updated=now - 2000, job_id="job_live")
    _terminal_job(root, "job_live", status="running")
    orphan = _write_flow(root, "flow_orphan", status="running", updated=now - 2000,
                         job_id="job_missing")
    worker = _flow_worker(root)
    assert SweepMixin._sweep_stale_flows(worker) is True
    assert json.loads((root / "state/event_flows/flow_live_job.json").read_text())["status"] == "running"
    assert json.loads(orphan.read_text())["status"] == "failed"


def test_sweep_is_shared_single_slot_via_flock(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    worker = _flow_worker(root)
    lock_path = root / "state/event_runtime/flow_sweep.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert SweepMixin._sweep_stale_flows(worker) is False
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def test_task_graph_cache_avoids_rereading_unchanged_graphs(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    root.mkdir()
    store = JsonTaskStore(root)
    job = _job(job_id="job_cache", status="queued")
    _seed_graph(store, job)
    reads = _ReadCounter()
    original = Path.read_text
    monkeypatch.setattr(Path, "read_text", reads(original))
    first = store.list_graphs()
    assert len(first) == 1
    reads.paths.clear()
    second = store.list_graphs()
    assert len(second) == 1
    assert [p for p in reads.paths if "/state/tasks/" in p] == []
    # External file change invalidates the stat-signature cache.
    path = root / "state/tasks/job_cache.json"
    payload = json.loads(path.read_text())
    for row in payload["tasks"]:
        if row.get("task_id") == "job_cache":
            row["title"] = "changed-outside"
    path.write_text(json.dumps(payload), encoding="utf-8")
    changed = store.load_task_graph("job_cache")
    assert changed.tasks["job_cache"].title == "changed-outside"


def test_archive_script_moves_old_terminal_flows_without_deleting(tmp_path):
    from scripts.runtime.archive_old_flows import archive_old_flows

    root = tmp_path / "ws"
    root.mkdir()
    now = time.time()
    _terminal_job(root, "job_old", status="completed")
    old = _write_flow(root, "flow_old", status="completed", updated=now - 100 * 86400,
                      job_id="job_old")
    os.utime(old, (now - 100 * 86400, now - 100 * 86400))
    active = _write_flow(root, "flow_active", status="running", updated=now - 100 * 86400,
                         job_id="job_old")
    os.utime(active, (now - 100 * 86400, now - 100 * 86400))
    dry = archive_old_flows(root, older_than_days=30, apply=False)
    assert dry["candidates"] == 1 and dry["moved"] == 0
    assert old.is_file()
    applied = archive_old_flows(root, older_than_days=30, apply=True)
    assert applied["moved"] == 1
    archived = root / "state/event_flows_archive" / "flow_old.json"
    assert archived.is_file() and not old.exists()
    assert active.is_file()
    assert (root / "state/event_flows_archive/manifest.jsonl").is_file()


def test_claim_lock_conflict_sets_backoff_instead_of_release_spin(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    jobs_dir = root / "state/application/jobs"
    job = _job(job_id="job_spin", status="queued")
    _write_job(jobs_dir, job)
    store = JsonTaskStore(root)
    _seed_graph(store, job, ready_only=True)
    worker = _make_worker(root, jobs_dir, store=store)
    worker._try_acquire_lock = lambda job_id: False
    assert worker._claim_scheduled_job() is None
    graph = store.load_task_graph("job_spin")
    task = graph.tasks["job_spin"]
    assert task.status == "ready" and task.attempts == 1
    assert float((task.metadata or {}).get("claim_backoff_until") or 0) > time.time()
    # Second poll inside the backoff window must not claim/release again.
    assert worker._claim_scheduled_job() is None
    graph = store.load_task_graph("job_spin")
    assert graph.tasks["job_spin"].attempts == 1


def test_load_job_falls_back_to_authoritative_db_before_projection_exists(tmp_path, monkeypatch):
    """A freshly submitted Job can be claimable before its JSON projection lands."""

    from partner.kernel import storage
    from partner.runtime.worker_taskgraph import TaskGraphMixin

    job = _job(job_id="job_projection_lag", status="dispatched")

    class FakeRepo:
        def get_record(self, job_id):
            return job.to_dict() if job_id == job.job_id else None

    monkeypatch.setattr(storage, "job_repository", lambda root: FakeRepo())
    worker = SimpleNamespace(root=tmp_path)
    loaded = TaskGraphMixin._load_job(worker, tmp_path / "state/application/jobs/job_projection_lag.json")
    assert loaded is not None and loaded.job_id == job.job_id and loaded.status == "dispatched"
