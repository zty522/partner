"""Stress: a mixed fleet must never execute one Job twice.

The scheduler path and the legacy queue path both claim the same authoritative
per-Job lease (`JobRepository.claim_job`).  This test drives both paths from two
threads over many jobs and counts executions: every Job must run exactly once.
"""
from __future__ import annotations

import threading
import time
from collections import Counter

from partner.orchestration.scheduler import TaskScheduler
from partner.orchestration.task_store import JsonTaskStore


def test_mixed_scheduler_and_queue_workers_execute_each_job_once(tmp_path):
    from partner.index.job_repository import init as init_repo

    repo = init_repo(tmp_path)
    store = JsonTaskStore(tmp_path)
    job_ids = []
    for index in range(24):
        job_id = repo.submit(project_id="stress", request=f"job {index}",
                             title=f"job {index}", channel="web", sender_id="stress")
        job_ids.append(job_id)
        record = repo.get_record(job_id) or {}
        TaskScheduler(store, worker_id="seed").seed_from_job(record)

    executions: Counter[str] = Counter()
    lock = threading.Lock()
    start = threading.Barrier(3)
    errors: list[BaseException] = []

    def run_once(job_id: str) -> None:
        with lock:
            executions[job_id] += 1
        time.sleep(0.005)

    def scheduler_worker() -> None:
        scheduler = TaskScheduler(store, worker_id="sched-w")
        try:
            start.wait()
            for _ in range(400):
                lease = scheduler.claim_next(dispatch="job", limit=50)
                if lease is None:
                    continue
                job_id = lease.root_job_id
                claimed = repo.claim_job(job_id, owner="sched-owner",
                                         instance_id="sched-owner")
                if claimed is None:
                    scheduler.release(lease)  # queue worker owns it
                    continue
                run_once(job_id)
                scheduler.complete(lease, status="succeeded",
                                   output={"status": "completed"})
                repo.finalize(job_id, owner="sched-owner",
                              fencing_token=int(claimed["fencing_token"]),
                              final_status="completed")
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    def queue_worker() -> None:
        try:
            start.wait()
            for _ in range(400):
                rows = repo.list_by_status(("queued",), limit=5)
                if not rows:
                    continue
                job_id = str(rows[0]["job_id"])
                claimed = repo.claim_job(job_id, owner="queue-owner",
                                         instance_id="queue-owner")
                if claimed is None:
                    continue
                run_once(job_id)
                repo.finalize(job_id, owner="queue-owner",
                              fencing_token=int(claimed["fencing_token"]),
                              final_status="completed")
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=scheduler_worker),
               threading.Thread(target=queue_worker)]
    for thread in threads:
        thread.start()
    start.wait()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    assert set(executions) == set(job_ids), "every queued job must run"
    assert all(count == 1 for count in executions.values()), dict(executions)
    for job_id in job_ids:
        assert (repo.get_record(job_id) or {}).get("status") == "completed"
