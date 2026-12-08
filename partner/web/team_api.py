"""Agent team HTTP API (`/api/agent/team*`) — Phase 5.

A *team* is a validated DAG of agent tasks.  ``POST /api/agent/team`` starts the
DAG in a background thread and returns immediately; ``GET /api/agent/team/<id>``
returns the durable run record (``<workspace>/state/web/teams/<id>.json``).
"""
from __future__ import annotations

import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Dict

_log = logging.getLogger("partner.web.team_api")


def _workspace() -> Path:
    from flask import current_app

    raw = current_app.config.get("PARTNER_WORKSPACE") or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace"
    return Path(raw).expanduser().resolve()


def _run_in_thread(runner: Any, tasks: Any, team_id: str) -> None:
    try:
        runner.run(tasks, team_id=team_id)
    except Exception:  # noqa: BLE001 - background thread must not die silently
        _log.exception("team %s failed", team_id)


def register_team_routes(app: Any) -> None:
    from flask import request

    @app.post("/api/agent/team")
    def api_team_create() -> Any:
        from partner.orchestration.team import (
            DEFAULT_MAX_PARALLEL,
            TeamError,
            TeamRunner,
            validate_tasks,
        )

        payload = request.get_json(silent=True) or {}
        tasks = payload.get("tasks")
        try:
            validate_tasks(tasks)
            max_parallel = int(payload.get("max_parallel") or DEFAULT_MAX_PARALLEL)
        except TeamError as exc:
            return {"error": str(exc)}, 400
        except (TypeError, ValueError) as exc:
            return {"error": f"max_parallel: {exc}"}, 400
        workspace = _workspace()
        team_id = f"team_{uuid.uuid4().hex[:12]}"
        runner = TeamRunner(
            workspace,
            model=str(payload.get("model") or ""),
            max_parallel=max_parallel,
        )
        thread = threading.Thread(
            target=_run_in_thread,
            args=(runner, tasks, team_id),
            name=f"team-{team_id}",
            daemon=True,
        )
        thread.start()
        return {
            "team_id": team_id,
            "status": "running",
            "task_ids": [str(row.get("task_id")) for row in tasks],
            "max_parallel": runner.max_parallel,
        }, 202

    @app.get("/api/agent/team/<team_id>")
    def api_team_get(team_id: str) -> Any:
        from partner.orchestration.team import TeamError, load_team

        try:
            record = load_team(_workspace(), team_id)
        except TeamError as exc:
            return {"error": str(exc)}, 400
        if record is None:
            return {"error": f"team not found: {team_id}"}, 404
        return record

    @app.get("/api/agent/teams")
    def api_team_list() -> Any:
        from partner.orchestration.team import list_teams

        limit = request.args.get("limit") or 20
        try:
            rows = list_teams(_workspace(), limit=int(limit))
        except (TypeError, ValueError):
            return {"error": "limit must be an integer"}, 400
        return {"teams": rows, "count": len(rows)}
