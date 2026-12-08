import json


def _workspace(tmp_path):
    from partner.application.models import JobRecord
    from partner.index.job_repository import init
    from partner.event_fabric.flows import EventFlowDefinition, FlowNode
    from partner.runtime.event_run_log import EventRunLog

    root = tmp_path / "workspace"
    root.mkdir()
    job = JobRecord(job_id="job_visible", project_id="p", title="visible",
                    request="count files", assigned_instance="02", origin_instance="02",
                    status="completed", flow_id="flow_visible", flow_type="project_cycle",
                    intent_contract={"api_key": "hidden"})
    init(root).upsert_from_record(job.to_dict())
    definition = EventFlowDefinition("project_cycle", "2", (
        FlowNode("inspect", "project.state_inspect"),
        FlowNode("report", "cycle.report_request", ("inspect",)),
    ))
    log = EventRunLog(root, job.job_id)
    log.intake(message="count files", channel="web", sender_id="u", project_id="p",
               instance_id="02", intent_contract=job.intent_contract,
               flow_id=job.flow_id, definition=definition)
    log.event(phase="started", flow_id=job.flow_id, flow_type=job.flow_type,
              node_id="inspect", event_id="evt_visible", event_type="project.state_inspect",
              inputs={"request": "count files"}, status="running")
    log.event(phase="finished", flow_id=job.flow_id, flow_type=job.flow_type,
              node_id="inspect", event_id="evt_visible", event_type="project.state_inspect",
              outputs={"ok": True, "summary": "counted", "business_delta": True},
              status="completed", duration_ms=12)
    flow_dir = root / "state/event_flows"
    flow_dir.mkdir(parents=True, exist_ok=True)
    (flow_dir / "flow_visible.json").write_text(json.dumps({
        "status": "completed", "completed_node_ids": ["inspect"],
        "failed_node_ids": [], "skipped_node_ids": ["report"],
        "current_event_id": "", "node_event_ids": {"inspect": "evt_visible"},
    }))
    log.terminal(status="completed", flow_id=job.flow_id, flow_type=job.flow_type,
                 completed_nodes=["inspect"], skipped_nodes=["report"],
                 final_outputs={"inspect": {"summary": "counted"}})
    return root


def _client(root, instances=("02",)):
    from partner.web.app import create_app
    from partner.web.auth import issue_token
    app = create_app(workspace_root=str(root))
    client = app.test_client()
    token = issue_token(subject_id="operator", display_name="Operator",
                        allowed_instances=list(instances))
    response = client.post("/login", json={"token": token})
    assert response.status_code == 200
    return client


def test_web_registers_job_list_and_exposes_real_event_trace(tmp_path):
    root = _workspace(tmp_path)
    client = _client(root)
    listed = client.get("/api/jobs").get_json()
    assert [row["job_id"] for row in listed["jobs"]] == ["job_visible"]
    trace = client.get("/api/jobs/job_visible/run-trace")
    assert trace.status_code == 200
    body = trace.get_json()
    assert body["message"] == "count files"
    assert body["counts"]["events"] == 1
    assert body["flows"][0]["nodes"][0]["runtime_status"] == "completed"
    assert body["flows"][0]["nodes"][1]["runtime_status"] == "skipped"
    assert body["completion"]["recorded"] is True
    assert body["completion"]["skipped_nodes"] == 1
    assert body["chains"]["project"]["events"] == 1
    assert body["chains"]["project"]["delta_event_ids"] == ["evt_visible"]
    assert body["acceptance"]["status"] == "needs_attention"
    assert any(row["id"] == "event_observability" and row["status"] == "passed"
               for row in body["acceptance"]["checks"])
    detail = client.get("/api/jobs/job_visible/run-trace/events/evt_visible").get_json()
    assert [row["phase"] for row in detail["lifecycle"]] == ["started", "finished"]
    assert detail["lifecycle"][-1]["output"]["summary"] == "counted"
    assert "hidden" not in json.dumps(body)


def test_web_job_trace_is_instance_authorised(tmp_path):
    root = _workspace(tmp_path)
    client = _client(root, instances=("01",))
    assert client.get("/api/jobs").get_json()["jobs"] == []
    assert client.get("/api/jobs/job_visible/run-trace").status_code == 403


def test_terminal_projection_is_idempotent(tmp_path):
    from partner.runtime.event_run_log import EventRunLog
    log = EventRunLog(tmp_path, "job_once")
    log.terminal(status="completed", flow_id="flow_x", flow_type="demo")
    log.terminal(status="failed", flow_id="flow_x", flow_type="demo", error="late")
    rows = [json.loads(line) for line in log.events_path.read_text().splitlines()]
    terminal = [row for row in rows if row.get("kind") == "job_terminal"]
    assert len(terminal) == 1 and terminal[0]["status"] == "completed"


def test_failed_terminal_can_be_followed_by_explicit_success_projection(tmp_path):
    from partner.runtime.event_run_log import EventRunLog
    log = EventRunLog(tmp_path, "job_recovered")
    log.terminal(status="failed", flow_id="flow_x", flow_type="demo", error="first")
    log.terminal(status="completed", flow_id="flow_x", flow_type="demo")
    log.terminal(status="completed", flow_id="flow_x", flow_type="demo")
    rows = [json.loads(line) for line in log.events_path.read_text().splitlines()]
    terminal = [row for row in rows if row.get("kind") == "job_terminal"]
    assert [row["status"] for row in terminal] == ["failed", "completed"]


def test_report_summary_event_creates_result_and_run_artifacts(tmp_path):
    root = _workspace(tmp_path)
    from partner.events.presentation import run_summary_collect, report_sources_collect
    from types import SimpleNamespace
    work = root / "state/event_runtime/work/report_job"
    ctx = SimpleNamespace(workspace=str(root), working_dir=str(work), job_id="report_job")
    output = run_summary_collect(ctx, {
        "event_id": "evt_summary", "flow_id": "flow_report",
        "intent_contract": {"source_job_id": "job_visible"},
    })
    assert output["ok"] and len(output["files"]) == 2
    assert "结果总结" in output["semantic_output"]["delivery_message"]
    assert "运行总结" in output["semantic_output"]["delivery_message"]
    assert all(__import__('pathlib').Path(path).is_file() for path in output["files"])
    extra = root / "extra.json"; extra.write_text('{"proof": true}')
    sources = report_sources_collect(ctx, {
        "previous": output,
        "intent_contract": {"evidence_refs": [str(extra)], "expand_evidence_refs": False},
    })
    paths = {row["path"] for row in sources["semantic_output"]["sources"]}
    assert set(output["files"]).issubset(paths) and str(extra.resolve()) in paths


def test_pdf_flow_requires_summary_events_before_sources_and_delivery_message():
    from partner.event_flows import build_flow_registry
    flow = build_flow_registry().get("pdf_report")
    assert flow.version == "2.1.0"
    assert flow.node("summaries").event_type == "presentation.run_summary_collect"
    assert flow.node("flow_graph").depends_on == ("summaries",)
    assert flow.node("flow_graph_verify").depends_on == ("flow_graph_render",)
    assert flow.node("sources").depends_on == ("flow_graph_verify",)
    assert flow.node("compose").event_type == "presentation.summary_message_compose"


def test_web_artifact_projection_and_authorised_download(tmp_path):
    root = _workspace(tmp_path)
    from partner.index.artifact_repository import init
    report = root / "report.pdf"; report.write_bytes(b"%PDF-test")
    artifact_id = init(root).register(path=str(report), kind="report_pdf",
                                      job_id="job_visible", media_type="application/pdf")
    client = _client(root)
    rows = client.get("/api/artifacts?job_id=job_visible").get_json()["artifacts"]
    row = next(item for item in rows if item["artifact_id"] == artifact_id)
    assert row["type"] == "report_pdf" and row["size_bytes"] == len(b"%PDF-test")
    assert row["previewable"] is True and row["produced_at"]
    response = client.get(row["download_url"])
    assert response.status_code == 200 and response.data == b"%PDF-test"
    preview = client.get(row["preview_url"])
    assert preview.status_code == 200 and preview.data == b"%PDF-test"
    denied = _client(root, instances=("01",)).get(row["download_url"])
    assert denied.status_code == 403


def test_reader_trace_separates_business_from_notification_events(tmp_path):
    root = _workspace(tmp_path)
    from partner.runtime.event_run_log import EventRunLog
    log = EventRunLog(root, "job_visible")
    log.event(phase="finished", flow_id="notify_x", flow_type="lifecycle_notification",
              node_id="compose", event_id="evt_notice",
              event_type="notification.lifecycle_compose",
              outputs={"ok": True, "message": "第一轮完成",
                       "semantic_output": {"lifecycle_phase": "event_completed"}},
              status="completed")
    client = _client(root)
    business = client.get("/api/jobs/job_visible/run-trace?view=business&limit=40").get_json()
    assert business["counts"]["business_events"] == 1
    assert business["counts"]["infrastructure_events"] == 1
    assert [row["event_id"] for row in business["events"]] == ["evt_visible"]
    audit = client.get("/api/jobs/job_visible/run-trace?view=all&limit=40").get_json()
    assert [row["event_id"] for row in audit["events"]] == ["evt_visible", "evt_notice"]


def test_loopback_launcher_mode_creates_session_without_printed_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    from partner.web.app import create_app
    client = create_app(workspace_root=str(tmp_path)).test_client()
    response = client.get("/api/session")
    assert response.status_code == 200
    body = response.get_json()
    assert body["subject"]["subject_id"] == "local-operator"
    assert body["subject"]["allowed_instances"] == ["01", "02", "03", "04", "05"]


def test_production_frontend_bundle_is_served(tmp_path):
    from partner.web.app import create_app
    response = create_app(workspace_root=str(tmp_path)).test_client().get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "/static/assets/index-" in html and ".js" in html and ".css" in html
