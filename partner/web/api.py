"""Top-level HTTP API surface (M1 / Section 4) — round 5.

All state-changing routes go through ``partner.application.orchestrator``.
The orchestrator raises ``_IdempotencyInProgress`` when a previous
same-key request is still being processed; the API maps that to a
409 with retry-after metadata.  Idempotency replays return the live
Job status (not hard-coded ``"queued"``).

State honesty: ``static_implemented``.  No request has been served yet.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

try:
    from flask import request, jsonify, abort, session, current_app
    _HAVE_FLASK = True
except Exception:
    _HAVE_FLASK = False


logger = logging.getLogger("partner.web.api")


def _workspace_root() -> Path:
    return Path(session.get("workspace") or current_app.config.get("PARTNER_WORKSPACE")
                or "~/partner_workspace")


def _resolve_caller_subject() -> dict:
    sub = session.get("subject") or {}
    if not sub:
        abort(401, description="not authenticated")
    return sub


def _job_view_url(job_id: str) -> str:
    return f"/?job={job_id}"


def _authorised_job(workspace: Path, job_id: str) -> dict:
    sub = _resolve_caller_subject()
    from partner.index.job_repository import init as _init_repo
    record = _init_repo(workspace).get_record(job_id)
    if not record:
        abort(404, description="job not found")
    allowed = {str(value) for value in sub.get("allowed_instances") or []}
    assigned = str(record.get("assigned_instance") or record.get("origin_instance") or "")
    if assigned and assigned not in allowed:
        abort(403, description="job belongs to an unauthorised instance")
    return record


def _intent_contract_for_mode(mode: str, message: str) -> dict | None:
    """Build the minimal intent contract for an explicit ``mode`` submission.

    Passing a contract makes ``PartnerApplicationService.submit`` skip its
    three intent LLM calls (the reason ``/api/submit`` used to take 1-2
    minutes).  The public product exposes exactly two modes (``PUBLIC_MODES``):
    ``direct_answer`` (conversation) and ``project_iteration`` (bounded work).
    """
    mode = str(mode or "").strip()
    if mode == "direct_answer":
        return {
            "route": "direct_answer",
            "dispatch_target": "direct_answer",
            "workstream_type": "direct_answer",
            "warm_reply": "已收到。",
            "goal": [str(message or "")[:500]],
            "mode": mode,
            "execution_constraints": {"suppress_user_delivery": False},
        }
    return {
        "route": "project_iteration",
        "dispatch_target": "project_iteration",
        "workstream_type": "project_research",
        "warm_reply": "已收到，开始执行。",
        "goal": [str(message or "")[:500]],
        "mode": mode,
    }


def register_api_routes(app: Any) -> None:
    if not _HAVE_FLASK:
        return

    @app.get("/api/runtime/flags")
    def runtime_flags() -> Any:
        from partner.evolution.rollout import list_flags

        subject = _resolve_caller_subject()
        cohort = str(subject.get("subject_id") or "default")
        workspace = app.config.get("PARTNER_WORKSPACE") or ""
        flags = list_flags(workspace, cohort) if workspace else {}
        return jsonify({"ok": True, "cohort": cohort, "flags": flags})

    @app.get("/api/runtime/observer")
    def runtime_observer() -> Any:
        from partner.evolution.feedback_observer import observer_feed

        workspace = app.config.get("PARTNER_WORKSPACE") or ""
        return jsonify({"ok": True, "feed": observer_feed(workspace) if workspace else {}})

    @app.post("/api/feedback")
    def feedback() -> Any:
        from partner.evolution.user_signals import record_signal

        body = request.get_json(silent=True) or {}
        summary = str(body.get("message") or "").strip()
        if not summary:
            abort(400, description="message is required")
        subject = _resolve_caller_subject()
        kind = str(body.get("kind") or "outcome_feedback").strip().lower()
        consent = str(body.get("consent") or "none").strip().lower()
        privacy = str(body.get("privacy") or "private").strip().lower()
        result = record_signal(
            app.config.get("PARTNER_WORKSPACE") or "",
            kind, summary, user_scope=str(subject.get("subject_id") or "workspace"),
            consent=consent, privacy=privacy, source="web_feedback",
            metadata={"needs": body.get("needs") or [], "rating": body.get("rating")},
        )
        if not result.get("ok"):
            abort(400, description=str(result.get("reason") or "invalid feedback"))
        return jsonify({"ok": True, "signal_id": result["signal"]["id"],
                        "consent": consent, "privacy": privacy})

    @app.post("/api/submit")
    def submit() -> Any:
        started_at = time.perf_counter()
        body = request.get_json(silent=True) or {}
        sub = _resolve_caller_subject()
        # Single-instance product: the caller no longer has to pick an
        # instance.  The product runs one fixed instance (``01``); any other
        # value is rejected instead of silently accepted for compatibility.
        instance = str(body.get("instance") or "01")
        if instance != "01":
            abort(400, description="instance is fixed to '01' for the single-instance product")
        from partner.application.models import PUBLIC_MODES

        mode = str(body.get("mode") or "").strip()
        if not mode:
            abort(400, description=(
                "mode is required for /api/submit; "
                "use POST /api/turn for conversational turns"))
        if mode not in PUBLIC_MODES:
            abort(400, description=(
                f"unsupported mode '{mode}'; the product exposes only "
                f"{', '.join(PUBLIC_MODES)} (conversation and bounded work)"))
        if body.get("project_id"):
            abort(400, description="project_id and mode are mutually exclusive")
        message = str(body.get("message") or "").strip()
        if not message:
            abort(400, description="message is required")
        # Explicit mode => hand the service a minimal contract so it never
        # calls the intent LLM.  This is what keeps /api/submit in the
        # sub-second range instead of the old 1-2 minute synchronous path.
        intent_contract = _intent_contract_for_mode(mode, message)

        from partner.application.orchestrator import (
            orchestrate_submit,
            IdempotencyConflict,
            IdempotencyScopeError, NotYetOwned,
            UnauthorisedInstanceError,
        )
        from partner.application.orchestrator import _IdempotencyInProgress

        request_id = body.get("request_id")
        if request_id and len(str(request_id)) < 8:
            abort(400, description="request_id must be >= 8 chars")

        # The web console is the only product entry: submissions are always
        # routed to the browser-visible run trace, never to an external bot.
        submit_channel = str(body.get("channel") or "web")
        constraints = dict(body.get("execution_constraints") or {})
        if intent_contract:
            # The service only honours a few constraint keys from the contract
            # (max_rounds / durations); evolution_cycle must arrive through the
            # explicit transport constraints to override the rollout default
            # that would otherwise attach the long autonomous_evolution child.
            constraints = {
                **dict(intent_contract.get("execution_constraints") or {}),
                **constraints,
            }
        try:
            result = orchestrate_submit(
                workspace_root=str(_workspace_root()),
                text=message,
                channel=submit_channel,
                sender_id=str(body.get("sender_id") or
                              f"web:{sub.get('subject_id', 'anon')}:{instance}"),
                sender_name=str(body.get("sender_name") or
                                sub.get("display_name") or "WebUser"),
                persona_hint=instance,
                project_id="",
                mode=mode,
                scope=str(body.get("scope") or ""),
                execution_constraints=constraints,
                attachments=body.get("attachments"),
                # Report/PDF generation is opt-in only: the console must not
                # attach the report flow to every submission automatically.
                report_policy=str(body.get("report_policy") or "none"),
                request_id=request_id,
                subject_allowed_instances=sub.get("allowed_instances") or [],
                subject_id=str(sub.get("subject_id") or ""),
                attachments_signature=body.get("attachments_signature"),
                intent_contract=intent_contract,
            )
        except IdempotencyConflict as exc:
            return jsonify({
                "status": "conflict", "error": str(exc),
                "request_id": request_id,
            }), 409
        except _IdempotencyInProgress as exc:
            return jsonify({
                "status": "in_progress",
                "error": str(exc),
                "request_id": request_id,
                "retry_after_ms": 1500,
            }), 409
        except (IdempotencyScopeError, NotYetOwned) as exc:
            return jsonify({"status": "rejected", "error": str(exc)}), 409
        except UnauthorisedInstanceError as exc:
            return jsonify({"status": "rejected", "error": f"unauthorised: {exc}"}), 403
        except Exception as exc:
            logger.exception("submit: orchestrator failed")
            return jsonify({"error": str(exc)}), 500

        return jsonify({
            "status": "queued" if not result.was_idempotent_hit else "idempotent_replay",
            "elapsed_ms": round((time.perf_counter() - started_at) * 1000.0, 1),
            "accepted": True,
            "queued": not result.was_idempotent_hit,
            "job_id": result.job_id,
            "assigned_instance": result.assigned_instance,
            "persona_hint": result.persona_hint,
            "flow_id": None,
            "web_view_url": _job_view_url(result.job_id) if result.job_id else None,
            "delivery": {"web": "pending"},
            "request_id": result.request_id,
            "fingerprint": result.fingerprint,
            "owner_token": result.owner_token,
            "was_idempotent_hit": result.was_idempotent_hit,
            "live_status": result.status,
        })

    # -- conversational chat -------------------------------------------------
    @app.post("/api/chat")
    def chat_post() -> Any:
        """Accept one chat turn and answer it in a background thread.

        Returns immediately (``status="thinking"``); the assistant reply is
        written into the conversation file by ``partner.web.chat``.
        """
        _resolve_caller_subject()
        body = request.get_json(silent=True) or {}
        message = str(body.get("message") or "").strip()
        if not message:
            return jsonify({"error": "message is required"}), 400
        conversation_id = str(body.get("conversation_id") or "").strip()
        from partner.web import chat as chat_store
        try:
            value = chat_store.post_message(
                workspace=_workspace_root(),
                conversation_id=conversation_id,
                text=message,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except OSError as exc:
            logger.exception("chat: conversation storage failed")
            return jsonify({"error": f"conversation storage unavailable: {exc}"}), 503
        return jsonify(value)

    @app.get("/api/chat/<conversation_id>")
    def chat_get(conversation_id: str) -> Any:
        _resolve_caller_subject()
        from partner.web import chat as chat_store
        workspace = _workspace_root()
        conversation = chat_store.get_conversation(workspace, conversation_id)
        if conversation is None:
            return jsonify({"error": "conversation not found"}), 404
        try:
            from partner.web.turn import finalize_running_work
            if finalize_running_work(workspace, conversation):
                conversation = (chat_store.get_conversation(workspace, conversation_id)
                                or conversation)
        except Exception:  # noqa: BLE001 - lazy finalize is best-effort
            logger.exception("chat_get: lazy work finalize failed")
        try:
            chat_store.project_evolution_queue(workspace, conversation)
        except Exception:  # noqa: BLE001 - projection is best-effort
            logger.exception("chat_get: evolution projection failed")
        return jsonify(chat_store.public_conversation(conversation, workspace=workspace))

    @app.patch("/api/conversations/<conversation_id>")
    def conversation_rename(conversation_id: str) -> Any:
        _resolve_caller_subject()
        body = request.get_json(silent=True) or {}
        title = str(body.get("title") or "").strip()
        if not title:
            return jsonify({"error": "title is required"}), 400
        from partner.web import chat as chat_store
        updated = chat_store.update_title(_workspace_root(), conversation_id, title)
        if updated is None:
            return jsonify({"error": "conversation not found"}), 404
        return jsonify(updated)

    @app.get("/api/conversations")
    def conversations_list() -> Any:
        _resolve_caller_subject()
        try:
            limit = max(1, min(int(request.args.get("limit", 50)), 200))
            offset = max(0, int(request.args.get("offset", 0)))
        except (TypeError, ValueError):
            limit, offset = 50, 0
        from partner.web import chat as chat_store
        try:
            page = chat_store.conversation_page(_workspace_root(), limit=limit,
                                                offset=offset)
        except OSError as exc:
            return jsonify({"conversations": [], "total": 0, "has_more": False,
                            "error": str(exc)}), 503
        return jsonify(page)

    @app.post("/api/cancel/<job_id>")
    def cancel(job_id: str) -> Any:
        sub = _resolve_caller_subject()
        workspace = _workspace_root()
        try:
            from partner.index.job_repository import init as _init_repo
            repo = _init_repo(workspace)
            ok = repo.request_cancel(job_id, actor=f"web:{sub.get('subject_id', 'anon')}")
        except Exception as exc:
            return jsonify({"error": f"cancel failed: {exc}"}), 500
        return jsonify({"status": "cancel_requested" if ok else "not_found",
                         "job_id": job_id}), (200 if ok else 404)

    @app.get("/api/jobs/<job_id>")
    def get_job(job_id: str) -> Any:
        workspace = _workspace_root()
        record = _authorised_job(workspace, job_id)
        # Redact metadata.json secret keys.
        record.pop("metadata_json", None)
        record.pop("metadata", None)
        from partner.runtime.event_run_log import sanitize
        return jsonify({"job": sanitize(record)})

    @app.get("/api/jobs/<job_id>/timeline")
    def job_timeline(job_id: str) -> Any:
        workspace = _workspace_root()
        record = _authorised_job(workspace, job_id)
        try:
            from partner.index.job_repository import init as _init_repo
            repo = _init_repo(workspace)
            history = repo.history(job_id)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        return jsonify({"job_id": job_id, "history": history, "events": history,
                         "current_status": record.get("status")})

    @app.get("/api/jobs/<job_id>/run-trace")
    def job_run_trace(job_id: str) -> Any:
        workspace = _workspace_root()
        _authorised_job(workspace, job_id)
        try:
            from partner.presentation.run_trace import trace_overview
            value = trace_overview(workspace, job_id,
                                   after=int(request.args.get("after", "0")),
                                   limit=int(request.args.get("limit", "120")),
                                   view=str(request.args.get("view", "business")))
        except ValueError as exc:
            abort(400, description=str(exc))
        return jsonify(value)

    @app.get("/api/jobs/<job_id>/run-trace/events/<event_id>")
    def job_run_trace_event(job_id: str, event_id: str) -> Any:
        workspace = _workspace_root()
        _authorised_job(workspace, job_id)
        try:
            from partner.presentation.run_trace import event_detail
            value = event_detail(workspace, job_id, event_id)
        except ValueError as exc:
            abort(400, description=str(exc))
        except FileNotFoundError:
            abort(404, description="event trace not found")
        return jsonify(value)

    @app.get("/api/jobs/<job_id>/events")
    def job_events(job_id: str) -> Any:
        """Server-Sent Events stream of timeline updates.

        Cursor is the rowid in job_history; on each tick the client
        receives any history rows with seq > after.
        """
        workspace = _workspace_root()
        _authorised_job(workspace, job_id)
        after = int(request.args.get("after", "0"))
        from partner.web.sse import make_sse_response
        return make_sse_response(workspace=workspace,
                                  job_id=job_id, after=after)

    @app.get("/api/projects")
    def list_projects() -> Any:
        _resolve_caller_subject()
        workspace = _workspace_root()
        projects: list[dict[str, Any]] = []
        try:
            from partner.projects.dynamic_project_registry import DynamicProjectRegistry
            reg = DynamicProjectRegistry(workspace)
            projects = [{"project_id": r.project_id, "status": r.status,
                         "owner_instance": r.owner_instance,
                         "summary": r.summary}
                        for r in reg.list_projects(include_archived=False)]
        except Exception as exc:
            logger.warning("project registry unavailable, falling back to disk: %s", exc)
        if not projects:
            root = workspace / "projects"
            if root.is_dir():
                for entry in sorted(root.iterdir()):
                    if not entry.is_dir() or entry.name.startswith("."):
                        continue
                    summary = ""
                    brief = entry / "project_brief.md"
                    if brief.is_file():
                        try:
                            summary = brief.read_text(encoding="utf-8", errors="replace")[:360].strip()
                        except OSError:
                            summary = ""
                    projects.append({"project_id": entry.name, "status": "active",
                                     "owner_instance": "01", "summary": summary})
        return jsonify({"projects": projects})

    @app.get("/api/capability_matrix")
    def capability_matrix() -> Any:
        _resolve_caller_subject()
        p = Path(__file__).resolve().parents[2] / "docs/research/capability_matrix.md"
        if not p.exists():
            return jsonify({"error": "capability matrix not found"}), 404
        return jsonify({"path": str(p), "size_bytes": p.stat().st_size})

    @app.get("/api/evolution/runs")
    def evolution_runs() -> Any:
        _resolve_caller_subject()
        workspace = _workspace_root()
        runs = []
        runs_dir = workspace / "runs"
        if runs_dir.exists():
            for run_json in sorted(runs_dir.glob("*/run.json")):
                try:
                    payload = json.loads(run_json.read_text(encoding="utf-8"))
                    m = payload.get("manifest") or {}
                    runs.append({
                        "run_id": m.get("run_id"),
                        "protocol_id": m.get("protocol_id"),
                        "parent_run_id": m.get("parent_run_id"),
                        "code_sha": m.get("code_sha"),
                        "code_dirty": m.get("code_dirty"),
                        "model": m.get("model"),
                        "state": m.get("state"),
                        "score_count": m.get("score_count", 0),
                        "issue_count": m.get("issue_count", 0),
                        "fixture": m.get("fixture"),
                        "started_at": m.get("started_at"),
                        "finished_at": m.get("finished_at"),
                    })
                except Exception:
                    continue
        if not runs:
            # The single-instance runtime records regression rounds under
            # state/evolution_regression/<job>/; surface them so the console is
            # not empty just because the legacy workspace/runs tree is unused.
            reg_root = workspace / "state" / "evolution_regression"
            if reg_root.is_dir():
                for job_dir in sorted(reg_root.glob("job_*")):
                    job_json = job_dir / "regression_job.json"
                    if not job_json.is_file():
                        try:
                            mtime = job_dir.stat().st_mtime
                        except OSError:
                            continue
                        payload = {}
                    else:
                        try:
                            payload = json.loads(job_json.read_text(encoding="utf-8"))
                            mtime = job_json.stat().st_mtime
                        except Exception:
                            continue
                    state = str(payload.get("status") or payload.get("reason") or "recorded")
                    import datetime as _dt
                    runs.append({
                        "run_id": job_dir.name,
                        "protocol_id": "evolution_regression",
                        "parent_run_id": payload.get("job_id"),
                        "code_sha": "", "code_dirty": None, "model": "",
                        "state": state, "score_count": 0, "issue_count": 0,
                        "fixture": "",
                        "started_at": _dt.datetime.utcfromtimestamp(mtime).isoformat() + "Z",
                        "finished_at": "",
                    })
        return jsonify({"runs": runs[:min(int(request.args.get("limit", 100)), 500)]})

    @app.get("/api/evolution/<run_id>/compare")
    def evolution_compare(run_id: str) -> Any:
        _resolve_caller_subject()
        path = _workspace_root() / "runs" / run_id / "run.json"
        if not path.exists():
            abort(404, description="run not found")
        payload = json.loads(path.read_text(encoding="utf-8"))
        scores = payload.get("scores", []) or []
        issues = payload.get("issues", []) or []
        return jsonify({
            "comparison": {
                "run_id": run_id,
                "all_scores": scores,
                "issues": issues,
                "manifest": payload.get("manifest"),
            }
        })

    @app.get("/api/artifacts")
    def list_artifacts() -> Any:
        _resolve_caller_subject()
        workspace = _workspace_root()
        try:
            from partner.index.artifact_repository import init as _init_art
            repo = _init_art(workspace)
        except Exception as exc:
            return jsonify({"error": f"artifact index unavailable: {exc}",
                            "artifacts": []}), 503
        job_id = request.args.get("job_id", "")
        kind = request.args.get("type", "")
        limit = min(int(request.args.get("limit", 100)), 500)
        try:
            if job_id:
                artifacts = repo.by_job(job_id, kind=kind, limit=limit)
            elif kind:
                artifacts = repo.by_kind(kind, limit=limit)
            else:
                artifacts = repo.recent(limit)
                if not artifacts:
                    for root in (workspace / "state" / "event_runtime" / "work",
                                 workspace / "state" / "run_logs"):
                        if root.is_dir():
                            repo.discover_bounded(root, max_files=150)
                    artifacts = repo.recent(limit)
        except Exception as exc:
            return jsonify({"error": str(exc), "artifacts": []}), 503
        projected = []
        for row in artifacts:
            value = dict(row)
            value["type"] = value.get("kind") or ""
            value["size_bytes"] = int(value.get("byte_size") or 0)
            value["produced_at"] = value.get("created_at")
            value["download_url"] = f"/api/artifacts/{value.get('artifact_id')}/download"
            suffix = Path(str(value.get("path") or "")).suffix.lower()
            value["previewable"] = suffix in {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".md", ".txt", ".json"}
            value["preview_url"] = f"/api/artifacts/{value.get('artifact_id')}/preview"
            projected.append(value)
        return jsonify({"artifacts": projected})

    @app.get("/api/artifacts/<artifact_id>/download")
    def download_artifact(artifact_id: str) -> Any:
        _resolve_caller_subject()
        workspace = _workspace_root()
        try:
            from partner.index.artifact_repository import init as _init_art
            row = _init_art(workspace).get(artifact_id)
        except Exception as exc:
            return jsonify({"error": f"artifact index unavailable: {exc}"}), 503
        if not row:
            abort(404, description="artifact not found")
        _authorised_job(workspace, str(row.get("job_id") or ""))
        path = Path(str(row.get("path") or ""))
        if not path.is_file():
            abort(404, description="artifact file missing")
        from flask import send_file
        return send_file(path, as_attachment=True, download_name=path.name)

    @app.get("/api/artifacts/<artifact_id>/preview")
    def preview_artifact(artifact_id: str) -> Any:
        """Display a registered, authorised artifact without exposing paths."""
        _resolve_caller_subject()
        workspace = _workspace_root()
        try:
            from partner.index.artifact_repository import init as _init_art
            row = _init_art(workspace).get(artifact_id)
        except Exception as exc:
            return jsonify({"error": f"artifact index unavailable: {exc}"}), 503
        if not row:
            abort(404, description="artifact not found")
        _authorised_job(workspace, str(row.get("job_id") or ""))
        path = Path(str(row.get("path") or ""))
        if not path.is_file():
            abort(404, description="artifact file missing")
        suffix = path.suffix.lower()
        allowed = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".md", ".txt", ".json"}
        if suffix not in allowed:
            abort(415, description="artifact type is not previewable")
        from flask import send_file
        return send_file(path, as_attachment=False, download_name=path.name,
                         mimetype={".md": "text/plain; charset=utf-8",
                                   ".txt": "text/plain; charset=utf-8",
                                   ".json": "application/json"}.get(suffix))

    @app.get("/api/learning/sources")
    def learning_sources() -> Any:
        _resolve_caller_subject()
        workspace = _workspace_root()
        try:
            import yaml
            candidates = [
                workspace / "docs/dependencies/external_sources.yaml",
                Path(__file__).resolve().parents[2] / "docs/dependencies/external_sources.yaml",
            ]
            path = next((p for p in candidates if p.exists()), candidates[0])
            data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        except Exception as exc:
            return jsonify({"error": f"manifest unreadable: {exc}",
                            "sources": []}), 503
        srcs = []
        for s in (data or {}).get("sources", []) or []:
            srcs.append({
                "id": s.get("id"), "title": s.get("title"),
                "url": s.get("url"), "version_reference": s.get("version_reference"),
                "licence": s.get("licence"), "status": s.get("status"),
                "reused_in": s.get("reused_in"),
            })
        return jsonify({"sources": srcs})

    @app.get("/api/config")
    def config_view() -> Any:
        _resolve_caller_subject()
        workspace = _workspace_root()
        out = {"instances": [], "model": "unknown", "budget": {}, "mode": "single-process"}
        cfg_path = workspace / "config" / "partner_config.json"
        instances_cfg: dict = {}
        if cfg_path.exists():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                instances_cfg = ((cfg.get("instances") or {}) if isinstance(cfg, dict) else {})
            except Exception:
                instances_cfg = {}
        # The product runs one fixed instance; the legacy 01-05 selector was removed.
        inst_cfg = instances_cfg.get("01") or {}
        out["instances"].append({
            "instance_id": "01",
            "persona_hint": "01",
            "bot_id": "",
            "bot_name": inst_cfg.get("bot_name", ""),
        })
        api_path = workspace / "config" / "api.json"
        if api_path.exists():
            try:
                api_data = json.loads(api_path.read_text(encoding="utf-8"))
                out["model"] = api_data.get("default_provider", "unknown")
                apis = api_data.get("apis") or {}
                chosen = apis.get(out["model"]) or {}
                out["model"] = chosen.get("model", out["model"])
            except Exception:
                pass
        return jsonify(out)


# Required for time import inside submit().
import time
