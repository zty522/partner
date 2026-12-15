"""Automatic feedback observer: infer, write docs-local, route, idempotent."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _conversation(workspace: Path, user_text: str, *, conversation_id="conv_abcdef123456",
                  tag: str = ""):
    root = workspace / "conversations"
    root.mkdir(parents=True, exist_ok=True)
    data = {"conversation_id": conversation_id, "title": "t",
            "messages": [
                {"message_id": f"msg_a1{tag}", "role": "assistant", "text": "结果如下...",
                 "status": "done", "ts": "2026-12-11T00:00:00"},
                {"message_id": f"msg_u1{tag}", "role": "user", "text": user_text,
                 "status": "done", "ts": "2026-12-11T00:01:00"},
            ]}
    (root / f"{conversation_id}.json").write_text(json.dumps(data), encoding="utf-8")


def test_detect_feedback_categories():
    from partner.evolution.feedback_observer import detect_feedback

    assert detect_feedback("这个结果不对，重来")["kind"] == "outcome_feedback"
    assert detect_feedback("以后回答简短一点")["kind"] == "preference"
    assert detect_feedback("希望能支持 docx 导出")["kind"] == "need"
    assert detect_feedback("谢谢，很好")["sentiment"] == "positive"
    assert detect_feedback("今天天气怎么样") is None


def test_tick_writes_local_docs_signal_and_proposal(tmp_path):
    from partner.evolution.feedback_observer import tick
    from partner.evolution.user_signals import list_signals

    _conversation(tmp_path, "这个结果不对，我需要的是 docx 导出")
    result = tick(tmp_path, now=1_700_000_000)
    assert result["signals"] == 1 and result["proposals"] == 1
    signals = list_signals(tmp_path)
    assert signals[-1]["source"] == "feedback_observer"
    assert signals[-1]["metadata"]["conversation_id"] == "conv_abcdef123456"
    observation_files = list((tmp_path / "docs-local/observations").glob("observer-*.md"))
    assert observation_files and "导出" in observation_files[0].read_text(encoding="utf-8")
    assert (tmp_path / "state/evolution/change_proposals.jsonl").is_file()

    second = tick(tmp_path, now=1_700_000_100)
    assert second["signals"] == 0 and second["processed"] == 0


def test_observer_ignores_plain_chat(tmp_path):
    from partner.evolution.feedback_observer import tick

    _conversation(tmp_path, "你好，介绍一下你自己")
    result = tick(tmp_path)
    assert result["signals"] == 0
    assert not list((tmp_path / "docs-local/observations").glob("*.md"))


def test_observed_style_preference_is_personalizable(tmp_path):
    from partner.evolution.feedback_observer import tick
    from partner.evolution.user_signals import list_signals

    _conversation(tmp_path, "以后回答简短一点")
    result = tick(tmp_path)
    assert result["signals"] == 1
    signal = list_signals(tmp_path)[-1]
    assert signal["kind"] == "preference"
    assert signal["consent_personalize"] is True


def test_observer_queues_public_docs_candidate_without_applying(tmp_path):
    from partner.evolution.feedback_observer import tick
    from partner.evolution.observer_docs import list_queue

    _conversation(tmp_path, "文档里需要说明 canary 失败回执在哪里看")
    target = tmp_path.parent / "docs_target.md"
    # validate=False keeps the test offline; the real observer validates in an
    # isolated source tree via docs_candidate.
    result = tick(tmp_path, docs_validate=False,
                  docs_model=lambda workspace, prompt: json.dumps(
                      {"title": "失败回执", "body": "回执在 canary 目录。"}))
    assert result["signals"] == 1
    assert result["docs_queued"] == 1
    queue = list_queue(tmp_path)
    assert queue and queue[-1]["status"] == "proposed"
    assert queue[-1]["target"] == "docs/rsi/evolution/flow-canary.md"
    # public doc in the real repo must not be modified by the observer
    real = Path(__file__).resolve().parents[1] / "docs/rsi/evolution/flow-canary.md"
    assert "回执在 canary 目录。" not in real.read_text(encoding="utf-8")


def test_queued_public_docs_reject_and_approve(tmp_path, monkeypatch):
    from partner.evolution import observer_docs
    from partner.evolution.feedback_observer import tick
    from partner.evolution.observer_docs import decide_queued_docs, list_queue

    _conversation(tmp_path, "文档里需要说明 canary 失败回执在哪里看")
    result = tick(tmp_path, docs_validate=False,
                  docs_model=lambda workspace, prompt: json.dumps(
                      {"title": "回执", "body": "内容"}))
    docs_id = list_queue(tmp_path)[-1]["docs_id"]
    rejected = decide_queued_docs(tmp_path, ROOT, docs_id, decision="rejected",
                                  reason="not needed")
    assert rejected["ok"] is True
    assert list_queue(tmp_path)[-1]["status"] == "rejected"

    _conversation(tmp_path, "文档里需要说明 quality 字段怎么读",
                  conversation_id="conv_bbb123456789", tag="b")
    tick(tmp_path, docs_validate=False,
         docs_model=lambda workspace, prompt: json.dumps({"title": "T", "body": "B"}))
    docs_id2 = list_queue(tmp_path)[-1]["docs_id"]
    monkeypatch.setattr(observer_docs, "apply_docs_patch",
                        lambda *a, **k: {"applied": True, "commit": {"ok": True}})
    approved = decide_queued_docs(tmp_path, ROOT, docs_id2, decision="approved",
                                  actor="test")
    assert approved["ok"] is True
    assert list_queue(tmp_path)[-1]["status"] == "applied"


def test_observer_feed_and_evidence_refs(tmp_path):
    from partner.evolution.feedback_observer import (observer_evidence_refs,
                                                     observer_feed, tick)

    _conversation(tmp_path, "这个结果不对")
    tick(tmp_path, docs_candidate=False)
    feed = observer_feed(tmp_path)
    assert feed["counts"]["signals"] >= 1
    assert feed["signals"][-1]["source"] == "feedback_observer"
    refs = observer_evidence_refs(tmp_path)
    assert any(ref.startswith("observer_signal:") for ref in refs)


def test_runtime_auto_lab_includes_observer_evidence(tmp_path, monkeypatch):
    from partner.evolution.auto_lab import maybe_trigger_runtime_auto_lab
    from partner.evolution.feedback_observer import tick

    _conversation(tmp_path, "这个结果不对")
    tick(tmp_path, docs_candidate=False)
    calls = []

    def starter(workspace, **kwargs):
        calls.append(kwargs)
        return {"started": True, "job_id": "job_observer_lab"}

    monkeypatch.setenv("PARTNER_AUTO_LAB_RUNTIME", "1")
    result = maybe_trigger_runtime_auto_lab(tmp_path, job_id="job_fail", status="failed",
                                            project_id="p", flow_type="quick_action",
                                            starter=starter)
    assert result["ok"] is True
    evidence = calls[0]["evidence"]
    assert any(str(value).startswith("observer_signal:") for value in evidence)


def test_normal_chat_self_evolution_request_enqueues_auto(tmp_path, monkeypatch):
    from partner.evolution import feedback_observer, queue

    calls = []
    monkeypatch.setattr(queue, "enqueue", lambda workspace, text, **kwargs: calls.append((text, kwargs)) or {"ok": True})
    _conversation(tmp_path, "请对 Partner 自身做一次自进化：把工作台气泡里的轨迹放到正文前。")
    result = feedback_observer.tick(tmp_path)
    assert result["signals"] >= 1
    assert calls and calls[0][1].get("origin") == "auto"
    assert calls[0][1].get("apply") is True
    assert calls[0][1].get("metadata", {}).get("conversation_id")
    assert "自进化" in calls[0][0]


def test_self_evolution_detector_rejects_plain_chat():
    from partner.evolution.feedback_observer import detect_self_evolution_request

    assert detect_self_evolution_request("请对 Partner 自身做一次自进化，优化气泡呈现") is True
    assert detect_self_evolution_request("你好，介绍一下你自己") is False


def test_self_evolution_detector_t3_research_is_not_evolution():
    from partner.evolution.feedback_observer import detect_self_evolution_request

    t3 = "检索并综述 2026 RSI（递归自我改进）在 coding agent 的代表工作与风控，给出 3 条要点"
    assert detect_self_evolution_request(t3) is False
    assert detect_self_evolution_request("什么是以自我改进为目标的 RSI 研究？") is False
    # A generic UI phrase without an explicit Partner target is not enough either.
    assert detect_self_evolution_request("优化气泡呈现") is False


def test_self_evolution_detector_t4_explicit_partner_request():
    from partner.evolution.feedback_observer import detect_self_evolution_request

    assert detect_self_evolution_request(
        "请对 Partner 自身做一次自进化，优化工作台气泡里的代码块呈现。") is True
    assert detect_self_evolution_request("把工作台的气泡改成固定宽度") is True
    assert detect_self_evolution_request("修复你自己：工作区文件读取失败") is True
