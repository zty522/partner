"""v2 「改进」页 / 系统页后端：待办队列 + 检查项/改进项/实验/历史 API。

用户是唯一能批准/拒绝/撤销检查项、确认标签、批准规则/补丁的人；本模块只
提供 read 投影与 user-session+CSRF 的命令入口。所有状态写入仍走
review_checks / review_items / protocol_* 模块（事件 handler 复用同一命令）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flask import jsonify, request

from partner.evolution import review_checks, review_items, review_store
from partner.evolution.review_metrics import review_metrics as _compute_metrics
from partner.evolution import protocol_approval, protocol_patch, review_discuss, review_pairwise
from partner.protocol.rules import protocol_state


def _workspace() -> Path:
    from partner.web.review_api import _workspace as _ws

    return _ws()


def _require_session() -> None:
    from partner.web.review_api import _require_session as _req

    _req()


def _page(name: str) -> str:
    path = Path(__file__).resolve().parent / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return "<!doctype html><meta charset='utf-8'><title>Partner</title><body>页面资源缺失</body>"


def _audit(ws: Path, event: str, payload: dict[str, Any]) -> None:
    try:
        review_store.append_audit(ws, event, payload)
    except Exception:  # noqa: BLE001 - audit must not break a read/command
        pass


def _emit(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Best-effort event dispatch through P2 review handlers (no new process)."""
    try:
        from partner.events import review as review_events  # type: ignore

        dispatch = getattr(review_events, "dispatch", None)
        if callable(dispatch):
            return {"dispatched": True, "result": dispatch(event_type, payload)}
    except Exception as exc:  # noqa: BLE001
        return {"dispatched": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"dispatched": False, "note": "review event module not available"}


def _discuss_last_error(ws: Path, item: str) -> str:
    """Best-effort last failure message for an item's thread (honest retry UI)."""
    try:
        import json as _json

        audit = ws / "share/review/audit.jsonl"
        if not audit.is_file():
            return ""
        key = review_discuss.canonical_item(item)
        for line in reversed(audit.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]):
            try:
                row = _json.loads(line)
            except ValueError:
                continue
            payload = row.get("payload") or {}
            if row.get("event") == "review.discussion_reply_failed" and str(payload.get("item")) == key:
                return str(payload.get("error") or "reply failed")
    except Exception:  # noqa: BLE001
        pass
    return ""


def _threads(ws: Path) -> dict[str, Any]:
    try:
        return review_discuss.all_threads(ws)
    except Exception:  # noqa: BLE001
        return {}


def _safe_evidence(entries: Any) -> list[str]:
    """Never project holdout paths to the page, even if a check definition lists them."""
    out: list[str] = []
    for e in entries or []:
        text = str(e)
        if "holdout" in text.lower():
            continue
        out.append(text)
    return out



def _dispatch_proposal_event(ws: Path, mode: str, reason: str, body: dict[str, Any]) -> dict[str, Any] | None:
    """Trigger the P2 review.curiosity/external.requested handler (event consumer).

    The page calls this command API; the handler is the single event consumer
    that runs the proposal source and writes audit/receipts.  Returns None when
    the event module/handler is unavailable so the caller can fall back to the
    direct P4 source (tests/temporary deployments).
    """
    try:
        import uuid
        from types import SimpleNamespace

        from partner.events import review as review_events

        ctx = SimpleNamespace(workspace=str(ws), job_id="improve_api",
                              correlation_id=f"improve:{uuid.uuid4().hex[:10]}")
        event_id = f"evt_improve_{uuid.uuid4().hex[:16]}"
        params: dict[str, Any] = {
            "workspace": str(ws), "event_id": event_id, "correlation_id": ctx.correlation_id,
            "actor": "user", "version": review_events.EVENT_VERSION,
            "reason": reason, "source": mode,
        }
        if mode == "external":
            sources = body.get("sources") if isinstance(body.get("sources"), list) else None
            if sources:
                params["sources"] = sources
            else:
                from partner.evolution.review_external_fetch import fetch_text

                params["fetcher"] = lambda u: fetch_text(u, workspace=str(ws))  # noqa: E731
            result = review_events.external_requested(ctx, params)
        else:
            result = review_events.curiosity_requested(ctx, params)
        if not isinstance(result, dict):
            return None
        sem = result.get("semantic_output") if isinstance(result.get("semantic_output"), dict) else {}
        merged = {**result, **sem}
        merged.setdefault("mode", mode)
        return merged
    except Exception:  # noqa: BLE001 - fall back to direct source; never crash the API
        return None


def build_board(workspace: str | Path) -> dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    review_checks.refresh_lifecycle(ws)
    items = review_items.load_items(ws) if review_items.items_exist(ws) else review_store.load_cases(ws)
    for item in items:
        review_items.annotate_status(item, ws)
    checks = review_checks.load_checks(ws)
    proposals = review_checks.list_proposals(ws)
    rules_root = protocol_approval._rules_root(ws)
    rules_data = protocol_approval.list_rule_drafts(directory=rules_root, workspace=ws)
    patches = protocol_patch.list_patches(ws)
    rubric = protocol_approval.ensure_rubric(ws)
    threads = _threads(ws)
    try:
        health = review_checks.check_health(ws)
    except Exception:  # noqa: BLE001
        health = {}
    props_todo = [p for p in proposals if p.get("status") == "proposed"]
    checks_view: list[dict[str, Any]] = []
    for c in checks:
        cid = str(c.get("check_id"))
        checks_view.append({**c, "kind": "check", "card_id": f"check:{cid}",
                            "evidence": _safe_evidence(c.get("evidence")),
                            "thread": threads.get(f"check:{cid}"),
                            "actions": {"approve": c.get("status") == "proposed",
                                        "reject": c.get("status") == "proposed",
                                        "retire": c.get("status") == "active",
                                        "discuss": True}})
    for p in proposals:
        pid = str(p.get("proposal_id"))
        checks_view.append({**p, "kind": "proposal", "card_id": f"proposal:{pid}",
                            "check_id": p.get("check_id"),
                            "evidence": _safe_evidence(p.get("evidence")),
                            "thread": threads.get(f"proposal:{pid}"),
                            "actions": {"approve": p.get("status") in {"proposed", "rejected"},
                                        "reject": p.get("status") == "proposed",
                                        "retire": False, "discuss": True}})
    pairs = review_pairwise.load_pairs(ws)
    pair_by_item = {str(p.get("item_id")): p for p in pairs}
    items_view: list[dict[str, Any]] = []
    check_map = {str(c.get("check_id")): c for c in checks}
    for item in sorted(items, key=lambda r: (0 if r.get("status") == "regressed" else 1,
                                             0 if r.get("status") == "pending_label" else 1,
                                             str(r.get("item_id")))):
        cid = str(item.get("check_id") or item.get("class_id") or "")
        chk = check_map.get(cid) or {}
        iid = str(item.get("item_id") or item.get("case_id"))
        confirmed = item.get("user_label") not in (None, "")
        items_view.append({
            "kind": "item", "card_id": f"item:{iid}", "item_id": iid, "case_id": item.get("case_id"),
            "check_id": cid, "check_name": chk.get("name") or cid,
            "check_status": chk.get("status") or "", "label_kind": item.get("label_kind") or "decision",
            "status": item.get("status"), "user_msg": item.get("user_msg", ""),
            "reply": item.get("reply", ""), "artifacts": item.get("artifacts") or [],
            "context_ref": item.get("context_ref", ""), "agent_prelabel": item.get("agent_prelabel") or {},
            "prelabel_disclaimer": "预判只用于排序/冒烟，不是用户标签",
            "user_label": item.get("user_label") or "", "user_label_at": item.get("user_label_at", ""),
            "observed": item.get("observed") or [], "ever_fixed": bool(item.get("ever_fixed")),
            "unreplayable": bool(item.get("unreplayable")),
            "options": list(chk.get("labels") or []), "thread": threads.get(f"item:{iid}"),
            "conversation_id": item.get("conversation_id", ""), "message_id": item.get("message_id", ""),
            "pair": pair_by_item.get(iid),
            "actions": {"confirm_label": not confirmed, "discuss": True,
                        "pairwise": (item.get("label_kind") == "preference") and not confirmed},
        })
    rules_view = [{"kind": "rule", "card_id": f"rule:{r.get('id')}", "rule_id": r.get("id"),
                   "title": r.get("title"), "status": r.get("status"), "version": r.get("version"),
                   "body": str(r.get("body") or "").strip(),
                   "rejected_by": r.get("rejected_by", ""), "rejected_at": r.get("rejected_at", ""),
                   "reject_reason": r.get("reject_reason", ""),
                   "thread": threads.get(f"rule:{r.get('id')}"),
                   "actions": {"approve": r.get("status") != "approved",
                               "reject": r.get("status") != "rejected",
                               "revoke": r.get("status") == "approved", "discuss": True}}
                  for r in (rules_data.get("rules") or [])]
    patches_view = [{"kind": "patch", "card_id": f"patch:{p.get('patch_id')}", "patch_id": p.get("patch_id"),
                     "claim_id": p.get("claim_id"), "target": p.get("target"), "status": p.get("status"),
                     "diff": p.get("diff", ""), "verdict": p.get("verdict"), "thread": threads.get(f"patch:{p.get('patch_id')}"),
                     "actions": {"approve": p.get("status") == "proposed", "reject": p.get("status") == "proposed",
                                 "discuss": True}}
                    for p in patches]
    _rubric_md, _ = protocol_approval._rubric_paths(ws)
    try:
        _rubric_body = _rubric_md.read_text(encoding="utf-8").strip() if _rubric_md.is_file() else ""
    except OSError:
        _rubric_body = ""
    rubric_view = {"kind": "rubric", "card_id": "rubric", "status": rubric.get("status"),
                   "title": "回复太简略 · 判定标准", "body": _rubric_body,
                   "effect": ("生效后：重评与「太简略」判定使用这份判定标准；"
                              "没有它，不会给出太简略判定。"),
                   "meta": {k: rubric.get(k) for k in ("approved_by", "approved_at", "rejected_by",
                                                       "rejected_at", "reason", "note")},
                   "thread": threads.get("rubric"),
                   "actions": {"approve": rubric.get("status") != "approved",
                               "reject": rubric.get("status") != "rejected",
                               "revoke": rubric.get("status") == "approved", "discuss": True}}
    todo_cards: list[dict[str, Any]] = []
    done_cards: list[dict[str, Any]] = []
    rejected_cards: list[dict[str, Any]] = []
    if rubric_view["status"] not in {"approved", "rejected"}:
        todo_cards.append({"kind": "rubric", "card_id": "rubric", "title": "回复太简略 · 判定标准",
                           "status": rubric_view["status"], "group": "todo"})
    for c in checks_view:
        kind = c["kind"]
        if c.get("status") == "proposed":
            todo_cards.append({"kind": kind, "card_id": c["card_id"], "title": c.get("name"),
                               "status": c.get("status"), "source": c.get("source"),
                               "evidence": c.get("evidence") or [], "detect": c.get("detect"),
                               "group": "todo"})
        elif c.get("status") == "active":
            done_cards.append({"kind": kind, "card_id": c["card_id"], "title": c.get("name"),
                               "status": c.get("status"), "group": "done"})
        elif c.get("status") in {"rejected", "retired"}:
            rejected_cards.append({"kind": kind, "card_id": c["card_id"], "title": c.get("name"),
                                   "status": c.get("status"), "group": "rejected"})
    for r in rules_view:
        target = done_cards if r["status"] == "approved" else (rejected_cards if r["status"] == "rejected" else todo_cards)
        target.append({"kind": "rule", "card_id": r["card_id"], "title": r.get("title"),
                       "status": r["status"], "group": target is todo_cards and "todo" or (target is done_cards and "done" or "rejected")})
    for p in patches_view:
        target = done_cards if p["status"] == "approved" else (rejected_cards if p["status"] == "rejected" else todo_cards)
        target.append({"kind": "patch", "card_id": p["card_id"], "title": f"规则补丁 · {p.get('claim_id')}",
                       "status": p["status"], "group": "done" if target is done_cards else ("rejected" if target is rejected_cards else "todo")})
    for it in items_view:
        if it["status"] == "pending_label":
            todo_cards.append({"kind": "item", "card_id": it["card_id"], "title": f"{it['check_name']} · {it['item_id']}",
                               "status": it["status"], "check_id": it["check_id"], "group": "todo"})
        elif it["status"] == "needs_review":
            todo_cards.append({"kind": "item", "card_id": it["card_id"], "title": f"需重评 · {it['item_id']}",
                               "status": it["status"], "check_id": it["check_id"], "group": "todo"})
        elif it["status"] in {"open", "regressed"}:
            todo_cards.append({"kind": "item", "card_id": it["card_id"], "title": f"待修复 · {it['item_id']}",
                               "status": it["status"], "check_id": it["check_id"], "group": "todo"})
        else:
            done_cards.append({"kind": "item", "card_id": it["card_id"], "title": f"{it['check_name']} · {it['item_id']}",
                               "status": it["status"], "check_id": it["check_id"], "group": "done"})
    # experiments/history views
    rounds: list[dict[str, Any]] = []
    rounds_dir = ws / "share/review/rounds"
    if rounds_dir.is_dir():
        for run in sorted(rounds_dir.iterdir(), reverse=True)[:30]:
            verdict_path = run / "verdict.json"
            if verdict_path.is_file():
                try:
                    verdict = json.loads(verdict_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    verdict = {}
                rounds.append({"run": run.name, "verdict": verdict.get("verdict"),
                               "reason": verdict.get("reason"), "effect": verdict.get("effect")})
    history: list[dict[str, Any]] = []
    audit_path = ws / "share/review/audit.jsonl"
    if audit_path.is_file():
        for line in audit_path.read_text(encoding="utf-8").splitlines()[-80:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            history.append({"at": row.get("at"), "event": row.get("event"), "payload": row.get("payload") or {}})
    history.reverse()
    metrics = _compute_metrics(ws)
    return {
        "schema_version": 2,
        "protocol_version": int(protocol_state(rules_root).get("protocol_version") or 0),
        "approved_rules": list(protocol_state(rules_root).get("approved_rules") or []),
        "counts": {
            "todo": len(todo_cards), "done": len(done_cards), "rejected": len(rejected_cards),
            "checks_active": sum(1 for c in checks if c.get("status") == "active"),
            "checks_proposed": sum(1 for c in checks if c.get("status") == "proposed") + len(props_todo),
            "items_pending": sum(1 for i in items_view if i["status"] == "pending_label"),
            "items_total": len(items_view),
            "rules_approved": sum(1 for r in rules_view if r["status"] == "approved"),
            "rubric": rubric.get("status"),
            "patches_pending": sum(1 for p in patches_view if p["status"] == "proposed"),
        },
        "todo": todo_cards, "done": done_cards, "rejected": rejected_cards,
        "views": {"items": items_view, "checks": checks_view, "rules": rules_view,
                  "patches": patches_view, "rubric": rubric_view,
                  "experiments": rounds, "history": history,
                  "pairs": pairs, "preference": review_pairwise.preference_summary(ws)},
        "checks_health": health, "metrics": metrics,
        "discussions": threads, "github": {},
        "config": {"trial_required": review_checks.TRIAL_REQUIRED,
                   "max_checks": review_checks.MAX_CHECKS,
                   "max_proposals_per_round": review_checks.MAX_PROPOSALS_PER_ROUND},
        "status_machine": ["pending_label", "open", "fixed", "regressed", "needs_review", "unreplayable"],
        "prelabel_disclaimer": "agent_prelabel 只用于排序/冒烟，不是用户标签；user_label 只能由用户确认一次。",
        "holdout_exposed": False,
    }


def system_summary(workspace: str | Path) -> dict[str, Any]:
    ws = Path(workspace).expanduser().resolve()
    rules_root = protocol_approval._rules_root(ws)
    state = protocol_state(rules_root)
    jobs_dir = ws / "state/application/jobs"
    recent: list[dict[str, Any]] = []
    if jobs_dir.is_dir():
        files = sorted(jobs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:10]
        for path in files:
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            recent.append({"job_id": row.get("job_id") or path.stem, "status": row.get("status"),
                           "flow": (row.get("intent_contract") or {}).get("entry_flow"),
                           "updated_at": row.get("updated_at") or row.get("created_at")})
    try:
        from partner.evolution import review_checks

        health = review_checks.check_health(ws)
    except Exception:  # noqa: BLE001
        health = {}
    return {"protocol_version": state.get("protocol_version"), "approved_rules": state.get("approved_rules"),
            "recent_jobs": recent, "checks": health,
            "review": {"items": len(review_items.load_items(ws)) if review_items.items_exist(ws) else 0,
                       "audit_events": review_store.verify_audit_chain(ws).get("events", 0),
                       "audit_ok": review_store.verify_audit_chain(ws).get("ok", False)},
            "services": {"web": "running (this process)", "executor": "separate process (see partner_status)"},
            "health": {"ok": True}}


def _shell_response(app: Any):  # noqa: ANN202
    """One SPA shell for /, /improve*, /system; direct refresh restores the view."""
    resp = app.send_static_file("index.html")
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


def register_improve_routes(app: Any) -> None:
    # 2026-12-16 unified shell: /improve* and /system serve the same React SPA
    # shell as /; the old static pages are embed-only resources.
    @app.get("/improve")
    @app.get("/improve/<path:sub>")
    def improve_page(sub: str = ""):  # noqa: ANN202
        return _shell_response(app)

    @app.get("/todo")
    def todo_page():  # noqa: ANN202
        return _shell_response(app)

    @app.get("/system")
    def system_page():  # noqa: ANN202
        return _shell_response(app)

    @app.get("/agents")
    def agents_page():  # noqa: ANN202
        return _shell_response(app)

    @app.get("/bases")
    def bases_page():  # noqa: ANN202
        return _shell_response(app)

    @app.get("/embed/improve")
    def improve_embed():  # noqa: ANN202
        resp = app.response_class(_page("improve_static.html"), mimetype="text/html; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp

    @app.get("/embed/system")
    def system_embed():  # noqa: ANN202
        resp = app.response_class(_page("system_static.html"), mimetype="text/html; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp

    @app.get("/api/improve/board")
    def improve_board():  # noqa: ANN202
        _require_session()
        return jsonify(build_board(_workspace()))

    @app.get("/api/improve/system")
    def improve_system():  # noqa: ANN202
        _require_session()
        return jsonify(system_summary(_workspace()))

    @app.get("/api/improve/evolution/runs")
    def improve_evolution_runs():  # noqa: ANN202
        _require_session()
        from partner.evolution.console import evolution_runs
        from partner.evolution.run_steps import normalize_limit

        limit = normalize_limit(request.args.get("limit"))
        return jsonify(evolution_runs(_workspace(), limit=limit))

    @app.post("/api/improve/checks/propose")
    def improve_checks_propose():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        mode = str(body.get("mode") or "curiosity")
        reason = str(body.get("reason") or ("user_ask" if mode == "external" else "user_ask"))
        result: dict[str, Any] = {"mode": mode, "proposals": []}
        try:
            from partner.evolution import review_curiosity

            ws = _workspace()
            dispatched = _dispatch_proposal_event(ws, mode, reason, body)
            if dispatched is not None:
                result = dispatched
            elif mode == "external":
                sources = body.get("sources") if isinstance(body.get("sources"), list) else None
                has_inline = bool(sources) and all(isinstance(s, dict) and s.get("text") for s in sources)
                fetcher = None
                if not has_inline:
                    from partner.evolution.review_external_fetch import fetch_text

                    fetcher = lambda u: fetch_text(u, workspace=str(ws))  # noqa: E731 - bounded whitelist fetch
                result = review_curiosity.propose_from_external(ws, reason=reason, sources=sources, fetcher=fetcher)
            else:
                result = review_curiosity.propose_from_curiosity(ws, reason=reason)
        except Exception as exc:  # noqa: BLE001
            result = {"mode": mode, "ok": False, "error": f"{type(exc).__name__}: {exc}",
                      "note": "提案源不可用；未改变任何检查项"}
        result = dict(result or {})
        result.setdefault("mode", mode)
        _audit(_workspace(), "review.proposal_requested", {"mode": mode, "reason": reason,
                                                          "actor": "user", "ok": bool(result.get("ok", True))})
        return jsonify({**result, "board": build_board(_workspace())})

    @app.post("/api/improve/checks/<target_id>/approve")
    def improve_check_approve(target_id: str):  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        try:
            result = review_checks.approve_check(_workspace(), target_id, approver="user",
                                                 note=str(body.get("note") or ""))
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        _emit("review.check.approved", {"check_id": target_id, "actor": "user"})
        return jsonify({**result, "board": build_board(_workspace())})

    @app.post("/api/improve/checks/<target_id>/reject")
    def improve_check_reject(target_id: str):  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        try:
            result = review_checks.reject_check(_workspace(), target_id, actor="user",
                                                reason=str(body.get("reason") or ""))
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        return jsonify({**result, "board": build_board(_workspace())})

    @app.post("/api/improve/checks/<target_id>/retire")
    def improve_check_retire(target_id: str):  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        try:
            result = review_checks.retire_check(_workspace(), target_id, approver="user",
                                                reason=str(body.get("reason") or ""))
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        return jsonify({**result, "board": build_board(_workspace())})

    @app.post("/api/improve/items/<item_id>/reval")
    def improve_item_reval(item_id: str):  # noqa: ANN202
        _require_session()
        try:
            result = review_checks.replay_item(_workspace(), item_id)
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        return jsonify({**result, "board": build_board(_workspace())})

    @app.post("/api/improve/reval")
    def improve_reval():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        check_ids = body.get("check_ids") or ([body.get("check_id")] if body.get("check_id") else None)
        result = review_checks.revalidate_items(_workspace(), check_ids=check_ids,
                                                include_unlabeled=bool(body.get("include_unlabeled")))
        return jsonify({**result, "board": build_board(_workspace())})

    @app.post("/api/improve/items/<item_id>/pair")
    def improve_item_pair(item_id: str):  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        try:
            result = review_pairwise.generate_pair(_workspace(), item_id, reason=str(body.get("reason") or "user_ask"))
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({**result, "board": build_board(_workspace())})

    @app.post("/api/improve/pairs/<pair_id>/choose")
    def improve_pair_choose(pair_id: str):  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        try:
            result = review_pairwise.choose_pair(_workspace(), pair_id, str(body.get("choice") or ""),
                                                 note=str(body.get("note") or ""))
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        except PermissionError as exc:
            return jsonify({"error": str(exc)}), 409
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({**result, "board": build_board(_workspace())})

    @app.post("/api/improve/items/<item_id>/label")
    def improve_item_label(item_id: str):  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        label = str(body.get("label") or "").strip()
        if not label:
            return jsonify({"error": "label is required"}), 400
        try:
            row = review_items.label_item_once(_workspace(), item_id, label, source="user",
                                               note=str(body.get("note") or ""))
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        except PermissionError as exc:
            return jsonify({"error": str(exc)}), 409
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        try:
            review_store.write_labels_manifest(_workspace())
            review_checks.refresh_lifecycle(_workspace())
        except Exception:  # noqa: BLE001
            pass
        _emit("review.item.labeled", {"item_id": item_id, "label": label, "actor": "user"})
        return jsonify({"ok": True, "item": row, "board": build_board(_workspace())})

    @app.get("/api/improve/discuss")
    def improve_discuss_get():  # noqa: ANN202
        _require_session()
        item = str(request.args.get("item") or "")
        if not item:
            return jsonify({"error": "item is required"}), 400
        try:
            ctx = review_discuss.item_context(_workspace(), item)
            thread = review_discuss.load_thread(_workspace(), item)
            return jsonify({"item": review_discuss.canonical_item(item), "context": ctx,
                            "thread": thread, "pending": review_discuss.pending_reply(_workspace(), item),
                            "inflight": review_discuss.reply_inflight(_workspace(), item),
                            "last_error": _discuss_last_error(_workspace(), item)})
        except (KeyError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 404

    @app.post("/api/improve/discuss")
    def improve_discuss_post():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        item = str(body.get("item") or "")
        text = str(body.get("text") or "")
        try:
            review_discuss.post_message(_workspace(), item, text, kind="message", author="user", role="user")
            review_discuss.spawn_reply(_workspace(), item)
        except (KeyError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True, "item": review_discuss.canonical_item(item),
                        "thread": review_discuss.load_thread(_workspace(), item)})

    @app.post("/api/improve/discuss/retry")
    def improve_discuss_retry():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        item = str(body.get("item") or "")
        try:
            review_discuss.spawn_reply(_workspace(), item)
        except (KeyError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True})

    @app.get("/api/improve/check-examples")
    def improve_check_examples():  # noqa: ANN202
        """Real check-card examples (`?refresh=1` rebuilds; `?check_id=` filters)."""
        _require_session()
        from partner.evolution import check_examples

        refresh = str(request.args.get("refresh") or "").strip().lower() in {"1", "true", "yes"}
        check_id = str(request.args.get("check_id") or "").strip() or None
        try:
            payload = check_examples.generate(_workspace(), refresh=refresh)
        except Exception as exc:  # noqa: BLE001 - JSON error, never a 500 HTML page
            return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500
        return jsonify(check_examples.filter_payload(payload, check_id))


__all__ = ["register_improve_routes", "build_board", "system_summary"]
