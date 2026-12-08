"""Tests for the auto-routed turn layer (chat vs work) and work bubbles."""
from __future__ import annotations

import json

from partner.web import chat as chat_store
from partner.web import turn


def _workspace(tmp_path):
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "config" / "api.json").write_text(json.dumps({
        "default_provider": "adream",
        "apis": {
            "adream": {"base_url": "http://127.0.0.1:1/v1", "api_key": "k",
                       "model": "deepseek-flash"},
            "qwen": {"base_url": "http://127.0.0.1:1/v1", "api_key": "k",
                     "model": "qwen3.8-max"},
            "broken": {"base_url": "", "api_key": "", "model": "no-key"},
        },
    }, ensure_ascii=False), encoding="utf-8")
    return ws


def test_model_catalog_lists_configured_models(tmp_path):
    catalog = turn.model_catalog(_workspace(tmp_path))
    models = [row["model"] for row in catalog["models"]]
    assert models == ["deepseek-flash", "qwen3.8-max"]
    assert catalog["default"] == "deepseek-flash"
    assert catalog["models"][0]["default"] is True


def test_path_for_model_maps_ids_to_providers(tmp_path):
    ws = _workspace(tmp_path)
    assert turn.path_for_model(ws, "deepseek-flash") == ""
    assert turn.path_for_model(ws, "qwen3.8-max") == "qwen"
    assert turn.path_for_model(ws, "qwen3.8-max") == "qwen"
    assert turn.path_for_model(ws, "") == ""
    assert turn.path_for_model(ws, "does-not-exist") is None


def test_router_marker_detection():
    assert chat_store.is_work_marker("WORK_REQUIRED")
    assert chat_store.is_work_marker(" work_required \n")
    assert not chat_store.is_work_marker("WORK_REQUIRED because the user asked")
    assert not chat_store.is_work_marker("可以直接回答：现在服务正常。")


def test_compose_work_text_includes_summary_and_links():
    result = {
        "status": "completed", "elapsed_seconds": 72.0,
        "summary": "服务健康，最近有 3 个 job。",
        "artifacts": [
            {"name": "结果总结.md", "download_url": "/api/artifacts/a1/download"},
        ],
    }
    text = turn.compose_work_text(result)
    assert "工作已完成" in text and "1 分 12 秒" in text
    assert "服务健康" in text
    assert "[结果总结.md](/api/artifacts/a1/download)" in text


def test_compose_work_text_reports_failure():
    text = turn.compose_work_text({
        "status": "failed", "elapsed_seconds": 5.0, "error": "模型超时",
        "summary": "", "artifacts": [],
    })
    assert "工作失败" in text
    assert "模型超时" in text


def test_finalize_work_message_writes_summary_and_artifacts(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    value = chat_store.append_exchange(
        workspace=ws, conversation_id="", user_text="整理一份服务状态简报",
        assistant_text="工作执行中…", assistant_status="running",
        assistant_extra={"kind": "work", "job_id": "job_test_1"},
    )
    monkeypatch.setattr(turn, "_record", lambda workspace, job_id: {
        "job_id": job_id, "status": "completed",
        "created_at": "2026-12-08T06:00:00+00:00",
        "updated_at": "2026-12-08T06:02:00+00:00",
    })
    monkeypatch.setattr(turn, "_artifact_rows", lambda workspace, job_id: [{
        "artifact_id": "artifact_1", "path": "state/run_logs/job_test_1/结果总结.md",
        "kind": "result_summary", "byte_size": 12,
    }])
    out = turn.finalize_work_message(ws, value["conversation_id"], value["message_id"])
    assert out is not None
    assert out["status"] == "done"
    assert "工作已完成" in out["text"]
    assert out["job_id"] == "job_test_1"
    stored = chat_store.get_conversation(ws, value["conversation_id"])
    assistant = stored["messages"][-1]
    assert assistant["status"] == "done"
    assert "工作已完成" in assistant["text"]


def test_finalize_work_message_keeps_running_job_untouched(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    value = chat_store.append_exchange(
        workspace=ws, conversation_id="", user_text="检查服务",
        assistant_text="工作执行中…", assistant_status="running",
        assistant_extra={"kind": "work", "job_id": "job_test_2"},
    )
    monkeypatch.setattr(turn, "_record", lambda workspace, job_id: {
        "job_id": job_id, "status": "running", "current_event_id": "execute",
    })
    assert turn.finalize_work_message(
        ws, value["conversation_id"], value["message_id"]) is None
