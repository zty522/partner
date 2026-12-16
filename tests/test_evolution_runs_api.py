"""GET /api/improve/evolution/runs: self-evolution run details (steps/progress).

Covers the lightweight read endpoint that enriches self-evolution history with
real job steps/progress streamed from ``state/run_logs/<job>/events.jsonl``.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_RULES = Path(__file__).resolve().parents[1] / "rules"

ACTIVE_JOB_ID = "job_aaaaaaaaaaaaaaaa"
DONE_JOB_ID = "job_bbbbbbbbbbbbbbbb"
MISSING_JOB_ID = "job_cccccccccccccccc"
CANDIDATE_JOB_ID = "job_dddddddddddddddd"
BROKEN_JOB_FILE = "job_eeeeeeeeeeeeeeee.json"

ACTIVE_FLOW_ID = "flow_active0000000000"
DONE_FLOW_ID = "flow_done000000000000"
NOTIFY_FLOW_ID = "flow_notify0000000000"

RUNNING_TEXT = "请优化自进化面板的步骤显示"
QUEUED_TEXT = "系统检测到的第二个改进请求"
DONE_REQUEST = "请修复自进化步骤显示并补充测试"
MISSING_REQUEST = "没有事件日志的失败运行"

# Old queue/job records carry raw epoch floats; the API must convert them.
DONE_EPOCH_FINISHED = 1797236968.859486
DONE_FINISHED_ISO = "2026-12-14T08:29:28+00:00"

TOP_KEYS = {"generated_at", "status", "current", "queue", "history"}
CURRENT_KEYS = {"job_id", "request", "origin", "status", "created_at", "started_at",
                "finished_at", "phase", "current_step", "progress", "steps"}
HISTORY_KEYS = {"job_id", "when", "started_at", "finished_at", "source", "source_label",
                "request", "outcome", "summary", "production_effective", "status",
                "origin", "apply", "files", "error", "progress", "steps", "events"}
QUEUE_KEYS = {"position", "text", "origin", "at", "job_id"}
STEP_KEYS = {"at", "node", "label", "event_type", "status", "duration_ms"}
EVENT_KEYS = {"at", "label", "event_type", "node", "status"}


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _plan(at: str, *, flow_id: str, name: str, nodes: list[str]) -> dict:
    return {
        "at": at, "job_id": "", "kind": "flow_plan", "flow_id": flow_id,
        "reason": "test", "flow_plan": {"name": name, "version": "1.0.0",
                                        "nodes": [{"node_id": node} for node in nodes]},
    }


def _event(at: str, *, flow_id: str = ACTIVE_FLOW_ID,
           flow_type: str = "self_improvement_cycle", node_id: str = "",
           event_id: str = "", event_type: str = "", phase: str = "started",
           status: str = "running", duration_ms=None, job_id: str = "") -> dict:
    return {
        "at": at, "job_id": job_id, "kind": "event", "phase": phase,
        "flow_id": flow_id, "flow_type": flow_type, "node_id": node_id,
        "event_id": event_id, "event_type": event_type, "attempt": 1,
        "status": status, "duration_ms": duration_ms,
    }


def _write_lines(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for row in rows:
        lines.append(row if isinstance(row, str) else json.dumps(row, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _seed(tmp_path: Path) -> None:
    jobs = tmp_path / "state" / "application" / "jobs"
    logs = tmp_path / "state" / "run_logs"
    flows = tmp_path / "state" / "event_flows"

    # ---- active/running self-evolution job --------------------------------
    _write_json(jobs / f"{ACTIVE_JOB_ID}.json", {
        "job_id": ACTIVE_JOB_ID,
        "project_id": "agent_self_evolution",
        "request": "job JSON 里的原始请求（队列文本应优先）",
        "flow_type": "self_improvement_cycle",
        "flow_id": ACTIVE_FLOW_ID,
        "current_event_id": "attempt_loop",
        "status": "running",
        "created_at": "2026-12-16T09:59:00+08:00",
        "started_at": "2026-12-16T10:00:01+08:00",
        "finished_at": "",
        "updated_at": "2026-12-16T10:00:20+08:00",
        "intent_contract": {"origin": "user_panel",
                            "execution_constraints": {"evolution_apply": True}},
        "error": "",
    })
    _write_json(flows / f"{ACTIVE_FLOW_ID}.json", {
        "flow_id": ACTIVE_FLOW_ID,
        "flow_type": "self_improvement_cycle",
        "status": "running",
        "ready_node_ids": ["attempt_loop"],
        "node_outputs": {
            "attempt_loop": {"files": ["partner/evolution/run_steps.py"]},
        },
    })
    _write_lines(logs / ACTIVE_JOB_ID / "events.jsonl", [
        _plan("2026-12-16T10:00:00+08:00", flow_id=ACTIVE_FLOW_ID,
              name="self_improvement_cycle",
              nodes=["recall", "notes_recall", "attempt_loop", "narrative"]),
        # lifecycle_notification rows must never appear in steps/progress.
        _event("2026-12-16T10:00:00+08:00", flow_id=NOTIFY_FLOW_ID,
               flow_type="lifecycle_notification", node_id="compose",
               event_id="evt_notify_c", event_type="notification.lifecycle_compose",
               phase="started", status="running"),
        _event("2026-12-16T10:00:02+08:00", flow_id=NOTIFY_FLOW_ID,
               flow_type="lifecycle_notification", node_id="compose",
               event_id="evt_notify_c", event_type="notification.lifecycle_compose",
               phase="finished", status="completed"),
        _event("2026-12-16T10:00:03+08:00", node_id="recall",
               event_id="evt_active_recall", event_type="improvement.recall",
               phase="started", status="running"),
        _event("2026-12-16T10:00:10+08:00", node_id="recall",
               event_id="evt_active_recall", event_type="improvement.recall",
               phase="finished", status="completed", duration_ms=120.4),
        _event("2026-12-16T10:00:11+08:00", node_id="custom_step",
               event_id="evt_active_custom", event_type="custom.check",
               phase="started", status="running"),
        _event("2026-12-16T10:00:20+08:00", node_id="custom_step",
               event_id="evt_active_custom", event_type="custom.check",
               phase="finished", status="completed", duration_ms=50),
        "{this line is not valid json",
        _event("2026-12-16T10:00:21+08:00", flow_id=NOTIFY_FLOW_ID,
               flow_type="lifecycle_notification", node_id="send",
               event_id="evt_notify_s", event_type="delivery.send_text",
               phase="started", status="running"),
        _event("2026-12-16T10:00:22+08:00", flow_id=NOTIFY_FLOW_ID,
               flow_type="lifecycle_notification", node_id="send",
               event_id="evt_notify_s", event_type="delivery.send_text",
               phase="finished", status="completed"),
        _event("2026-12-16T10:00:30+08:00", node_id="attempt_loop",
               event_id="evt_active_attempt", event_type="autoevolution.attempt_loop",
               phase="started", status="running"),
    ])

    # ---- completed job (not in queue; production_effective via settle) ----
    _write_json(jobs / f"{DONE_JOB_ID}.json", {
        "job_id": DONE_JOB_ID,
        "request": DONE_REQUEST,
        "flow_type": "self_improvement_cycle",
        "flow_id": DONE_FLOW_ID,
        "status": "completed",
        "created_at": "2026-12-14T15:00:00+08:00",
        "started_at": "2026-12-14T15:00:05+08:00",
        "finished_at": DONE_EPOCH_FINISHED,
        "updated_at": DONE_EPOCH_FINISHED,
        "intent_contract": {"origin": "auto_detected",
                            "execution_constraints": {"evolution_apply": False}},
        "error": "",
    })
    _write_json(flows / f"{DONE_FLOW_ID}.json", {
        "flow_id": DONE_FLOW_ID,
        "flow_type": "self_improvement_cycle",
        "status": "completed",
        "node_outputs": {
            "attempt_loop": {
                "files": [
                    "partner/web/frontend_src/src/components/EvolutionPanel.tsx",
                    123, "   ", "",
                ],
            },
            "outcome_settle": {
                "semantic_output": {"production_effective": True,
                                    "child_status": "completed"},
            },
            "narrative": {
                "message": "已完成步骤显示优化并通过验证。",
                "changed_files": [
                    "tests/test_evolution_runs_api.py",
                    "partner/web/frontend_src/src/components/EvolutionPanel.tsx",
                ],
            },
            "promote": {"applied_files": ["docs/local-note.md"]},
        },
    })
    _write_lines(logs / DONE_JOB_ID / "events.jsonl", [
        _plan("2026-12-14T07:00:00+00:00", flow_id=DONE_FLOW_ID,
              name="self_improvement_cycle",
              nodes=["recall", "notes_recall", "attempt_loop", "design",
                     "narrative", "outcome_settle"]),
        _event("2026-12-14T07:00:00+00:00", flow_id=NOTIFY_FLOW_ID,
               flow_type="lifecycle_notification", node_id="compose",
               event_id="evt_done_notify", event_type="notification.lifecycle_compose",
               phase="started", status="running"),
        _event("2026-12-14T07:00:01+00:00", flow_id=NOTIFY_FLOW_ID,
               flow_type="lifecycle_notification", node_id="compose",
               event_id="evt_done_notify", event_type="notification.lifecycle_compose",
               phase="finished", status="completed"),
        _event("2026-12-14T07:00:05+00:00", flow_id=DONE_FLOW_ID, node_id="recall",
               event_id="evt_done_recall", event_type="improvement.recall",
               phase="started", status="running"),
        _event("2026-12-14T07:00:10Z", flow_id=DONE_FLOW_ID, node_id="recall",
               event_id="evt_done_recall", event_type="improvement.recall",
               phase="finished", status="completed", duration_ms=100),
        _event("2026-12-14T07:00:11+00:00", flow_id=DONE_FLOW_ID,
               node_id="attempt_loop", event_id="evt_done_attempt",
               event_type="autoevolution.attempt_loop", phase="started", status="running"),
        _event("2026-12-14T07:00:20+00:00", flow_id=DONE_FLOW_ID,
               node_id="attempt_loop", event_id="evt_done_attempt",
               event_type="autoevolution.attempt_loop", phase="finished",
               status="completed", duration_ms=250.6),
        _event("2026-12-14T07:00:21+00:00", flow_id=DONE_FLOW_ID, node_id="design",
               event_id="evt_done_design", event_type="autoevolution.design",
               phase="started", status="running"),
        _event("2026-12-14T07:00:30+00:00", flow_id=DONE_FLOW_ID, node_id="design",
               event_id="evt_done_design", event_type="autoevolution.design",
               phase="finished", status="failed", duration_ms=80.9),
        _event("2026-12-14T07:00:31+00:00", flow_id=DONE_FLOW_ID, node_id="narrative",
               event_id="evt_done_narr", event_type="improvement.narrative",
               phase="started", status="running"),
        _event("2026-12-14T07:00:40+00:00", flow_id=DONE_FLOW_ID, node_id="narrative",
               event_id="evt_done_narr", event_type="improvement.narrative",
               phase="finished", status="completed", duration_ms=60),
    ])

    # ---- failed job with no run log and no flow snapshot -------------------
    _write_json(jobs / f"{MISSING_JOB_ID}.json", {
        "job_id": MISSING_JOB_ID,
        "request": MISSING_REQUEST,
        "flow_type": "self_improvement_cycle",
        "flow_id": "flow_missing000000000",
        "status": "failed",
        "created_at": "2026-12-13T12:00:00+08:00",
        "started_at": "2026-12-13T12:00:05+08:00",
        "finished_at": "2026-12-13T12:01:00+08:00",
        "updated_at": "2026-12-13T12:01:00+08:00",
        "intent_contract": {"origin": "auto_detected"},
        "error": "模拟失败：没有事件日志",
    })

    # ---- candidate-round child job: internal lineage, must be excluded ----
    _write_json(jobs / f"{CANDIDATE_JOB_ID}.json", {
        "job_id": CANDIDATE_JOB_ID,
        "request": "【候选轮】内部候选任务",
        "flow_type": "self_improvement_cycle",
        "flow_id": "",
        "status": "completed",
        "created_at": "2026-12-16T08:00:00+08:00",
        "finished_at": "2026-12-16T08:01:00+08:00",
        "intent_contract": {"candidate_flow": "self_improvement_cycle"},
    })

    # ---- unreadable job JSON: skipped, never a 500 -------------------------
    (jobs / BROKEN_JOB_FILE).write_text("{broken job json", encoding="utf-8")

    # ---- queue: one running + one pending ----------------------------------
    _write_json(tmp_path / "state" / "evolution" / "queue.json", {
        "schema_version": 1,
        "entries": [
            {
                "id": "q-running", "at": "2026-12-16T09:55:00+08:00",
                "text": RUNNING_TEXT, "origin": "user", "apply": True,
                "status": "running", "job_id": ACTIVE_JOB_ID,
                "summary": "", "production_effective": False,
                "started_at": "2026-12-16T10:00:01+08:00", "finished_at": "",
            },
            {
                "id": "q-pending", "at": "2026-12-16T01:50:00Z",
                "text": QUEUED_TEXT, "origin": "auto", "apply": False,
                "status": "queued", "job_id": "", "summary": "",
                "production_effective": False,
            },
        ],
    })


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "checks.json").write_text(
        (REPO_RULES / "checks.json").read_text(encoding="utf-8"), encoding="utf-8")
    (rules / "protocol.json").write_text(
        json.dumps({"protocol_version": 0, "approved_rules": []}), encoding="utf-8")
    monkeypatch.setenv("PARTNER_RULES_DIR", str(rules))
    _seed(tmp_path)
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    # startup recovery must not rewrite the temp workspace's synthetic job
    assert json.loads(
        (tmp_path / "state/application/jobs" / f"{ACTIVE_JOB_ID}.json").read_text(encoding="utf-8")
    )["status"] == "running"
    return SimpleNamespace(app=app, client=client, workspace=tmp_path)


def _get(web, query: str = "") -> dict:
    response = web.client.get("/api/improve/evolution/runs" + query)
    assert response.status_code == 200, response.data
    return response.get_json()


def _assert_iso_or_none(value) -> None:
    assert value is None or (isinstance(value, str) and value)


def test_run_step_helpers_iso_limits_and_missing_events(tmp_path):
    from partner.evolution.run_steps import _iso, _read_run_events, normalize_limit

    # epoch values (number or numeric string) become UTC ISO; unset sentinels drop.
    assert _iso(DONE_EPOCH_FINISHED) == DONE_FINISHED_ISO
    assert _iso(str(DONE_EPOCH_FINISHED)) == DONE_FINISHED_ISO
    assert _iso(0) == "" and _iso(0.0) == "" and _iso(None) == "" and _iso(True) == ""
    assert _iso("2026-12-16T11:30:00+08:00") == "2026-12-16T11:30:00+08:00"
    assert _iso("2026-12-16T03:30:00Z") == "2026-12-16T03:30:00Z"
    assert normalize_limit(None) == 12
    assert normalize_limit("abc") == 12
    assert normalize_limit(0) == 1 and normalize_limit(-5) == 1
    assert normalize_limit(31) == 30 and normalize_limit(100) == 30

    missing = _read_run_events(tmp_path / "state/run_logs" / "job_missing" / "events.jsonl")
    assert missing["steps"] == [] and missing["events"] == []
    assert missing["progress"] == {"done": 0, "total": 0}


def test_runs_requires_session(web, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "0")
    anonymous = web.app.test_client()
    for path in ("/api/improve/evolution/runs", "/api/improve/evolution/runs?limit=5"):
        response = anonymous.get(path)
        assert response.status_code == 401, response.data
        payload = response.get_json()
        assert payload and payload.get("error")


def test_schema_current_phase_steps_progress_and_queue_positions(web):
    data = _get(web)
    assert set(data) == TOP_KEYS
    assert data["status"] == "running"
    assert isinstance(data["generated_at"], str) and data["generated_at"]
    assert isinstance(data["queue"], list) and isinstance(data["history"], list)

    # queue: pending entries only, in order, 1-based positions.
    assert data["queue"] == [{
        "position": 1, "text": QUEUED_TEXT, "origin": "auto",
        "at": "2026-12-16T01:50:00Z", "job_id": "",
    }]
    for item in data["queue"]:
        assert set(item) == QUEUE_KEYS

    current = data["current"]
    assert current is not None
    assert set(current) == CURRENT_KEYS
    assert current["job_id"] == ACTIVE_JOB_ID
    # queue running entry text/origin win over the job JSON's own request.
    assert current["request"] == RUNNING_TEXT
    assert current["origin"] == "user"
    assert current["status"] == "running"
    assert current["created_at"] == "2026-12-16T09:59:00+08:00"
    assert current["started_at"] == "2026-12-16T10:00:01+08:00"
    assert current["finished_at"] is None
    # planned total from the 4-node flow_plan; 2 finished + 1 started.
    assert current["progress"] == {"done": 2, "total": 4}
    assert current["phase"] == "正在隔离尝试修改"
    assert current["current_step"] == "attempt_loop"
    assert [step["node"] for step in current["steps"]] == ["recall", "custom_step", "attempt_loop"]
    assert [step["status"] for step in current["steps"]] == ["completed", "completed", "running"]
    assert [step["label"] for step in current["steps"]] == [
        "正在回顾历史记录", "custom step", "正在隔离尝试修改"]
    assert [step["duration_ms"] for step in current["steps"]] == [120, 50, None]
    assert [step["at"] for step in current["steps"]] == [
        "2026-12-16T10:00:10+08:00", "2026-12-16T10:00:20+08:00",
        "2026-12-16T10:00:30+08:00"]
    for step in current["steps"]:
        assert set(step) == STEP_KEYS
        assert isinstance(step["at"], str) and step["at"]
    # lifecycle_notification rows and the malformed line are ignored.
    nodes = {step["node"] for step in current["steps"]}
    assert "compose" not in nodes and "send" not in nodes
    event_types = {step["event_type"] for step in current["steps"]}
    assert all("notification" not in typed for typed in event_types)


def test_history_newest_first_and_completed_files_outcome(web):
    data = _get(web)
    history = data["history"]
    # newest first; epoch finished_at was converted to ISO, not emitted as float.
    assert [row["when"] for row in history] == [
        "2026-12-16T10:00:01+08:00",
        "2026-12-16T01:50:00Z",
        DONE_FINISHED_ISO,
        "2026-12-13T12:01:00+08:00",
    ]
    assert [row["job_id"] for row in history] == [
        ACTIVE_JOB_ID, "", DONE_JOB_ID, MISSING_JOB_ID]
    for row in history:
        assert set(row) == HISTORY_KEYS
        _assert_iso_or_none(row["when"])
        assert isinstance(row["when"], str)
        _assert_iso_or_none(row["started_at"])
        _assert_iso_or_none(row["finished_at"])
        for step in row["steps"]:
            assert set(step) == STEP_KEYS
            _assert_iso_or_none(step["at"])
        for event in row["events"]:
            assert set(event) == EVENT_KEYS
            _assert_iso_or_none(event["at"])
        assert row["files"] == list(dict.fromkeys(row["files"]))

    running, queued, done, missing = history

    # --- running row: queue text/origin + same step trace as current --------
    assert running["request"] == RUNNING_TEXT
    assert running["source"] == "user" and running["origin"] == "user"
    assert running["source_label"] == "我提的要求"
    assert running["outcome"] == "正在自进化"
    assert running["summary"] == "正在隔离尝试修改"
    assert running["status"] == "running"
    assert running["production_effective"] is False
    assert running["apply"] is True
    assert running["files"] == ["partner/evolution/run_steps.py"]
    assert running["error"] == ""
    assert running["started_at"] == "2026-12-16T10:00:01+08:00"
    assert running["finished_at"] is None
    assert running["progress"] == {"done": 2, "total": 4}
    assert running["steps"] == data["current"]["steps"]
    assert running["events"] == [
        {"at": step["at"], "label": step["label"], "event_type": step["event_type"],
         "node": step["node"], "status": step["status"]}
        for step in running["steps"]
    ]

    # --- queued row: pending entry becomes a queue placeholder ---------------
    assert queued["job_id"] == ""
    assert queued["request"] == QUEUED_TEXT
    assert queued["source"] == "auto" and queued["origin"] == "auto"
    assert queued["source_label"] == "系统自动检测"
    assert queued["outcome"] == "排队中"
    assert queued["summary"] == "等待前面的自进化任务完成。"
    assert queued["status"] == "queued"
    assert queued["production_effective"] is False
    assert queued["apply"] is False
    assert queued["started_at"] is None and queued["finished_at"] is None
    assert queued["files"] == [] and queued["error"] == ""
    assert queued["progress"] == {"done": 0, "total": 0}
    assert queued["steps"] == [] and queued["events"] == []

    # --- completed row: settle production_effective, files union, steps -----
    assert done["request"] == DONE_REQUEST
    assert done["source"] == "auto" and done["origin"] == "auto"
    assert done["source_label"] == "系统自动检测"
    assert done["outcome"] == "已完成"
    assert done["production_effective"] is True
    assert done["status"] == "completed"
    assert done["apply"] is False
    assert done["summary"] == "已完成步骤显示优化并通过验证。"
    assert done["when"] == DONE_FINISHED_ISO
    assert done["finished_at"] == DONE_FINISHED_ISO
    assert done["started_at"] == "2026-12-14T15:00:05+08:00"
    assert done["files"] == [
        "partner/web/frontend_src/src/components/EvolutionPanel.tsx",
        "tests/test_evolution_runs_api.py",
        "docs/local-note.md",
    ]
    assert done["progress"] == {"done": 4, "total": 6}
    assert [step["node"] for step in done["steps"]] == [
        "recall", "attempt_loop", "design", "narrative"]
    assert [step["status"] for step in done["steps"]] == [
        "completed", "completed", "failed", "completed"]
    assert [step["label"] for step in done["steps"]] == [
        "正在回顾历史记录", "正在隔离尝试修改", "正在设计候选改动", "正在整理记录"]
    assert [step["duration_ms"] for step in done["steps"]] == [100, 251, 81, 60]
    assert done["steps"][0]["at"] == "2026-12-14T07:00:10Z"
    assert done["events"] == [
        {"at": step["at"], "label": step["label"], "event_type": step["event_type"],
         "node": step["node"], "status": step["status"]}
        for step in done["steps"]
    ]
    assert all("notification" not in event["event_type"]
               and event["node"] not in {"compose", "send"} for event in done["events"])

    # --- failed row with missing run log: tolerated, empty trace -------------
    assert missing["request"] == MISSING_REQUEST
    assert missing["source"] == "auto" and missing["source_label"] == "系统自动检测"
    assert missing["status"] == "failed"
    assert missing["outcome"] == "未完成"
    assert missing["production_effective"] is False
    assert missing["error"] == "模拟失败：没有事件日志"
    assert missing["files"] == []
    assert missing["steps"] == [] and missing["events"] == []
    assert missing["progress"] == {"done": 0, "total": 0}
    assert missing["when"] == "2026-12-13T12:01:00+08:00"
    assert missing["finished_at"] == "2026-12-13T12:01:00+08:00"

    # candidate-round child jobs are internal lineage, never user history.
    assert all(row["job_id"] != CANDIDATE_JOB_ID for row in history)


def test_limit_is_clamped_and_invalid_values_do_not_fail(web):
    assert len(_get(web)["history"]) == 4
    assert len(_get(web, "?limit=2")["history"]) == 2
    assert len(_get(web, "?limit=1")["history"]) == 1
    # clamp low: 0/-5 -> 1; high: 100 -> 30 (only 4 candidates here).
    assert len(_get(web, "?limit=0")["history"]) == 1
    assert len(_get(web, "?limit=-5")["history"]) == 1
    # invalid/non-numeric falls back to the default (12).
    assert len(_get(web, "?limit=abc")["history"]) == 4
    assert len(_get(web, "?limit=100")["history"]) == 4
    # the active job/current projection is independent of the history limit.
    assert _get(web, "?limit=1")["current"]["job_id"] == ACTIVE_JOB_ID


def test_limit_upper_bound_is_30_with_many_jobs(web):
    jobs_dir = web.workspace / "state" / "application" / "jobs"
    for index in range(35):
        job_id = f"job_{index:016x}"
        created = f"2026-11-{(index % 28) + 1:02d}T{index // 28:02d}:00:00+00:00"
        _write_json(jobs_dir / f"{job_id}.json", {
            "job_id": job_id,
            "request": f"批量历史运行 {index}",
            "flow_type": "self_improvement_cycle",
            "flow_id": "",
            "status": "completed",
            "created_at": created,
            "started_at": created,
            "finished_at": created,
            "intent_contract": {"origin": "auto_detected"},
        })
    data = _get(web, "?limit=100")
    assert len(data["history"]) == 30
    assert data["current"]["job_id"] == ACTIVE_JOB_ID
    # jobs without run logs still render with an empty, truthful trace.
    assert all(row["progress"] == {"done": 0, "total": 0}
               for row in data["history"][4:])
    assert len(_get(web, "?limit=31")["history"]) == 30
    assert len(_get(web, "?limit=29")["history"]) == 29


def test_current_exists_without_queue_entry_and_idle_queued_states(web):
    workspace = web.workspace
    queued = {
        "id": "q-pending", "at": "2026-12-16T01:50:00Z", "text": QUEUED_TEXT,
        "origin": "auto", "apply": False, "status": "queued", "job_id": "",
        "summary": "", "production_effective": False,
    }
    _write_json(workspace / "state/evolution/queue.json",
                {"schema_version": 1, "entries": [queued]})
    active_path = workspace / "state/application/jobs" / f"{ACTIVE_JOB_ID}.json"
    job = json.loads(active_path.read_text(encoding="utf-8"))
    job["request"] = "直接提交的自进化请求"
    job["intent_contract"] = {"origin": "user_panel",
                              "execution_constraints": {"evolution_apply": True}}
    _write_json(active_path, job)

    # 1) active job without a running queue entry still yields current.
    data = _get(web)
    assert data["status"] == "running"
    current = data["current"]
    assert current is not None and current["job_id"] == ACTIVE_JOB_ID
    assert current["request"] == "直接提交的自进化请求"
    assert current["origin"] == "user"
    assert current["current_step"] == "attempt_loop"
    assert current["progress"] == {"done": 2, "total": 4}
    assert [step["node"] for step in current["steps"]] == [
        "recall", "custom_step", "attempt_loop"]
    assert len(data["queue"]) == 1 and data["queue"][0]["position"] == 1
    active_row = next(row for row in data["history"] if row["job_id"] == ACTIVE_JOB_ID)
    assert active_row["request"] == "直接提交的自进化请求"
    assert active_row["source"] == "auto"
    assert active_row["outcome"] == "正在自进化"
    assert active_row["status"] == "running"

    # 2) no active job + pending queue => queued state, no current.
    active_path.unlink()
    data = _get(web)
    assert data["status"] == "queued"
    assert data["current"] is None
    assert data["queue"] == [{"position": 1, "text": QUEUED_TEXT, "origin": "auto",
                              "at": "2026-12-16T01:50:00Z", "job_id": ""}]
    assert data["history"][0]["status"] == "queued"

    # 3) no active job and no pending queue => idle.
    (workspace / "state/evolution/queue.json").unlink()
    data = _get(web)
    assert data["status"] == "idle"
    assert data["current"] is None
    assert data["queue"] == []
    assert {row["job_id"] for row in data["history"]} == {DONE_JOB_ID, MISSING_JOB_ID}
