"""User signal -> docs proposal -> validation/approval/apply."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _signal() -> dict:
    return {"id": "sig_docs", "kind": "need",
            "summary": "文档里需要说明 canary 失败回执在哪里看", "consent_improve": True,
            "user_scope": "u1", "evidence_refs": []}


def _proposal() -> dict:
    return {"proposal_id": "chg_docs", "artifact_type": "docs", "rationale": "docs gap"}


def test_parse_body_and_diff():
    from partner.evolution.docs_proposal import build_unified_diff, parse_body

    parsed = parse_body('```json\n{"title":"FAQ","body":"内容"}\n```')
    assert parsed == {"title": "FAQ", "body": "内容"}
    assert parse_body("not json")["title"]
    diff = build_unified_diff("docs/rsi/x.md", "old\n", "old\nnew\n")
    assert "+++ b/docs/rsi/x.md" in diff and "+new" in diff


def test_propose_requires_docs_target_and_stores_receipt(tmp_path):
    from partner.evolution.docs_proposal import propose_docs_patch

    def fake_model(workspace, prompt):
        return json.dumps({"title": "失败回执", "body": "回执在 canary 目录。"})

    receipt = propose_docs_patch(
        tmp_path, ROOT, signal=_signal(), proposal=_proposal(),
        target="docs/rsi/evolution/flow-canary.md", model_call=fake_model,
        validate=False)
    assert receipt["ok"] is True
    assert receipt["title"] == "失败回执"
    assert receipt["validation"]["ok"] is True
    assert (tmp_path / "state/evolution/docs_proposals" / f"{receipt['docs_id']}.json").is_file()
    bad = propose_docs_patch(tmp_path, ROOT, signal=_signal(), proposal=_proposal(),
                             target="partner/events/project.py", model_call=fake_model,
                             validate=False)
    assert bad["ok"] is False


def test_public_docs_need_approval_and_local_docs_auto_apply(tmp_path):
    from partner.evolution.docs_proposal import apply_docs_patch, propose_docs_patch

    def fake_model(workspace, prompt):
        return json.dumps({"title": "补充", "body": "新内容"})

    public = propose_docs_patch(
        tmp_path, ROOT, signal=_signal(), proposal=_proposal(),
        target="docs/rsi/evolution/flow-canary.md", model_call=fake_model,
        validate=False)
    pending = apply_docs_patch(tmp_path, ROOT, public)
    assert pending["applied"] is False and pending["pending_approval"] is True

    local_root = tmp_path / "local_repo"
    (local_root / "docs-local").mkdir(parents=True)
    (local_root / "docs-local" / "notes.md").write_text("# notes\n", encoding="utf-8")
    local = propose_docs_patch(
        tmp_path, local_root, signal=_signal(), proposal=_proposal(),
        target="docs-local/notes.md", model_call=fake_model, validate=False)
    applied = apply_docs_patch(tmp_path, local_root, local)
    assert applied["applied"] is True
    assert "新内容" in (local_root / "docs-local/notes.md").read_text(encoding="utf-8")


def test_empty_model_body_is_rejected_not_applied(tmp_path):
    from partner.evolution.docs_proposal import propose_docs_patch

    def empty_model(workspace, prompt):
        return "thinking without json"

    receipt = propose_docs_patch(tmp_path, ROOT, signal=_signal(), proposal=_proposal(),
                                 target="docs/rsi/evolution/flow-canary.md",
                                 model_call=empty_model, validate=False)
    assert receipt["ok"] is False
    assert "no usable docs body" in receipt["reason"]
    assert receipt["applied"] is False
