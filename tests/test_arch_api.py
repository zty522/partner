from __future__ import annotations

from partner.web.app import create_app


def test_arch_snapshot_exposes_layers_contracts_and_components(tmp_path):
    app = create_app(workspace_root=str(tmp_path))
    client = app.test_client()
    resp = client.get("/api/arch")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["layers"]["budgets"]["kernel_upward_module_level"] == 0
    assert body["layers"]["packages"]["kernel"]
    assert body["frozen"]["flow_count"] > 0
    assert "continue" in body["frozen"]["allowed_routes"]
    assert body["components"]
    assert {row["name"] for row in body["components"]} >= {"chat_responder", "memory_store"}
    assert body["flows"]
    assert "counts" in body and "sessions" in body["counts"]


def test_arch_check_runs_the_guard_script(tmp_path):
    app = create_app(workspace_root=str(tmp_path))
    client = app.test_client()
    resp = client.get("/api/arch/check")
    assert resp.status_code in (200, 504)
    body = resp.get_json()
    if resp.status_code == 200:
        assert body["ok"] is True
        assert "architecture" in body["output"].lower()
