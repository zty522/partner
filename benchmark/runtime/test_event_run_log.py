import asyncio
import json
from types import SimpleNamespace


def test_event_runtime_records_message_flow_and_each_event_io(tmp_path):
    from partner.event_fabric import (EventCatalog, EventDefinition, EventLedger,
                                      EventFlowController, EventFlowStore)
    from partner.event_fabric.flows import EventFlowDefinition, FlowNode
    from partner.event_fabric.runner import EventFlowRunner
    from partner.runtime.event_run_log import EventRunLog

    catalog = EventCatalog()
    catalog.register(EventDefinition("project.echo", "project", "test",
                                     lambda _c, p: {"ok": True, "status": "completed",
                                                    "echo": p["request"]}))
    definition = EventFlowDefinition("echo_flow", "1", (FlowNode("echo", "project.echo"),))
    store = EventFlowStore(tmp_path)
    controller = EventFlowController(store)
    state = controller.start(definition, catalog_version=catalog.version,
                             task_id="job_trace", project_id="p", instance_id="01")
    EventRunLog(tmp_path, "job_trace").intake(
        message="hello", channel="local", sender_id="u", project_id="p",
        instance_id="01", intent_contract={"api_key": "must-not-leak"},
        flow_id=state.flow_id, definition=definition)
    runner = EventFlowRunner(catalog=catalog, ledger=EventLedger(tmp_path),
                             controller=controller)
    asyncio.run(runner.run_ready_node(state, definition, "echo", SimpleNamespace(),
                                      {"request": "hello", "token": "must-not-leak"}))

    rows = [json.loads(line) for line in
            (tmp_path / "state/run_logs/job_trace/events.jsonl").read_text().splitlines()]
    assert rows[0]["kind"] == "run_intake"
    assert rows[0]["message"] == "hello"
    phases = [r.get("phase") for r in rows if r["kind"] == "event"]
    assert phases == ["started", "finished"]
    assert rows[-1]["output"]["echo"] == "hello"
    full = (tmp_path / "state/run_logs/job_trace/RUN_LOG.md").read_text()
    assert "must-not-leak" not in full
    assert "project.echo" in full and "Event 流" in full


def test_repeated_background_poll_is_logged_once_until_terminal(tmp_path):
    from partner.runtime.event_run_log import EventRunLog

    log = EventRunLog(tmp_path, "job_poll")
    common = dict(flow_id="f", flow_type="project", node_id="execute",
                  event_id="evt_one", event_type="project.action_execute",
                  attempt=1)
    log.event(phase="started", inputs={"request": "work"}, status="running", **common)
    log.event(phase="started", inputs={"request": "work"}, status="running", **common)
    log.event(phase="waiting", outputs={"status": "waiting"}, status="waiting", **common)
    log.event(phase="waiting", outputs={"status": "waiting", "poll": 2}, status="waiting", **common)
    log.event(phase="finished", outputs={"status": "completed"}, status="completed", **common)

    rows = [json.loads(line) for line in
            (tmp_path / "state/run_logs/job_poll/events.jsonl").read_text().splitlines()]
    assert [row["phase"] for row in rows] == ["started", "waiting", "finished"]
