"""Top-level Flask app factory (M1 / Section 10).

Registers auth, api routes, and the static frontend (under
``partner/web/static``).  Binds to 127.0.0.1 by default; do not
expose publicly without a reverse proxy that enforces Origin checks.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

_log = logging.getLogger("partner.web.app")


def create_app(*, workspace_root: str | None = None) -> Any:
    # Installation belongs to the process entry point, not to the kernel.
    from partner.boot.composer import ensure_installed as _ensure_composition_root

    _ensure_composition_root()
    try:
        from flask import Flask, redirect
    except ImportError:
        raise RuntimeError("Flask not installed; run `pip install flask`")
    app = Flask(
        "partner_web",
        static_folder=str(Path(__file__).parent / "static"),
        static_url_path="/static",
    )
    workspace = workspace_root or os.environ.get("PARTNER_WORKSPACE", "~/partner_workspace")
    if workspace:
        app.config["PARTNER_WORKSPACE"] = workspace

    from partner.web.auth import install_auth
    from partner.web.api import register_api_routes
    from partner.web.job_views import register_job_views
    from partner.web.turn import register_turn_routes
    from partner.web.agent_api import register_agent_routes
    from partner.web.team_api import register_team_routes
    from partner.web.arch_api import register_arch_routes
    from partner.web.task_api import register_task_routes
    from partner.web.host_api import register_host_routes
    from partner.web.evolution_api import register_evolution_routes
    from partner.web.cua_api import register_cua_routes
    from partner.web.cua_live_api import register_cua_live_routes
    from partner.web.review_api import register_protocol_approval_routes, register_review_routes
    from partner.web.improve_api import register_improve_routes
    from partner.web.subagent_api import register_subagent_routes
    from partner.web.safety_api import register_safety_routes
    from partner.web.desktop_api import register_desktop_routes
    from partner.web.data_api import register_data_routes
    from partner.web.eval_api import register_eval_routes
    from partner.web.config_api import register_config_api_routes
    from partner.web.settings_api import register_settings_api_routes
    install_auth(app)
    register_api_routes(app)
    register_job_views(app)
    register_turn_routes(app)
    register_agent_routes(app)
    register_team_routes(app)
    register_arch_routes(app)
    register_task_routes(app)
    register_host_routes(app)
    register_evolution_routes(app)
    register_cua_routes(app)
    register_cua_live_routes(app)
    register_review_routes(app)
    register_protocol_approval_routes(app)
    register_improve_routes(app)
    register_subagent_routes(app)
    register_safety_routes(app)
    register_desktop_routes(app)
    register_data_routes(app)
    register_eval_routes(app)
    register_config_api_routes(app)
    register_settings_api_routes(app)

    # Warm the conversation-summary cache in the background: the first sidebar
    # load otherwise re-reads every conversation file on (possibly slow) storage.
    if workspace:
        try:
            from partner.web import chat as _chat

            def _warm_conversations() -> None:
                try:
                    _chat.conversation_page(workspace, limit=1)
                except Exception:  # noqa: BLE001 - best effort warm-up
                    pass

            threading.Thread(
                target=_warm_conversations, name="partner-conv-warm", daemon=True
            ).start()
        except Exception:  # noqa: BLE001 - warm-up must never block boot
            pass

    try:
        from partner.web.subagent_api import get_subagent_manager
        get_subagent_manager(workspace)
    except Exception:  # noqa: BLE001 - recovery bootstrap must not block web startup
        _log.warning("subagent manager bootstrap skipped", exc_info=True)

    # Evidence gate main ledger: default record_only; config can switch to
    # enforce or disable.  The poller reads real event/replay files shared with
    # the executor, so the web process can audit self-evolution jobs without
    # moving Job execution into the web process.
    try:
        from partner.events.evidence_gate import maybe_start_main
        maybe_start_main(workspace)
    except Exception:  # noqa: BLE001 - gate subscription is optional at boot
        _log.warning("evidence gate main subscription skipped", exc_info=True)

    # Startup recovery runs before the app serves its first request: jobs whose
    # worker/lease vanished are finalized as failed, and bubbles left
    # ``running`` by the previous process get their result appended (or their
    # monitor resumed).  A failure here must not prevent the console starting.
    if workspace:
        try:
            from partner.web.executor import recover_stale_jobs
            from partner.web.turn import recover_interrupted_turns
            from partner.orchestration.team import recover_teams_async

            workspace_path = Path(workspace).expanduser().resolve()
            jobs = recover_stale_jobs(workspace_path)
            turns = recover_interrupted_turns(workspace_path)
            if jobs or turns.get("finalized") or turns.get("resumed") or turns.get("interrupted"):
                _log.warning("startup recovery: jobs=%s turns=%s", jobs, turns)
            # Teams run read-only agent turns; re-running unfinished tasks after a
            # crash is safe and keeps finished results.  The sweep runs in a
            # daemon thread so startup (and /healthz) never blocks on a model call.
            recover_teams_async(workspace_path)
        except Exception:  # noqa: BLE001 - the console must still start
            _log.exception("startup recovery failed; continuing without it")

    @app.get("/")
    def root():
        return app.send_static_file("index.html")

    @app.get("/work")
    def work_page():
        # Single entry point: the old /work page is now just the landing page.
        return redirect("/", code=302)

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "workspace": workspace}

    return app


def main() -> None:
    """CLI entry point.

    Binds to 127.0.0.1 by default.  A non-loopback host (e.g. 0.0.0.0) is
    refused unless PARTNER_WEB_ALLOW_PUBLIC is explicitly set, so the web
    console cannot silently become publicly reachable.
    """
    host = os.environ.get("PARTNER_WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("PARTNER_WEB_PORT", "8765"))
    allow_public = os.environ.get("PARTNER_WEB_ALLOW_PUBLIC", "").strip().lower() in ("1", "true", "yes", "on")
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if not loopback and not allow_public:
        raise SystemExit(
            f"refusing to bind non-loopback host {host!r}; set PARTNER_WEB_ALLOW_PUBLIC=1 to opt in"
        )
    create_app().run(host=host, port=port, debug=False)


if __name__ == "__main__":
    main()
