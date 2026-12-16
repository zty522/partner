"""Review console API + page for protocol-evolve (`/review`, T4/T5/T6/T14).

Mounted in the existing partner web app (no new service/port).  Page and APIs
only expose main case sets; holdout is never loaded here.  Labels are written
exactly once by a user action; replay is deterministic per current protocol.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

try:
    from flask import current_app, jsonify, redirect, request, session
    _HAVE_FLASK = True
except Exception:  # pragma: no cover
    _HAVE_FLASK = False


def _workspace() -> Path:
    raw = (current_app.config.get("PARTNER_WORKSPACE")
           or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace")
    return Path(raw).expanduser().resolve()


def _require_session() -> None:
    if not session.get("subject"):
        raise PermissionError("not authenticated")


def _page_html() -> str:
    return (Path(__file__).with_name("review_static.html")).read_text(encoding="utf-8")


def register_review_routes(app: Any) -> None:
    if not _HAVE_FLASK:
        return

    def _legacy_review_page():  # noqa: ANN202
        response = app.response_class(_page_html(), mimetype="text/html; charset=utf-8")
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @app.get("/review")
    def review_page():  # noqa: ANN202
        # v2: /review 的可达地址是合并后的「改进」页；旧单卡评审台保留在
        # /review/legacy（以及 /review?legacy=1）供兼容与对照。
        if str(request.args.get("legacy") or "") in {"1", "true", "yes"}:
            return _legacy_review_page()
        return redirect("/improve", code=302)

    @app.get("/review/legacy")
    def review_legacy_page():  # noqa: ANN202
        return _legacy_review_page()

    @app.get("/review/<round_id>")
    def review_round_page(round_id: str = ""):  # noqa: ANN202
        return redirect("/improve", code=302)

    @app.get("/api/review/overview")
    def review_overview():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_store

        tab = str(request.args.get("tab") or "pending_label")
        class_id = str(request.args.get("class_id") or "").strip() or None
        return jsonify(review_store.overview(_workspace(), tab=tab, class_id=class_id))

    @app.post("/api/review/scan")
    def review_scan():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_store

        body = request.get_json(silent=True) or {}
        try:
            limit = int(body.get("limit_per_class") or 60)
        except (TypeError, ValueError):
            limit = 60
        result = review_store.scan_history(_workspace(), limit_per_class=max(10, min(limit, 200)))
        result["ok"] = True
        return jsonify(result)

    @app.post("/api/review/labels")
    def review_labels():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_store

        body = request.get_json(silent=True) or {}
        items = body.get("items")
        if not isinstance(items, list) or not items:
            return jsonify({"error": "items is required (one submission of case labels)"}), 400
        updated: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                errors.append({"error": "bad item"})
                continue
            try:
                row = review_store.label_case(_workspace(), str(item.get("case_id") or ""),
                                              str(item.get("label") or ""), source="user",
                                              note=str(item.get("note") or ""))
                updated.append({"case_id": row["case_id"], "label": row["user_label"],
                                "status": row["status"]})
            except PermissionError as exc:
                errors.append({"case_id": item.get("case_id"), "error": str(exc), "code": 409})
            except KeyError as exc:
                errors.append({"case_id": item.get("case_id"), "error": str(exc), "code": 404})
            except ValueError as exc:
                errors.append({"case_id": item.get("case_id"), "error": str(exc), "code": 400})
        status = 200 if updated and not errors else (409 if any(e.get("code") == 409 for e in errors) else (400 if errors else 200))
        return jsonify({"ok": not errors, "updated": updated, "errors": errors}), status

    @app.post("/api/review/replay")
    def review_replay_route():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_replay

        body = request.get_json(silent=True) or {}
        class_id = str(body.get("class_id") or "").strip() or None
        case_ids = body.get("case_ids") if isinstance(body.get("case_ids"), list) else None
        result = review_replay.replay_cases(_workspace(), class_id=class_id, case_ids=case_ids)
        result["ok"] = True
        return jsonify(result)

    @app.get("/api/review/export")
    def review_export():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_store

        class_id = str(request.args.get("class_id") or "").strip() or None
        text = review_store.export_jsonl(_workspace(), class_id=class_id)
        name = f"review-{class_id or 'all'}.jsonl"
        response = app.response_class(text, mimetype="application/x-ndjson; charset=utf-8")
        response.headers["Content-Disposition"] = f'attachment; filename="{name}"'
        return response

    @app.get("/api/review/gate")
    def review_gate():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_loop

        return jsonify(review_loop.evaluate_gate(_workspace(), user_requested=False))

    @app.post("/api/review/run")
    def review_run():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_loop

        review_loop.request_run(_workspace())
        return jsonify(review_loop.evaluate_gate(_workspace(), user_requested=True))

    @app.post("/api/review/classes/select")
    def review_select_classes():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_loop, review_store

        body = request.get_json(silent=True) or {}
        classes = body.get("classes")
        if not isinstance(classes, list):
            return jsonify({"error": "classes must be a list"}), 400
        try:
            state = review_loop.set_selected_classes(_workspace(), [str(c) for c in classes])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True, "selected_classes": state["selected_classes"],
                        "gate": review_loop.evaluate_gate(_workspace(), user_requested=False)})


    @app.get("/api/review/metrics")
    def review_metrics_route():  # noqa: ANN202
        _require_session()
        return jsonify(review_metrics(_workspace()))

    @app.get("/api/review/board")
    def review_board_route():  # noqa: ANN202
        """Unified card board for the redesigned /review page (2026-12-16)."""
        _require_session()
        return jsonify(review_board(_workspace()))

    @app.get("/api/review/discuss")
    def review_discuss_get():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_discuss

        item = str(request.args.get("item") or "")
        try:
            key = review_discuss.canonical_item(item)
            messages = review_discuss.load_thread(_workspace(), item)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"item": key, "messages": messages,
                        "pending": review_discuss.pending_reply(_workspace(), item),
                        "inflight": review_discuss.reply_inflight(_workspace(), item)})

    @app.post("/api/review/discuss")
    def review_discuss_post():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_discuss

        body = request.get_json(silent=True) or {}
        item = str(body.get("item") or "")
        try:
            message = review_discuss.post_message(_workspace(), item, str(body.get("message") or ""),
                                                  author="user", role="user")
            key = review_discuss.canonical_item(item)
            spawned = review_discuss.spawn_reply(_workspace(), item)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True, "item": key, "message": message, "reply_spawned": spawned})

    @app.post("/api/review/discuss/retry")
    def review_discuss_retry():  # noqa: ANN202
        _require_session()
        from partner.evolution import review_discuss

        body = request.get_json(silent=True) or {}
        item = str(body.get("item") or "")
        try:
            review_discuss.canonical_item(item)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not review_discuss.pending_reply(_workspace(), item):
            return jsonify({"ok": False, "error": "no pending user message"}), 409
        spawned = review_discuss.spawn_reply(_workspace(), item)
        return jsonify({"ok": True, "reply_spawned": spawned})


def register_protocol_approval_routes(app: Any) -> None:
    """User-only approval endpoints for rules/rubric (T10)."""
    if not _HAVE_FLASK:
        return

    @app.get("/api/review/rules")
    def review_rules():  # noqa: ANN202
        _require_session()
        from partner.evolution import protocol_approval

        workspace = _workspace()
        protocol_approval.ensure_rubric(workspace)
        return jsonify(_rule_drafts(workspace))

    @app.post("/api/review/rules/approve")
    def review_rules_approve():  # noqa: ANN202
        _require_session()
        from partner.evolution import protocol_approval

        body = request.get_json(silent=True) or {}
        rule_ids = body.get("rule_ids")
        if not isinstance(rule_ids, list) or not rule_ids:
            return jsonify({"error": "rule_ids is required (select the drafts you approve)"}), 400
        try:
            result = protocol_approval.approve_rules(
                _workspace(), [str(item) for item in rule_ids],
                approver="user", note=str(body.get("note") or ""))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 500
        result["rules"] = _rule_drafts(_workspace())
        return jsonify(result)

    @app.get("/api/review/patches")
    def review_patches():  # noqa: ANN202
        _require_session()
        from partner.evolution import protocol_patch

        return jsonify({"patches": protocol_patch.list_patches(_workspace())})

    @app.post("/api/review/patches/<patch_id>/approve")
    def review_patch_approve(patch_id: str):  # noqa: ANN202
        _require_session()
        from partner.evolution import protocol_patch

        body = request.get_json(silent=True) or {}
        try:
            result = protocol_patch.approve_patch(_workspace(), patch_id, approver="user",
                                                  note=str(body.get("note") or ""))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 500
        result["patches"] = protocol_patch.list_patches(_workspace())
        return jsonify(result)

    @app.post("/api/review/rubric/approve")
    def review_rubric_approve():  # noqa: ANN202
        _require_session()
        from partner.evolution import protocol_approval

        body = request.get_json(silent=True) or {}
        try:
            result = protocol_approval.approve_rubric(
                _workspace(), approver="user", note=str(body.get("note") or ""))
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 500
        result["rubric"] = protocol_approval.ensure_rubric(_workspace())
        return jsonify(result)

    @app.post("/api/review/rules/reject")
    def review_rules_reject():  # noqa: ANN202
        """User-only: reject rule drafts or revoke approved rules (never deletes text)."""
        _require_session()
        from partner.evolution import protocol_approval

        body = request.get_json(silent=True) or {}
        rule_ids = body.get("rule_ids")
        if not isinstance(rule_ids, list) or not rule_ids:
            return jsonify({"error": "rule_ids is required"}), 400
        try:
            result = protocol_approval.reject_rules(
                _workspace(), [str(item) for item in rule_ids],
                actor="user", reason=str(body.get("reason") or ""))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 500
        result["rules"] = _rule_drafts(_workspace())
        return jsonify(result)

    @app.post("/api/review/rubric/reject")
    def review_rubric_reject():  # noqa: ANN202
        _require_session()
        from partner.evolution import protocol_approval

        body = request.get_json(silent=True) or {}
        try:
            result = protocol_approval.reject_rubric(
                _workspace(), actor="user", reason=str(body.get("reason") or ""))
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 500
        result["rubric"] = protocol_approval.ensure_rubric(_workspace())
        return jsonify(result)

    @app.post("/api/review/patches/<patch_id>/reject")
    def review_patch_reject(patch_id: str):  # noqa: ANN202
        _require_session()
        from partner.evolution import protocol_patch

        body = request.get_json(silent=True) or {}
        try:
            result = protocol_patch.reject_patch(
                _workspace(), patch_id, actor="user", reason=str(body.get("reason") or ""))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 500
        result["patches"] = protocol_patch.list_patches(_workspace())
        return jsonify(result)


_CASE_STATUS_PRIORITY = {"pending_label": 0, "regressed": 1, "needs_review": 2,
                         "open": 3, "fixed": 4, "unreplayable": 5}


def _rule_drafts(workspace: str | Path) -> dict[str, Any]:
    """Rule drafts for the active workspace (temp test workspaces stay isolated)."""
    from partner.evolution import protocol_approval

    ws = Path(workspace).expanduser().resolve()
    return protocol_approval.list_rule_drafts(
        directory=protocol_approval._rules_root(ws), workspace=ws)


def review_board(workspace: str | Path) -> dict[str, Any]:
    """Unified card board for the redesigned /review page (2026-12-16).

    Every review item is one card (rule, rubric, patch or case) and cards are
    grouped only by completion state: ``todo`` (needs the user), ``done`` (user
    confirmed / approved) and ``rejected`` (user declined).  There are no
    separate rule/rubric/case sections; each card carries its own actions.
    """
    from partner.evolution import protocol_approval, protocol_patch, review_discuss, review_store
    from partner.protocol.rules import protocol_state

    ws = Path(workspace).expanduser().resolve()
    rules_root = protocol_approval._rules_root(ws)
    state = protocol_state(rules_root)
    rules_data = protocol_approval.list_rule_drafts(directory=rules_root, workspace=ws)
    patches = protocol_patch.list_patches(ws)
    rubric = protocol_approval.ensure_rubric(ws)
    md, _approval = protocol_approval._rubric_paths(ws)
    rubric_body = md.read_text(encoding="utf-8") if md.is_file() else ""
    ov = review_store.overview(ws, tab="all")
    metrics = review_metrics(ws)
    threads = review_discuss.all_threads(ws)
    class_by_id = {str(c.get("class_id")): c for c in (ov.get("classes") or [])}
    items: list[dict[str, Any]] = []

    def _thread(key: str) -> dict[str, Any]:
        row = threads.get(key) or {}
        return {"thread": int(row.get("count") or 0), "pending": bool(row.get("pending")),
                "last_role": str(row.get("last_role") or ""),
                "last_ts": str(row.get("last_ts") or "")}

    def _add(*, key: str, kind: str, ident: str, title: str, status: str, group: str,
             badge: str, body: str = "", effect: str = "", meta: dict[str, Any] | None = None,
             actions: dict[str, Any] | None = None) -> None:
        items.append({"key": key, "kind": kind, "ident": ident, "badge": badge,
                      "title": title, "status": status, "group": group, "body": body,
                      "effect": effect, "meta": meta or {}, "actions": actions or {},
                      "discussion": _thread(key)})

    # 1) protocol rules
    for rule in rules_data.get("rules") or []:
        rid = str(rule.get("id") or "")
        status = str(rule.get("status") or "proposed")
        group = "done" if status == "approved" else ("rejected" if status == "rejected" else "todo")
        _add(key=f"rule:{rid}", kind="rule", ident=rid,
             title=str(rule.get("title") or rid), status=status, group=group, badge="规则",
             body=str(rule.get("body") or "").strip(),
             effect=review_discuss.EFFECT_HINTS.get(rid, ""),
             meta={"rule_id": rid, "version": rule.get("version"), "scope": rule.get("scope", ""),
                   "approved_by": rule.get("approved_by", ""), "approved_at": rule.get("approved_at", ""),
                   "rejected_by": rule.get("rejected_by", ""), "rejected_at": rule.get("rejected_at", ""),
                   "reject_reason": rule.get("reject_reason", ""),
                   "in_protocol": rid in (rules_data.get("approved_rules") or [])},
             actions={"approve": status != "approved", "reject": status != "rejected",
                      "revoke": status == "approved"})

    # 2) too-brief rubric
    rstatus = str(rubric.get("status") or "proposed")
    rgroup = "done" if rstatus == "approved" else ("rejected" if rstatus == "rejected" else "todo")
    _add(key="rubric", kind="rubric", ident="", title="太简略回复 rubric",
         status=rstatus, group=rgroup, badge="rubric",
         body=rubric_body.strip(),
         effect=("生效后：重评与 rubric-check 用这份 rubric 判断一条直接回答是否「太简略」；"
                 "没有它，rubric-check 不会给出太简略判定（T9 只做确定性检查）。"),
         meta={"approved_by": rubric.get("approved_by", ""), "approved_at": rubric.get("approved_at", ""),
               "rejected_by": rubric.get("rejected_by", ""), "rejected_at": rubric.get("rejected_at", ""),
               "reason": rubric.get("reason", "")},
         actions={"approve": rstatus != "approved", "reject": rstatus != "rejected",
                  "revoke": rstatus == "approved"})

    # 3) rule patches
    for patch in patches:
        pid = str(patch.get("patch_id") or "")
        pstatus = str(patch.get("status") or "proposed")
        pgroup = "done" if pstatus == "approved" else ("rejected" if pstatus == "rejected" else "todo")
        _add(key=f"patch:{pid}", kind="patch", ident=pid,
             title=f"规则补丁 · {patch.get('claim_id') or pid}",
             status=pstatus, group=pgroup, badge="补丁",
             body=str(patch.get("diff") or "").strip(),
             effect=(f"生效后：把补丁应用到 rules/{patch.get('target')}，协议版本 +1；"
                     f"来源：T8 三臂实验 {patch.get('claim_id')} verdict={patch.get('verdict')}。"),
             meta={k: patch.get(k) for k in ("patch_id", "claim_id", "target", "verdict", "effect",
                                             "label", "approved_by", "approved_at",
                                             "rejected_by", "rejected_at", "reject_reason")},
             actions={"approve": pstatus != "approved",
                      "reject": pstatus == "proposed", "revoke": False})

    # 4) cases: one card per case, grouped by whether the user confirmed it
    for case in sorted(ov.get("cases") or [],
                       key=lambda c: (_CASE_STATUS_PRIORITY.get(str(c.get("status")), 9),
                                      str(c.get("case_id")))):
        cid = str(case.get("case_id") or "")
        cstatus = str(case.get("status") or "pending_label")
        class_id = str(case.get("class_id") or "")
        cls = class_by_id.get(class_id) or {}
        confirmed = case.get("user_label") not in (None, "")
        prelabel = case.get("agent_prelabel") or {}
        _add(key=f"case:{cid}", kind="case", ident=cid,
             title=str(cls.get("name") or class_id), status=cstatus,
             group="done" if confirmed else "todo", badge="案例",
             effect=("确认标签后该案例进入基线（只计入用户确认的标签）；同一案例的 user_label "
                     "只能确认一次，确认后不可更改。"),
             meta={"case_id": cid, "class_id": class_id,
                   "class_name": str(cls.get("name") or class_id),
                   "class_desc": str(cls.get("description") or ""),
                   "user_msg": str(case.get("user_msg") or ""),
                   "reply": str(case.get("reply") or ""),
                   "artifacts": case.get("artifacts") or [],
                   "context_ref": case.get("context_ref") or {},
                   "agent_prelabel": prelabel,
                   "user_label": case.get("user_label") or "",
                   "user_label_at": case.get("user_label_at", ""),
                   "observed": case.get("observed") or [],
                   "ever_fixed": bool(case.get("ever_fixed")),
                   "options": list(cls.get("labels") or []),
                   "conversation_id": case.get("conversation_id", ""),
                   "message_id": case.get("message_id", ""),
                   "turn_id": case.get("turn_id", "")},
             actions={"confirm_label": not confirmed, "discuss": True})

    groups = {"todo": [i for i in items if i["group"] == "todo"],
              "done": [i for i in items if i["group"] == "done"],
              "rejected": [i for i in items if i["group"] == "rejected"]}
    return {
        "protocol_version": state["protocol_version"],
        "approved_rules": list(state["approved_rules"]),
        "groups": groups,
        "counts": {name: len(rows) for name, rows in groups.items()},
        "classes": ov.get("classes") or [],
        "metrics": metrics,
        "discussions": threads,
        "last_reviewed_at": ov.get("last_reviewed_at", ""),
        "prelabel_disclaimer": ov.get("prelabel_disclaimer", ""),
        "status_machine": ov.get("status_machine", []),
        "config": ov.get("config") or {},
    }


def review_metrics(workspace: str | Path) -> dict[str, Any]:
    """T13 metrics: only user-confirmed labels enter the baseline; smoke is separate.

    Thin wrapper over :func:`partner.evolution.review_metrics.review_metrics`
    (single source shared with the discussion assistant; keeps ``evolution``
    free of ``evolution -> web`` imports).
    """
    from partner.evolution.review_metrics import review_metrics as _metrics

    return _metrics(workspace)


__all__ = ["register_review_routes", "register_protocol_approval_routes", "review_board",
           "review_metrics"]
