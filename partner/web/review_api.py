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
    from flask import current_app, jsonify, request, session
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

    @app.get("/review")
    @app.get("/review/<round_id>")
    def review_page(round_id: str = ""):  # noqa: ANN202
        response = app.response_class(_page_html(), mimetype="text/html; charset=utf-8")
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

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
        return jsonify(protocol_approval.list_rule_drafts())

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
        result["rules"] = protocol_approval.list_rule_drafts()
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


def review_metrics(workspace: str | Path) -> dict[str, Any]:
    """T13 metrics: only user-confirmed labels enter the baseline; smoke is separate."""
    from partner.evolution import protocol_approval, review_loop, review_store
    from partner.protocol.rules import protocol_state

    ws = Path(workspace).expanduser().resolve()
    state = protocol_state()
    classes: list[dict[str, Any]] = []
    for cls in ("misattached_artifact", "too_brief_reply"):
        path = ws / "share/review/case_sets" / f"{cls}-v1.jsonl"
        rows: list[dict[str, Any]] = []
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
        confirmed = [r for r in rows if r.get("user_label") in {"attach", "no_attach", "brief", "adequate"}]
        if cls == "misattached_artifact":
            bad = sum(1 for r in confirmed
                      if r.get("user_label") == "no_attach"
                      and ((r.get("observed") or [{}])[-1].get("value") == "attach"))
            baseline = {"metric": "misattach_rate", "numerator": bad,
                        "denominator": len(confirmed),
                        "value": round(bad / len(confirmed), 4) if confirmed else None}
        else:
            bad = sum(1 for r in confirmed
                      if r.get("user_label") == "brief"
                      and ((r.get("observed") or [{}])[-1].get("value") == "brief"))
            baseline = {"metric": "brief_rate", "numerator": bad,
                        "denominator": len(confirmed),
                        "value": round(bad / len(confirmed), 4) if confirmed else None}
        classes.append({"class_id": cls, "candidates": len(rows),
                        "confirmed": len(confirmed), "baseline": baseline})
    rounds: list[dict[str, Any]] = []
    rounds_dir = ws / "share/review/rounds"
    if rounds_dir.is_dir():
        for run in sorted(rounds_dir.iterdir(), reverse=True)[:20]:
            vp = run / "verdict.json"
            if vp.is_file():
                try:
                    verdict = json.loads(vp.read_text(encoding="utf-8"))
                    rounds.append({"run": run.name, "verdict": verdict.get("verdict"),
                                   "reason": verdict.get("reason")})
                except (OSError, ValueError):
                    continue
    gate = review_loop.evaluate_gate(ws, user_requested=False)
    rubric = protocol_approval._rubric_state(ws)
    return {
        "protocol_version": state["protocol_version"],
        "approved_rules": state["approved_rules"],
        "rules": [r.as_dict() for r in __import__("partner.protocol.rules", fromlist=["load_rules"]).load_rules()],
        "rubric": {"status": rubric.get("status"), "approved_by": rubric.get("approved_by")},
        "classes": classes, "rounds": rounds,
        "trigger": gate.get("trigger"), "stop": gate.get("stop"),
        "costs": {"default_daily_rounds": 6, "daily_minutes": 60, "daily_model_calls": 300},
        "labels_export": "/api/review/export",
        "smoke_note": "only user_label confirmed cases enter baseline; agent_prelabel is never counted",
    }


__all__ = ["register_review_routes", "register_protocol_approval_routes", "review_metrics"]
