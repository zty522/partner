"""Evolution console API (`/api/evolution*`) — G15.

Read snapshot/timeline + explicit local actions (pause/resume/run_now/instruct/
approve).  Browser session + CSRF protect actions; the projection is shared with
the web panel and any future desktop shell.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

try:
    from flask import jsonify, request, session
    _HAVE_FLASK = True
except Exception:  # pragma: no cover
    _HAVE_FLASK = False


def _workspace() -> Path:
    from flask import current_app

    raw = (current_app.config.get("PARTNER_WORKSPACE")
           or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace")
    return Path(raw).expanduser().resolve()


def _require_session() -> None:
    if not session.get("subject"):
        raise PermissionError("not authenticated")


def register_evolution_routes(app: Any) -> None:
    if not _HAVE_FLASK:
        return

    @app.errorhandler(PermissionError)
    def _unauth(exc: PermissionError):  # noqa: ANN202
        return jsonify({"error": str(exc)}), 401

    @app.get("/api/evolution")
    def evolution_snapshot_route():  # noqa: ANN202
        _require_session()
        from partner.evolution.console import evolution_snapshot

        limit = int(request.args.get("event_limit") or 50)
        return jsonify(evolution_snapshot(_workspace(), event_limit=max(1, min(limit, 200))))

    @app.get("/api/evolution/events")
    def evolution_events_route():  # noqa: ANN202
        _require_session()
        from partner.evolution.console import timeline

        try:
            since = int(request.args.get("since_seq") or 0)
            limit = int(request.args.get("limit") or 100)
        except ValueError:
            return jsonify({"error": "since_seq/limit must be integers"}), 400
        return jsonify(timeline(_workspace(), since=since, limit=limit))

    @app.get("/api/evolution/events/stream")
    def evolution_events_stream():  # noqa: ANN202
        _require_session()
        from partner.evolution.console import timeline

        rows = timeline(_workspace(), since=0, limit=200)["events"]

        def generate():  # noqa: ANN202
            for row in rows:
                yield f"id: {row.get('seq', '')}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
            yield "event: end\ndata: {}\n\n"

        return app.response_class(generate(), mimetype="text/event-stream")

    @app.post("/api/evolution/actions")
    def evolution_action_route():  # noqa: ANN202
        _require_session()
        from partner.evolution.console import run_action

        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "").strip()
        if not action:
            return jsonify({"error": "action is required"}), 400
        repo_root = str(os.environ.get("PARTNER_REPO_ROOT") or "") or None
        result = run_action(_workspace(), action, body, repo_root=repo_root)
        if not result.get("ok") and action != "run_now":
            return jsonify(result), 400
        return jsonify(result)
