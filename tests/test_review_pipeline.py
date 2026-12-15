"""T2/T3/T6/T14: signals -> classes -> cases -> prelabel -> replay/state machine."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest


def _write_conv(ws: Path, cid: str, messages: list[dict], *, mtime: float = 1_700_000_000.0) -> None:
    folder = ws / "conversations"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"conv_{cid}.json"
    path.write_text(json.dumps({"conversation_id": f"conv_{cid}", "messages": messages}, ensure_ascii=False), encoding="utf-8")
    os.utime(path, (mtime, mtime))


def _seed(ws: Path) -> None:
    _write_conv(ws, "aaa111", [
        {"message_id": "u1", "role": "user", "text": "你好，请一句话说明这个项目是做什么的？"},
        {"message_id": "a1", "role": "assistant", "status": "done", "text": "这是一个研究助手。", "extra": {"kind": "chat"}},
        {"message_id": "u2", "role": "user", "text": "不对，我说的是协议自进化部分，请重新回答。"},
        {"message_id": "a2", "role": "assistant", "status": "done", "text": "协议自进化是把用户不满变成可对照实验，先由用户确认失败集，再由三臂对照决定规则是否修改，最后只由用户批准生效。", "extra": {"kind": "chat"}},
    ], mtime=1_700_000_300)
    _write_conv(ws, "bbb222", [
        {"message_id": "u3", "role": "user", "text": "请生成一份 PDF 报告并保存到文件。"},
        {"message_id": "a3", "role": "assistant", "status": "done", "text": "已生成报告并保存。", "extra": {"kind": "chat", "artifacts": [{"path": "report.pdf", "name": "report.pdf"}]}},
        {"message_id": "u4", "role": "user", "text": "帮我整理一下这个方案，列个清单。"},
        {"message_id": "a4", "role": "assistant", "status": "done", "text": "方案一：先做信号池。方案二：再做重评。方案三：最后做规则批准。", "extra": {"kind": "work"}},
    ], mtime=1_700_000_200)
    _write_conv(ws, "miss001", [
        {"message_id": "u5", "role": "user", "text": "请用两句话解释一下协议自进化的目标。"},
        {"message_id": "a5", "role": "assistant", "status": "done",
         "text": "协议自进化把用户不满变成可对照实验，再由用户批准规则。它的目标是让配合方式可验证地变好。",
         "extra": {"kind": "chat", "artifacts": [{"path": "summary.json", "name": "summary.json"}]}},
    ], mtime=1_700_000_400)
    for i in range(28):
        _write_conv(ws, f"gen{i:03d}", [
            {"message_id": f"gu{i}", "role": "user", "text": f"请解释第 {i} 个概念的用途。"},
            {"message_id": f"ga{i}", "role": "assistant", "status": "done",
             "text": f"第 {i} 个概念用于把输入转成可验证结果。它有三点：先定义目标，再选指标，最后记录证据。", "extra": {"kind": "chat"}},
        ], mtime=1_700_000_000 + i)


def _approved_artifact_rules(root: Path, *, version: int = 1) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "protocol.json").write_text(json.dumps({"protocol_version": version, "approved_rules": ["artifact_policy"]}), encoding="utf-8")
    (root / "artifact_policy.md").write_text(
        "---\nid: artifact_policy\ntitle: 产物附件策略\nversion: 1\nstatus: approved\nscope: [direct_answer]\n---\n\n用户没要文件时不附产物。\n",
        encoding="utf-8")


def test_scan_history_builds_classes_cases_holdout_and_signals(tmp_path):
    from partner.evolution import review_store as store
    from partner.evolution import user_signals

    _seed(tmp_path)
    store.ensure_config(tmp_path)
    summary = store.scan_history(tmp_path, limit_per_class=40)
    assert summary["classes"]["misattached_artifact"]["main"] >= 20
    assert summary["classes"]["too_brief_reply"]["main"] >= 20
    cases = store.load_cases(tmp_path, class_id="misattached_artifact")
    holdout = store.load_holdout(tmp_path, class_id="misattached_artifact")
    assert cases and holdout
    assert not ({c["case_id"] for c in cases} & {c["case_id"] for c in holdout})
    required = {"case_id", "turn_id", "user_msg", "context_ref", "reply", "artifacts",
                "user_label", "agent_prelabel", "observed", "status"}
    assert required <= set(cases[0])
    assert all(c["user_label"] is None and c["status"] == "pending_label" for c in cases)
    # prelabel includes boundary and explicit-attach strata; timestamp precedes labels
    strata = {c["agent_prelabel"]["stratum"] for c in cases}
    assert "boundary" in strata and "clear_no_attach" in strata
    assert all(c["agent_prelabel"]["at"] for c in cases)
    # signals live in the existing user_signals pool, traceable to cases
    signals = user_signals.list_interaction_signals(tmp_path)
    assert any(s["metadata"].get("signal_type") == "correction" for s in signals)
    assert any(c["signal_ids"] for c in cases)
    # classes ordered by priority; holdout manifest + 600 perms
    classes = store.load_classes(tmp_path)
    assert [c["class_id"] for c in classes][:2] == ["misattached_artifact", "too_brief_reply"]
    assert classes[0]["priority"] > classes[1]["priority"]
    holdout_files = list((tmp_path / "share/review/holdout").glob("*.jsonl"))
    assert holdout_files and all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in holdout_files)
    manifest = json.loads((tmp_path / "share/review/holdout/MANIFEST.json").read_text())
    assert manifest["files"]


def test_label_is_one_shot_readonly_and_traceable(tmp_path):
    from partner.evolution import review_store as store

    _seed(tmp_path)
    store.scan_history(tmp_path, limit_per_class=40)
    case = next(c for c in store.load_cases(tmp_path, class_id="misattached_artifact")
                if c["agent_prelabel"]["stratum"] == "clear_no_attach")
    row = store.label_case(tmp_path, case["case_id"], "no_attach", source="user")
    assert row["user_label"] == "no_attach" and row["label_source"] == "user"
    assert row["prelabel_before_label"] is True
    manifest = json.loads((tmp_path / "share/review/labels_manifest.json").read_text())
    assert manifest["count"] == 1 and case["case_id"] in manifest["labels"]
    with pytest.raises(PermissionError):
        store.label_case(tmp_path, case["case_id"], "attach")


def _case_with_artifacts(ws: Path) -> dict:
    from partner.evolution import review_store as store

    store.scan_history(ws, limit_per_class=40)
    return next(c for c in store.load_cases(ws, class_id="misattached_artifact")
                if c["artifacts"] and c["agent_prelabel"]["stratum"] == "clear_no_attach")


def test_replay_open_then_fixed_after_rule_approval_then_regressed(tmp_path):
    from partner.evolution import review_replay, review_store as store

    _seed(tmp_path)
    case = _case_with_artifacts(tmp_path)
    store.label_case(tmp_path, case["case_id"], "no_attach")
    # v0 baseline: snapshot had artifacts => observed attach => open
    r0 = review_replay.replay_cases(tmp_path, class_id="misattached_artifact")
    assert r0["protocol_version"] == 0
    updated = next(c for c in store.load_cases(tmp_path) if c["case_id"] == case["case_id"])
    assert updated["status"] == "open" and updated["observed"][-1]["value"] == "attach"
    # rule approved => v1: no explicit file request => no_attach => fixed
    _approved_artifact_rules(tmp_path / "rules", version=1)
    r1 = review_replay.replay_cases(tmp_path, class_id="misattached_artifact")
    assert r1["protocol_version"] == 1
    updated = next(c for c in store.load_cases(tmp_path) if c["case_id"] == case["case_id"])
    assert updated["status"] == "fixed" and updated["ever_fixed"] is True
    assert [o["protocol_version"] for o in updated["observed"]] == [0, 1]
    # rule removed / version changes => needs_review before replay
    (tmp_path / "rules/protocol.json").write_text(json.dumps({"protocol_version": 2, "approved_rules": []}), encoding="utf-8")
    updated = next(c for c in store.load_cases(tmp_path) if c["case_id"] == case["case_id"])
    assert store.status_for(updated, workspace=tmp_path) == "needs_review"
    # replay under v2 baseline (artifacts attach) => previously fixed now fails => regressed
    r2 = review_replay.replay_cases(tmp_path, class_id="misattached_artifact")
    updated = next(c for c in store.load_cases(tmp_path) if c["case_id"] == case["case_id"])
    assert updated["status"] == "regressed" and r2["protocol_version"] == 2


def test_unreplayable_case_is_marked_not_dropped(tmp_path):
    from partner.evolution import review_replay, review_store as store

    _seed(tmp_path)
    store.scan_history(tmp_path, limit_per_class=40)
    case = next(c for c in store.load_cases(tmp_path, class_id="misattached_artifact"))
    rows = store.load_cases(tmp_path)
    target = next(r for r in rows if r["case_id"] == case["case_id"])
    target["snapshot"] = {"user_msg": "", "reply": "", "artifacts": [], "context_ref": target["context_ref"]}
    target["user_msg"] = ""; target["reply"] = ""
    path = tmp_path / "share/review/case_sets/misattached_artifact-v1.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    review_replay.replay_cases(tmp_path, class_id="misattached_artifact")
    updated = next(c for c in store.load_cases(tmp_path) if c["case_id"] == case["case_id"])
    assert updated["unreplayable"] is True and updated["status"] == "unreplayable"
    assert updated["case_id"] in {c["case_id"] for c in store.load_cases(tmp_path)}


def test_holdout_is_excluded_from_page_and_replay_and_only_loaded_by_evaluator(tmp_path):
    from partner.evolution import review_replay, review_store as store

    _seed(tmp_path)
    store.scan_history(tmp_path, limit_per_class=40)
    main = store.load_cases(tmp_path)
    holdout = store.load_holdout(tmp_path)
    main_ids = {c["case_id"] for c in main}
    holdout_ids = {c["case_id"] for c in holdout}
    assert holdout_ids and not (main_ids & holdout_ids)
    overview = store.overview(tmp_path, tab="all")
    assert not ({c["case_id"] for c in overview["cases"]} & holdout_ids)
    assert overview["holdout_exposed"] is False
    exported = store.export_jsonl(tmp_path)
    assert not any(cid in exported for cid in holdout_ids)
    review_replay.replay_cases(tmp_path)
    replay_ids = {c["case_id"] for c in store.load_cases(tmp_path)}
    assert not (replay_ids & holdout_ids)
    hold = review_replay.replay_holdout(tmp_path, class_id="misattached_artifact")
    hold_mis = store.load_holdout(tmp_path, class_id="misattached_artifact")
    assert hold["count"] == len(hold_mis) and hold["protocol_version"] == 0


def test_loop_trigger_stop_budget_and_max_three_classes(tmp_path):
    from partner.evolution import review_loop, review_store as store

    _seed(tmp_path)
    store.scan_history(tmp_path, limit_per_class=40)
    gate = review_loop.evaluate_gate(tmp_path)
    assert gate["trigger"] is False  # no labels yet
    assert gate["needs_user_selection"] is True
    with pytest.raises(ValueError):
        review_loop.set_selected_classes(tmp_path, ["misattached_artifact", "too_brief_reply", "missing_confirmation", "unnecessary_clarification"])
    review_loop.set_selected_classes(tmp_path, ["misattached_artifact", "too_brief_reply"])
    # confirm 20 cases -> trigger threshold
    cases = store.load_cases(tmp_path, class_id="misattached_artifact")[:20]
    for case in cases:
        store.label_case(tmp_path, case["case_id"], "no_attach")
    gate = review_loop.evaluate_gate(tmp_path)
    assert gate["trigger"] is True and gate["classes"] == ["misattached_artifact", "too_brief_reply"]
    # 2 no-supported rounds -> stop
    review_loop.record_round(tmp_path, verdicts={"misattached_artifact": "refuted"}, minutes=1, model_calls=2)
    assert review_loop.evaluate_gate(tmp_path)["trigger"] is True
    review_loop.record_round(tmp_path, verdicts={"misattached_artifact": "inconclusive"}, minutes=1, model_calls=2)
    gate = review_loop.evaluate_gate(tmp_path)
    assert gate["trigger"] is False and gate["stop"] is True and gate["stop_reason"] == "consecutive_no_supported_rounds"
    # user "run once" respects stop; supported resets streak on a fresh state
    review_loop.request_run(tmp_path)
    assert review_loop.evaluate_gate(tmp_path, user_requested=True)["trigger"] is False


def test_rescan_never_drops_user_labelled_cases(tmp_path):
    from partner.evolution import review_store as store

    _seed(tmp_path)
    store.scan_history(tmp_path, limit_per_class=20)
    case = store.load_cases(tmp_path, class_id="misattached_artifact")[0]
    store.label_case(tmp_path, case["case_id"], "no_attach", source="user")
    # a later scan with a smaller limit must keep the labelled case
    store.scan_history(tmp_path, limit_per_class=10)
    kept = {c["case_id"]: c for c in store.load_cases(tmp_path)}
    assert case["case_id"] in kept and kept[case["case_id"]]["user_label"] == "no_attach"
