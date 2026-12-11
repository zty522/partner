#!/usr/bin/env python3
"""User signal -> docs proposal -> isolated validation -> apply/approve."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(Path.home() / "partner_workspace"))
    parser.add_argument("--repo-root", default=str(ROOT))
    parser.add_argument("--signal", required=True, help="user need/feedback summary")
    parser.add_argument("--kind", default="need")
    parser.add_argument("--need-key", default="docs_update")
    parser.add_argument("--user-scope", default="workspace")
    parser.add_argument("--target", default="docs/rsi/evolution/flow-canary.md")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--approve", action="store_true",
                        help="approve public docs application (operator approval)")
    parser.add_argument("--commit", action="store_true")
    parser.add_argument("--no-validation", action="store_true")
    args = parser.parse_args(argv)

    from partner.boot.composer import install

    install(force=True)
    from partner.evolution.change_router import route_signal
    from partner.evolution.docs_proposal import apply_docs_patch, propose_docs_patch
    from partner.evolution.user_signals import record_signal
    from partner.governance.evolution_events import append_evolution_event

    workspace = Path(args.workspace).expanduser().resolve()
    signal = record_signal(workspace, args.kind, args.signal, consent="improve",
                           user_scope=args.user_scope,
                           metadata={"need_key": args.need_key})
    if not signal.get("ok"):
        print(json.dumps(signal, ensure_ascii=False, indent=2))
        return 1
    signal_record = signal["signal"]
    draft = route_signal(workspace, signal_record, model_assist=False)
    if not draft.get("ok"):
        print(json.dumps(draft, ensure_ascii=False, indent=2))
        return 1
    proposal = draft["proposal"]
    if proposal.get("artifact_type") != "docs":
        print(json.dumps({"ok": False, "reason": "router did not choose docs",
                          "proposal": proposal}, ensure_ascii=False, indent=2))
        return 1
    receipt = propose_docs_patch(workspace, args.repo_root, signal=signal_record,
                                 proposal=proposal, target=args.target,
                                 validate=not args.no_validation)
    append_evolution_event(
        str(workspace), "change/docs_proposed", subject_id=receipt["docs_id"],
        project_id="agent_self_evolution",
        payload={"signal_id": signal_record["id"], "proposal_id": proposal["proposal_id"],
                 "target": receipt.get("target"), "title": receipt.get("title"),
                 "ok": receipt.get("ok"), "validation": receipt.get("validation", {}).get("checks")},
        idempotency_key=f"docs-proposed:{receipt['docs_id']}")
    applied = None
    if args.apply:
        applied = apply_docs_patch(workspace, args.repo_root, receipt,
                                   approved=args.approve, commit=args.commit)
        if applied.get("applied"):
            append_evolution_event(
                str(workspace), "change/docs_applied", subject_id=receipt["docs_id"],
                project_id="agent_self_evolution",
                payload={"signal_id": signal_record["id"], "target": receipt.get("target"),
                         "public": applied.get("public"), "commit": applied.get("commit")},
                idempotency_key=f"docs-applied:{receipt['docs_id']}")
    summary = {
        "ok": bool(receipt.get("ok")),
        "signal_id": signal_record["id"], "proposal_id": proposal["proposal_id"],
        "artifact_type": proposal["artifact_type"], "risk_level": proposal["risk_level"],
        "requires_approval": proposal["requires_approval"],
        "docs_id": receipt["docs_id"], "target": receipt.get("target"),
        "title": receipt.get("title"), "source": receipt.get("source"),
        "validation_ok": bool((receipt.get("validation") or {}).get("ok")),
        "applied": bool((applied or {}).get("applied")),
        "pending_approval": bool((applied or {}).get("pending_approval")),
        "commit": (applied or {}).get("commit"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
