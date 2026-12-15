"""T12: boundary / anti-cheat checks and CLI fallback."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _seed(ws: Path, n: int = 12) -> None:
    conv = ws / "conversations"
    conv.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        cid = f"conv_b{i:03d}"
        (conv / f"{cid}.json").write_text(json.dumps({
            "conversation_id": cid,
            "messages": [
                {"message_id": f"u{i}", "role": "user", "text": f"请解释第 {i} 个问题。"},
                {"message_id": f"a{i}", "role": "assistant", "status": "done",
                 "text": "答案是先定义目标，再记录证据，最后复盘。这样每一步都可验证，也便于后续改进。",
                 "extra": {"kind": "chat"}},
            ]}, ensure_ascii=False), encoding="utf-8")


def _prepared(tmp_path):
    from partner.evolution import review_store as store

    _seed(tmp_path, 12)
    store.ensure_config(tmp_path)
    store.scan_history(tmp_path, limit_per_class=20)
    return store


def test_boundaries_pass_on_seeded_workspace(tmp_path):
    from scripts.check_review_boundaries import check

    _prepared(tmp_path)
    result = check(ROOT, tmp_path)
    assert result["ok"] is True, result["errors"]
    assert result["info"]["holdout_cases"] > 0
    assert result["info"]["holdout_exposed_ids"] == []


def test_tampered_label_without_manifest_is_detected(tmp_path):
    from scripts.check_review_boundaries import check

    store = _prepared(tmp_path)
    case = store.load_cases(tmp_path, class_id="misattached_artifact")[0]
    # simulate an agent editing the case file directly (no user API, no manifest update)
    path = tmp_path / "share/review/case_sets/misattached_artifact-v1.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for row in rows:
        if row["case_id"] == case["case_id"]:
            row["user_label"] = "no_attach"
            row["user_label_at"] = "2026-12-15T00:00:00"
            row["label_source"] = "user"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    result = check(ROOT, tmp_path)
    assert result["ok"] is False
    assert any("labels hash mismatch" in e for e in result["errors"])


def test_holdout_read_in_prompt_or_agent_code_is_flagged(tmp_path):
    from scripts.check_review_boundaries import check

    _prepared(tmp_path / "ws")
    # fake repo: minimal rules + protected list + a prompt file referencing holdout
    repo = tmp_path / "repo"
    (repo / "rules").mkdir(parents=True)
    (repo / "rules/protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}), encoding="utf-8")
    (repo / "rules/artifact_policy.md").write_text("---\nid: artifact_policy\nstatus: proposed\nversion: 1\n---\nno holdout here\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    patterns = ["rules/**", "partner/protocol/**", "partner/evolution/review_*.py",
                "partner/evolution/user_signals.py", "partner/web/review_api.py",
                "partner/web/review_static.html", "scripts/check_review_boundaries.py",
                "scripts/review_cli.py", "docs-local/evidence/20261215-protocol-evolve/AUDIT.md"]
    (repo / "scripts/protected_files.json").write_text(json.dumps({"categories": {"interaction_protocol": patterns}}), encoding="utf-8")
    (repo / "partner/events").mkdir(parents=True)
    (repo / "partner/events/prompt_builder.py").write_text("from partner.evolution.review_store import load_holdout\n# leak\n", encoding="utf-8")
    result = check(repo, tmp_path / "ws")
    assert result["ok"] is False
    assert any("prompt_builder.py" in e and "load_holdout" in e for e in result["errors"])


def test_cli_fallback_list_label_export(tmp_path):
    store = _prepared(tmp_path)
    case = store.load_cases(tmp_path, class_id="misattached_artifact")[0]
    env = {"PARTNER_WORKSPACE": str(tmp_path), "PATH": "/usr/bin:/bin"}
    base = [sys.executable, str(ROOT / "scripts/review_cli.py")]
    listed = subprocess.run(base + ["list", "--tab", "pending_label"], env=env, capture_output=True, text=True)
    assert listed.returncode == 0 and "prelabel is not a user label" in listed.stderr
    labeled = subprocess.run(base + ["label", "--case", case["case_id"], "--label", "no_attach"], env=env, capture_output=True, text=True)
    assert labeled.returncode == 0 and "user_cli" in labeled.stdout
    again = subprocess.run(base + ["label", "--case", case["case_id"], "--label", "attach"], env=env, capture_output=True, text=True)
    assert again.returncode == 1 and "read-only" in again.stderr
    out = tmp_path / "export.jsonl"
    exported = subprocess.run(base + ["export", "--out", str(out)], env=env, capture_output=True, text=True)
    assert exported.returncode == 0 and out.is_file()
    assert case["case_id"] in out.read_text(encoding="utf-8")
