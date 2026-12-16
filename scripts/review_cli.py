#!/usr/bin/env python3
"""CLI fallback for protocol-evolve review (T4/T5/T14).

User actions:
  review_cli.py status [--class CLASS]
  review_cli.py list --tab pending_label [--class CLASS]
  review_cli.py scan
  review_cli.py replay [--class CLASS]
  review_cli.py label --case CASE_ID --label LABEL   # explicit user action; one-shot
  review_cli.py export [--class CLASS] [--out FILE]
  review_cli.py run-once
  review_cli.py select-classes CLASS [CLASS ...]
  review_cli.py rules                              # list proposed/approved rule drafts
  review_cli.py rules-approve RULE_ID [RULE_ID ...]  # USER approval: bumps version + ledger
  review_cli.py rubric-approve                     # USER approval of too-brief rubric
  review_cli.py experiment [--smoke]               # T8 three-arm deterministic replay
  review_cli.py anchor-check [--anchor FILE]       # T11 anchor regression
  review_cli.py rubric-check                       # deterministic too-brief judge on case set
  review_cli.py patches                            # list proposed rule patches
  review_cli.py patch-approve PATCH_ID [--note N]  # USER approval: apply patch + version+1
  review_cli.py board                              # unified card-board summary (todo/done/rejected)
  review_cli.py rules-reject RULE_ID [...] [--reason R]   # USER: reject drafts / revoke approved rules
  review_cli.py rubric-reject [--reason R]         # USER: reject or revoke the too-brief rubric
  review_cli.py patch-reject PATCH_ID [--reason R] # USER: reject a proposed patch (never applies it)
  review_cli.py migrate-items                      # P0: lossless case_sets -> items.jsonl
  review_cli.py checks                             # P1: list checks + proposals
  review_cli.py check-approve CHECK_ID|PROPOSAL_ID [--note N]   # USER: activate/approve (trial=20)
  review_cli.py check-reject CHECK_ID|PROPOSAL_ID [--reason R]  # USER: reject proposal/check
  review_cli.py check-retire CHECK_ID [--reason R]              # USER: retire active check
  review_cli.py items [--check ID] [--status S]    # P0: list v2 items
  review_cli.py item-label ITEM_ID --label LABEL   # USER: one-shot item label
  review_cli.py pair ITEM_ID                       # user-triggered A/B rewrite (LLM)
  review_cli.py pair-choose PAIR_ID --choice A|B   # USER: pairwise preference (one-shot)
  review_cli.py discuss ITEM [--message TEXT] [--role user|agent] [--reply|--no-reply]
                                                   # per-item thread: rule:ID / rubric / patch:ID / case:ID
                                                   # (user message auto-replies with the design assistant;
                                                   #  agent messages can append context/answers)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from partner.evolution import (protocol_approval, protocol_experiment, protocol_patch,  # noqa: E402
                                review_checks, review_discuss, review_items, review_loop,
                                review_pairwise, review_replay, review_store)
from partner.protocol.reply_rubric import evaluate_cases  # noqa: E402


def _workspace(args) -> Path:
    return Path(args.workspace or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace").expanduser().resolve()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="protocol-evolve review CLI (fallback for /review)")
    parser.add_argument("--workspace", default="")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status")
    p.add_argument("--class", dest="class_id", default="")
    p = sub.add_parser("list")
    p.add_argument("--tab", default="pending_label")
    p.add_argument("--class", dest="class_id", default="")
    sub.add_parser("scan")
    p = sub.add_parser("replay")
    p.add_argument("--class", dest="class_id", default="")
    p = sub.add_parser("label")
    p.add_argument("--case", required=True)
    p.add_argument("--label", required=True)
    p = sub.add_parser("export")
    p.add_argument("--class", dest="class_id", default="")
    p.add_argument("--out", default="")
    sub.add_parser("run-once")
    p = sub.add_parser("select-classes")
    p.add_argument("classes", nargs="+")
    sub.add_parser("rules")
    p = sub.add_parser("rules-approve")
    p.add_argument("rule_ids", nargs="+")
    p.add_argument("--note", default="")
    p = sub.add_parser("rubric-approve")
    p.add_argument("--note", default="")
    p = sub.add_parser("experiment")
    p.add_argument("--smoke", action="store_true")
    p = sub.add_parser("anchor-check")
    p.add_argument("--anchor", default="")
    sub.add_parser("rubric-check")
    sub.add_parser("patches")
    p = sub.add_parser("patch-approve")
    p.add_argument("patch_id")
    p.add_argument("--note", default="")
    sub.add_parser("board")
    p = sub.add_parser("rules-reject")
    p.add_argument("rule_ids", nargs="+")
    p.add_argument("--reason", default="")
    p = sub.add_parser("rubric-reject")
    p.add_argument("--reason", default="")
    p = sub.add_parser("patch-reject")
    p.add_argument("patch_id")
    p.add_argument("--reason", default="")
    sub.add_parser("migrate-items")
    sub.add_parser("checks")
    p = sub.add_parser("check-approve")
    p.add_argument("target_id")
    p.add_argument("--note", default="")
    p = sub.add_parser("check-reject")
    p.add_argument("target_id")
    p.add_argument("--reason", default="")
    p = sub.add_parser("check-retire")
    p.add_argument("target_id")
    p.add_argument("--reason", default="")
    p = sub.add_parser("items")
    p.add_argument("--check", dest="check_id", default="")
    p.add_argument("--status", default="")
    p = sub.add_parser("item-label")
    p.add_argument("item_id")
    p.add_argument("--label", required=True)
    p = sub.add_parser("pair")
    p.add_argument("item_id")
    p = sub.add_parser("pair-choose")
    p.add_argument("pair_id")
    p.add_argument("--choice", required=True)
    p = sub.add_parser("discuss")
    p.add_argument("item")
    p.add_argument("--message", default="")
    p.add_argument("--role", choices=["user", "agent"], default="user")
    p.add_argument("--reply", action="store_true")
    p.add_argument("--no-reply", action="store_true")
    args = parser.parse_args(argv)
    ws = _workspace(args)
    try:
        if args.cmd == "status":
            data = review_store.overview(ws, tab="all", class_id=args.class_id or None)
            print(json.dumps({"protocol": data["protocol"], "tabs": data["tabs"], "counts": data["counts"],
                              "last_reviewed_at": data["last_reviewed_at"], "classes": data["classes"]},
                             ensure_ascii=False, indent=2))
        elif args.cmd == "list":
            data = review_store.overview(ws, tab=args.tab, class_id=args.class_id or None)
            for case in data["cases"]:
                print(f"{case['case_id']}\t{case['class_id']}\t{case['status']}\tprelabel={case['agent_prelabel'].get('label')}\tlabel={case.get('user_label')}\t{case.get('user_msg','')[:60]}")
            print(f"-- {len(data['cases'])} case(s); prelabel is not a user label", file=sys.stderr)
        elif args.cmd == "scan":
            print(json.dumps(review_store.scan_history(ws), ensure_ascii=False, indent=2))
        elif args.cmd == "replay":
            print(json.dumps(review_replay.replay_cases(ws, class_id=args.class_id or None), ensure_ascii=False, indent=2))
        elif args.cmd == "label":
            row = review_store.label_case(ws, args.case, args.label, source="user_cli")
            print(json.dumps({"case_id": row["case_id"], "user_label": row["user_label"],
                              "status": row["status"], "label_source": row["label_source"]}, ensure_ascii=False))
        elif args.cmd == "export":
            text = review_store.export_jsonl(ws, class_id=args.class_id or None)
            if args.out:
                Path(args.out).write_text(text, encoding="utf-8")
                print(f"wrote {args.out} ({len(text.splitlines())} cases; holdout excluded)")
            else:
                sys.stdout.write(text)
        elif args.cmd == "run-once":
            review_loop.request_run(ws)
            print(json.dumps(review_loop.evaluate_gate(ws, user_requested=True), ensure_ascii=False, indent=2))
        elif args.cmd == "select-classes":
            state = review_loop.set_selected_classes(ws, args.classes)
            print(json.dumps(state, ensure_ascii=False, indent=2))
        elif args.cmd == "rules":
            protocol_approval.ensure_rubric(ws)
            print(json.dumps(protocol_approval.list_rule_drafts(), ensure_ascii=False, indent=2))
        elif args.cmd == "rules-approve":
            print(json.dumps(protocol_approval.approve_rules(
                ws, args.rule_ids, approver="user", note=args.note), ensure_ascii=False, indent=2))
        elif args.cmd == "rubric-approve":
            print(json.dumps(protocol_approval.approve_rubric(
                ws, approver="user", note=args.note), ensure_ascii=False, indent=2))
        elif args.cmd == "experiment":
            result = protocol_experiment.run_attachment_experiment(ws, smoke=bool(args.smoke))
            print(json.dumps({"final": result["final"], "label_source": result["label_source"],
                              "verdict": result["verdict"].get("verdict"),
                              "arms": {k: v["metrics"]["misattach_rate"] for k, v in result["arms"].items()},
                              "out_dir": result["out_dir"],
                              "warning": result["label"].get("warning", "")}, ensure_ascii=False, indent=2))
        elif args.cmd == "anchor-check":
            anchor = args.anchor or "share/review/case_sets/misattached_artifact-v1.jsonl"
            print(json.dumps(protocol_experiment.anchor_regression(ws, anchor), ensure_ascii=False, indent=2))
        elif args.cmd == "patches":
            print(json.dumps({"patches": protocol_patch.list_patches(ws)}, ensure_ascii=False, indent=2))
        elif args.cmd == "patch-approve":
            print(json.dumps(protocol_patch.approve_patch(
                ws, args.patch_id, approver="user", note=args.note), ensure_ascii=False, indent=2))
        elif args.cmd == "rubric-check":
            cases = protocol_experiment.load_cases(ws, "too_brief_reply")
            result = evaluate_cases(cases)
            print(json.dumps({"n": result["n"], "adequate": result["adequate"], "brief": result["brief"],
                              "rows": [{"case_id": r["case_id"], "rubric": r["rubric"]["label"],
                                        "sentences": r["rubric"]["sentences"], "user_label": r["user_label"]}
                                       for r in result["rows"]]}, ensure_ascii=False, indent=2))
        elif args.cmd == "board":
            from partner.web.review_api import review_board

            board = review_board(ws)
            print(json.dumps({"protocol_version": board["protocol_version"],
                              "counts": board["counts"],
                              "todo": [(i["key"], i["status"], i["title"]) for i in board["groups"]["todo"]],
                              "done": [(i["key"], i["status"], i["title"]) for i in board["groups"]["done"]],
                              "rejected": [(i["key"], i["status"], i["title"]) for i in board["groups"]["rejected"]]},
                             ensure_ascii=False, indent=2))
        elif args.cmd == "rules-reject":
            print(json.dumps(protocol_approval.reject_rules(
                ws, args.rule_ids, actor="user", reason=args.reason), ensure_ascii=False, indent=2))
        elif args.cmd == "rubric-reject":
            print(json.dumps(protocol_approval.reject_rubric(
                ws, actor="user", reason=args.reason), ensure_ascii=False, indent=2))
        elif args.cmd == "patch-reject":
            print(json.dumps(protocol_patch.reject_patch(
                ws, args.patch_id, actor="user", reason=args.reason), ensure_ascii=False, indent=2))
        elif args.cmd == "migrate-items":
            print(json.dumps(review_items.migrate_items(ws), ensure_ascii=False, indent=2))
        elif args.cmd == "checks":
            print(json.dumps({"checks": review_checks.load_checks(ws),
                              "proposals": review_checks.list_proposals(ws),
                              "health": review_checks.check_health(ws)}, ensure_ascii=False, indent=2))
        elif args.cmd == "check-approve":
            print(json.dumps(review_checks.approve_check(ws, args.target_id, approver="user", note=args.note),
                             ensure_ascii=False, indent=2))
        elif args.cmd == "check-reject":
            print(json.dumps(review_checks.reject_check(ws, args.target_id, actor="user", reason=args.reason),
                             ensure_ascii=False, indent=2))
        elif args.cmd == "check-retire":
            print(json.dumps(review_checks.retire_check(ws, args.target_id, approver="user", reason=args.reason),
                             ensure_ascii=False, indent=2))
        elif args.cmd == "items":
            rows = review_items.load_items(ws, class_id=args.check_id or None)
            if args.status:
                rows = [r for r in rows if str(r.get("status")) == args.status]
            print(json.dumps({"count": len(rows), "items": rows}, ensure_ascii=False, indent=2))
        elif args.cmd == "item-label":
            print(json.dumps(review_items.label_item_once(ws, args.item_id, args.label, source="user"),
                             ensure_ascii=False, indent=2))
        elif args.cmd == "pair":
            print(json.dumps(review_pairwise.generate_pair(ws, args.item_id, reason="user_ask"),
                             ensure_ascii=False, indent=2))
        elif args.cmd == "pair-choose":
            print(json.dumps(review_pairwise.choose_pair(ws, args.pair_id, args.choice),
                             ensure_ascii=False, indent=2))
        elif args.cmd == "discuss":
            item = review_discuss.canonical_item(args.item)
            if not args.message:
                print(json.dumps({"item": item, "messages": review_discuss.load_thread(ws, item),
                                  "pending": review_discuss.pending_reply(ws, item)},
                                 ensure_ascii=False, indent=2))
            else:
                if args.role == "agent":
                    msg = review_discuss.post_message(ws, item, args.message, kind="reply",
                                                      author="protocol-agent", role="agent")
                else:
                    msg = review_discuss.post_message(ws, item, args.message, author="user", role="user")
                out: dict = {"item": item, "message": msg}
                if (args.role == "user" and not args.no_reply) or args.reply:
                    out["assistant"] = review_discuss.generate_reply(ws, item)
                print(json.dumps(out, ensure_ascii=False, indent=2))
    except Exception as exc:  # noqa: BLE001
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
