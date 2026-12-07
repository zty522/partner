"""One application service for every Partner user interface.

This layer owns user intent intake and durable background Jobs.  It does not
execute tools: dispatch pins a canonical Event Flow consumed by EventWorker.
No legacy inbox, batch planner, or Harness participates in production.
"""

from __future__ import annotations
from partner.application.improvement_mode_router import route_improvement_mode

import fcntl
import json
import logging
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Sequence, Union

from partner.governance.instance_native import PROJECTS
from partner.projects.dynamic_project_registry import DynamicProjectRegistry
from partner.projects.session_context import SessionContext
from partner.event_fabric import EventLedger, EventSummary, NextEventSelector
from partner.event_fabric import EventFlowController, EventFlowStore, build_catalog
from partner.event_flows import build_flow_registry
from partner.runtime.request_budget import validate_constraints

from .models import JobRecord, Submission


PROJECT_TO_INSTANCE = {project_id: instance_id for instance_id, (project_id, _title) in PROJECTS.items()}
PROJECT_TITLES = {project_id: title for _instance_id, (project_id, title) in PROJECTS.items()}

_PROJECT_MARKERS = {
    "xiaohongshu_operations": ("小红书", "公众号", "社交账号", "内容运营"),
    "molecular_generation": ("分子生成", "靶点", "对接", "targetdiff", "药物", "molecule"),
    "molecular_dynamics_study": ("分子动力学", "amber", "gromacs", "md 模拟", "md模拟"),
    "literature_github_learning": ("github", "论文", "文献", "源码", "外部学习", "主动学习"),
    "partner_explore": ("partner 自进化", "自进化", "harness", "candidate", "partner框架"),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _duration_constraints_from_text(text: str) -> dict[str, object]:
    """Extract only an explicit wall-clock continuation request.

    This is transport semantics, like ``/benchmark``: the model still plans
    every Event, but it must not silently turn “持续三小时” into a fixed number
    of rounds.  Chinese numerals are deliberately limited to common operator
    phrasing so ordinary prose is not treated as a runtime command.
    """
    raw = str(text or '')
    numerals = {'半': 0.5, '一': 1, '两': 2, '二': 2, '三': 3, '四': 4,
                '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}
    match = re.search(
        r'(?:持续|连续|接着|一直)?\s*(?P<count>\d+(?:\.\d+)?|半|一|两|二|三|四|五|六|七|八|九|十)\s*'
        r'(?P<unit>小时|个小时|分钟)(?:持续|连续|运行|执行|推进|迭代)?', raw)
    if not match or not re.search(r'(持续|连续|一直|运行|执行|推进|迭代)', raw):
        return {}
    token = match.group('count')
    count = numerals.get(token, float(token) if re.fullmatch(r'\d+(?:\.\d+)?', token) else 0)
    seconds = int(count * (3600 if '小时' in match.group('unit') else 60))
    if not 300 <= seconds <= 86400:
        return {}
    return {'continuation_mode': 'until_deadline',
            'run_duration_seconds': seconds,
            'finalization_reserve_seconds': min(600, max(60, seconds // 10))}


def _root(value: str | os.PathLike) -> Path:
    path = Path(value).expanduser().resolve()
    if path.parent.name == "instances":
        return path.parent.parent
    return path


def _project_via_classifier(text: str, *,
                             workspace_root: "Path" = None,
                             persona_hint: str = "",
                             explicit: str = "",
                             conversation_id: str = "") -> "ProjectDecision":
    """4-level classification path for ``feature_flag == "new"``.

    Always returns a :class:`ProjectDecision` — caller branches on
    ``decision.kind`` rather than guessing project_id from a slug string.
    """
    try:
        from partner.application.project_classifier import (
            ProjectClassifier, ProjectDecision, Kind,
        )
    except Exception:
        # Classifier module unavailable (rare) — return a synthetic
        # CHAT_REPLY decision so the message path stays alive.
        return _fallback_chat_decision(
            reason="classifier module unavailable",
        )

    # workspace_root is passed in by the caller (submit() has self.root).
    # If missing (e.g. unit test calling _project directly), fall back to
    # a heuristic rooted at service.py's parent directory.
    if workspace_root is None:
        workspace_root = Path(__file__).resolve().parents[2]

    try:
        registry = DynamicProjectRegistry(workspace_root=workspace_root)
        session = SessionContext(workspace_root=workspace_root)
        classifier = ProjectClassifier(
            workspace_root=workspace_root,
            session_context=session,
            registry=registry,
            semantic_backend="none",
        )
        return classifier.classify(
            request=text,
            conversation_id=conversation_id,
            explicit_project_id=explicit,
        )
    except Exception as exc:  # noqa: BLE001
        # Log the real cause so the operator can fix it.
        import logging
        logging.getLogger("partner.application.service").exception(
            "[ADR 0099] classifier call failed, falling back to CHAT_REPLY: %s",
            type(exc).__name__,
        )
        return _fallback_chat_decision(
            reason=f"classifier call failed: {type(exc).__name__}: {exc}",
        )


def _fallback_chat_decision(*, reason: str) -> "ProjectDecision":
    """Build a synthetic CHAT_REPLY ProjectDecision without importing
    the classifier module — safe to call from anywhere in service.py."""
    from partner.application.project_classifier import ProjectDecision, Kind
    return ProjectDecision(
        kind=Kind.CHAT_REPLY,
        source_level="L0",
        confidence=0.0,
        reason=reason,
    )


def _normalise_project_result(
    raw: Any, *, workspace_root: "Path", instance_id: str,
) -> str:
    """Legacy-friendly wrapper: returns just the project_id string.

    If ``raw`` is a ProjectDecision (new flag), resolve via
    ``_resolve_classifier_decision`` and return its project_id.
    Legacy callers receive a plain string and are unchanged.

    Chat replies degrade to "" so callers like ``project_query`` and
    ``modify_work`` short-circuit cleanly without crashing on a
    missing project_id.
    """
    if isinstance(raw, str):
        return raw
    decision = raw
    resolved = _resolve_classifier_decision(
        decision, workspace_root=workspace_root, instance_id=instance_id,
    )
    return resolved.get("project_id") or ""


def _normalise_project_result_full(
    raw: Any, *, workspace_root: "Path", instance_id: str,
) -> tuple:
    """Same as ``_normalise_project_result`` but returns the full dict
    so the submit() function can attach an explanatory message to the
    Submission reply.
    """
    if isinstance(raw, str):
        return raw, {}
    resolved = _resolve_classifier_decision(
        raw, workspace_root=workspace_root, instance_id=instance_id,
    )
    return resolved.get("project_id") or "", resolved


def _resolve_classifier_decision(
    decision: Any,
    *,
    workspace_root: "Path",
    instance_id: str,
) -> dict[str, str]:
    """Resolve a classifier decision without creating project artifacts.

    The intent and project-init Events own all new-project mutations.
    Returns a dict with keys:
      ``project_id``     — the slug we will hand to downstream code (or "" for chat)
      ``hint``           — original slug from classifier
      ``kind``           — passthrough of decision.kind.value
      ``status``         — "continue" | "pending_init" | "chat" | "failed"
      ``message``        — human-readable one-liner for the Submission
    """
    try:
        from partner.application.project_classifier import Kind as _KindEnum
    except Exception:
        _KindEnum = None

    if decision.kind == _KindEnum.CHAT_REPLY or str(decision.kind) == "Kind.CHAT_REPLY":
        return {
            "project_id": "",
            "hint": "",
            "kind": "chat_reply",
            "status": "chat",
            "message": "问题已排队，将通过问答 Event 回复。",
        }

    if decision.kind == _KindEnum.EXISTING_PROJECT or str(decision.kind) == "Kind.EXISTING_PROJECT":
        if decision.project_id:
            return {
                "project_id": decision.project_id,
                "hint": "",
                "kind": "existing_project",
                "status": "continue",
                "message": "",
            }
        # existing_project 但 LLM 没给 project_id —— 退化
        return {
            "project_id": "",
            "hint": "",
            "kind": "existing_project",
            "status": "failed",
            "message": "分类器说是已有项目但没给项目 ID；请重述。",
        }

    # Resolve a tentative slug; only interaction.project_init creates it.
    raw_slug = (decision.project_hint or "").strip() or "new_project"
    import re as _re
    # Three-tier normalisation:
    #   1. ASCII-only tokens get joined with "_" (English-friendly)
    #   2. If pure CJK, take first 6 chars (preserves meaning for Chinese
    #      project names) — filesystem supports UTF-8 on WSL/NTFS.
    #   3. If everything else fails, fall back to "new_project"
    ascii_parts = _re.findall(r"[A-Za-z0-9]+", raw_slug)
    cjk_chars = _re.findall(r"[\u4e00-\u9fff]", raw_slug)
    if ascii_parts:
        slug = "_".join(ascii_parts).lower()[:32].rstrip("_") or "new_project"
    elif cjk_chars:
        slug = "".join(cjk_chars)[:8] or "new_project"
    else:
        slug = "new_project"
    return {
        "project_id": slug, "hint": slug, "kind": "new_project_kind",
        "status": "pending_init",
        "message": "请求已排队，先理解意图；需要新项目时由 Event 创建。",
    }



class PartnerApplicationService:
    """Durable project/job facade; safe for multiple frontend processes."""

    def __init__(self, workspace_root: str | os.PathLike):
        self.root = _root(workspace_root)
        self.state = self.root / "state" / "application"
        self.jobs_dir = self.state / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.fabric = EventLedger(self.root)
        # Auto-install the JobRepository dual-write hook so every _save()
        # mirrors into the authoritative SQLite jobs.db.
        try:
            from partner.application.service_db_patch import install_save_db_hook
            install_save_db_hook()
        except Exception:
            pass

    def _application_config(self) -> dict[str, Any]:
        """Read ``application.*`` block from ``config/partner_config.json``.

        Returns an empty dict on any error.  This is the canonical place
        to look up ``application.*`` runtime flags added by ADR 0099.
        """
        try:
            value = json.loads((self.root / "config/partner_config.json").read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return {}
        return dict(value.get("application") or {})

    def _feature_flag_application(self) -> dict[str, str]:
        """Extract ADR 0099 feature flags with defaults = legacy.

        ``instance_project_binding``  defaults to ``"legacy"`` (no change)
        ``semantic_retrieval_backend`` defaults to ``"none"``   (no L3 hits)
        ``new_project_fallback``      defaults to ``"project_init"``
        """
        cfg = self._application_config()
        return {
            "instance_project_binding": str(cfg.get("instance_project_binding") or "legacy").strip(),
            "semantic_retrieval_backend": str(cfg.get("semantic_retrieval_backend") or "none").strip(),
            "new_project_fallback": str(cfg.get("new_project_fallback") or "project_init").strip(),
        }

    def _intent_enrichment_enabled(self) -> bool:
        try:
            value = json.loads((self.root / "config/partner_config.json").read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return False
        application = dict(value.get("application") or {})
        return str(application.get("intent_enrichment") or "").lower() == "three_pass_required"

    def _project_intent_context(self, project_id: str, persona_hint: str) -> dict[str, Any]:
        """Return bounded project memory so short user messages stay useful."""
        project = str(project_id or "").strip()
        dynamic = {row.project_id:row for row in DynamicProjectRegistry(self.root).list_projects(include_archived=True)}
        if not project and persona_hint in PROJECTS:
            project = PROJECTS[persona_hint][0]
        if project not in PROJECT_TO_INSTANCE and project not in dynamic:
            return {}
        directory = self.root / "share" / "projects" / project

        def _bounded_text(name: str, limit: int = 2400) -> str:
            try:
                return (directory / name).read_text(encoding="utf-8")[:limit]
            except OSError:
                return ""

        # Project ownership vs task execution identity are DISTINCT.  The
        # project may have a default owner (suggestion), but the task is
        # executed by the explicitly specified Partner (persona_hint); a
        # default owner must never overwrite that.
        default_owner = PROJECT_TO_INSTANCE.get(project) or dynamic[project].owner_instance
        context: dict[str, Any] = {
            "project_default_owner": default_owner,
            "executing_partner": persona_hint or default_owner or "",
            # Backward-compat alias: keep instance_id as the *default owner*
            # hint; the authoritative execution identity is executing_partner.
            "instance_id": default_owner,
            "project_id": project,
            "project_title": PROJECT_TITLES.get(project, project),
            "project_brief": _bounded_text("project_brief.md"),
            "project_state": _bounded_text("state.md"),
        }
        receipt_dir = directory / "governance" / "receipts"
        receipts = sorted(receipt_dir.glob("*.json")) if receipt_dir.exists() else []
        if receipts:
            latest = receipts[-1]
            try:
                value = json.loads(latest.read_text(encoding="utf-8"))
            except (OSError, TypeError, ValueError):
                value = {}
            context["latest_receipt"] = {
                "path": str(latest),
                "receipt_id": value.get("receipt_id"),
                "iteration": value.get("iteration"),
                "goal": value.get("goal"),
                "findings": list(value.get("findings") or [])[-3:],
                "next_actions": list(value.get("next_actions") or [])[:3],
                "unresolved_questions": list(value.get("unresolved_questions") or [])[:3],
                "stop_reason": value.get("stop_reason"),
            }
        return context

    def _enrich_intent(
        self,
        text: str,
        job_id: str,
        *,
        project_id: str = "",
        persona_hint: str = "",
    ) -> dict[str, Any]:
        """Persist intake context; the three LLM passes execute inside the Flow.

        Older releases called a v2 intent helper here and then repeated the
        same reasoning in the Event Flow.  Intake is now deliberately cheap
        and cannot claim that model interpretation happened before execution.
        """
        return {"ok": True, "status": "pending_event_flow", "_model_calls": 0,
                "intent": {"original_request": text,
                           "project_context": self._project_intent_context(project_id, persona_hint)}}

    @contextmanager
    def _locked(self):
        path = self.state / ".lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _save(self, job: JobRecord) -> None:
        from partner.index.job_repository import init
        job.updated_at = _now()
        repo=init(self.root)
        repo.upsert_from_record(job.to_dict(), actor='ApplicationService._save',
            projection_path=self.jobs_dir/f'{job.job_id}.json')
        for row in repo.outbox_pending():
            if row['job_id']==job.job_id:repo.outbox_emit_legacy_json(row['seq'])

    def _append_event(self, event_type: str, job: JobRecord, **extra: Any) -> None:
        row = {"schema_version": 1, "event_type": event_type, "at": _now(),
               "job_id": job.job_id, "project_id": job.project_id,
               "status": job.status, **extra}
        with (self.state / "events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def list_jobs(self, *, project_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
        from partner.index.resource_catalog import job_records
        return job_records(self.root,project_id=project_id,limit=max(1,limit))

    def control_job(self, job_id: str, action: str) -> dict[str, Any]:
        """Persist a checkpoint-safe pause/resume/cancel request.

        Running non-idempotent Events are never killed halfway through; the
        worker applies pause/cancel immediately after their terminal is
        recorded.  Resume makes a paused Job schedulable again.
        """
        action = str(action or "").lower()
        if action not in {"pause", "resume", "cancel"}:
            return {"ok": False, "error": "unsupported_control_action"}
        path = self.jobs_dir / f"{job_id}.json"
        with self._locked():
            try:
                from partner.index.job_repository import init
                raw = init(self.root).get_record(job_id)
                if raw is None:raise ValueError('job not found')
                job = JobRecord(**{key: value for key, value in raw.items()
                                   if key in JobRecord.__dataclass_fields__})
            except (OSError, TypeError, ValueError):
                return {"ok": False, "error": "job_not_found"}
            if job.status in {"completed", "failed", "cancelled"} and action != "resume":
                return {"ok": False, "error": "job_already_terminal"}
            controls = self.state / "controls"; controls.mkdir(parents=True, exist_ok=True)
            control = controls / f"{job_id}.json"
            if action == "resume":
                job.status = "running"
                if job.flow_id:
                    flow = EventFlowStore(self.root).load(job.flow_id)
                    if flow.status == "paused":
                        flow.status = "running"
                        EventFlowStore(self.root).save(flow)
                control.unlink(missing_ok=True)
            else:
                temporary = control.with_suffix(".tmp")
                temporary.write_text(json.dumps({"job_id": job_id, "action": action,
                                                  "requested_at": _now()}, ensure_ascii=False), encoding="utf-8")
                os.replace(temporary, control)
                if not job.current_event_id:
                    job.status = "paused" if action == "pause" else "cancelled"
            self._save(job)
            self._append_event("job_control_requested", job, action=action)
        return {"ok": True, "job_id": job_id, "action": action, "status": job.status}


    def submit_acceptance(self, *, request="", channel="local",
                          sender_id="", sender_name="",
                          persona_hint="02"):
        """Test-only entry point: bypass synth_sem, route to acceptance_minimal_chain."""
        from partner.event_fabric.flows import EventFlowController, EventFlowStore
        from partner.event_flows.registry import build_flow_registry
        from partner.event_fabric.catalog import build_catalog
        from partner.index.job_repository import init as _init_jobs
        from partner.application.models import Submission

        catalog = build_catalog()
        registry = build_flow_registry()
        flow_def = registry.get("acceptance_minimal_chain")

        now = _now()
        job_id = "job_acc_" + uuid.uuid4().hex[:12]
        job = JobRecord(
            job_id=job_id,
            project_id="acceptance_test",
            title="Acceptance minimal chain",
            request=request or "Run acceptance_minimal_chain once",
            route="acceptance_minimal_chain",
            flow_type="acceptance_minimal_chain",
            channel=channel,
            sender_id=sender_id,
            sender_name=sender_name,
            persona_hint=persona_hint,
            origin_instance=persona_hint,
            assigned_instance=persona_hint,
            intake_instance_id=persona_hint,
            status="queued",
            created_at=now, updated_at=now,
            intent_contract={"mode": "acceptance"},
        )
        try:
            _init_jobs(self.root).upsert_from_record(
                job.to_dict(), actor="submit_acceptance")
        except Exception as exc:
            return Submission(False, "", "", persona_hint, "rejected",
                              "acceptance_minimal_chain",
                              "DB write failed: " + type(exc).__name__ + ": " + str(exc))
        store = EventFlowStore(self.root)
        controller = EventFlowController(store)
        state = controller.start(
            flow_def, catalog_version=catalog.version,
            builtin_catalog_version=catalog.builtin_version,
            task_id=job_id, project_id="acceptance_test",
            instance_id=persona_hint)
        job.flow_id = state.flow_id
        job.event_catalog_version = catalog.version
        job.ready_event_ids = list(state.ready_node_ids)
        _init_jobs(self.root).upsert_from_record(
            job.to_dict(), actor="submit_acceptance.flow")
        self._save(job)
        return Submission(True, job_id, "acceptance_test", persona_hint,
                          job.status, "acceptance_minimal_chain",
                          "submitted to acceptance_minimal_chain", "")


    def projects(self) -> list[dict[str, Any]]:
        self.refresh_jobs()
        jobs = self.list_jobs(limit=1000)
        result = []
        for instance_id, (project_id, title) in PROJECTS.items():
            own = [job for job in jobs if job.get("project_id") == project_id]
            active = next((job for job in own if job.get("status") in {"queued", "dispatched", "running"}), None)
            result.append({
                "project_id": project_id,
                "title": title,
                "specialist": instance_id,
                "status": (active or (own[0] if own else {})).get("status", "ready"),
                "active_job_id": (active or {}).get("job_id", ""),
                "job_count": len(own),
            })
        return result

    def refresh_jobs(self) -> list[str]:
        """Project existing Event tasks back onto application jobs.

        Task/Receipt data remains authoritative.  The application record is a
        navigation index only and never turns a missing task into success.
        """
        changed: list[str] = []
        with self._locked():
            for raw in self.list_jobs(limit=1000):
                if raw.get("status") not in {"dispatched", "running"}:
                    continue
                job_id = str(raw.get("job_id") or "")
                flow_id = str(raw.get("flow_id") or "")
                if flow_id:
                    try:
                        flow = EventFlowStore(self.root).load(flow_id)
                    except (OSError, TypeError, ValueError):
                        flow = None
                    if flow is not None:
                        mapped = flow.status if flow.status in {"completed", "failed", "cancelled"} else "running"
                        if raw.get('suspended_flows'):
                            mapped = 'running'  # The owning worker must first resume the parent.
                        if mapped != raw.get("status"):
                            job = JobRecord(**{key: value for key, value in raw.items()
                                               if key in JobRecord.__dataclass_fields__})
                            job.status = mapped
                            job.current_event_id = flow.current_event_id
                            job.ready_event_ids = list(flow.ready_node_ids)
                            job.completed_event_ids = list(flow.completed_node_ids)
                            if mapped == "failed":
                                job.error = "event_flow_failed:" + ",".join(flow.failed_node_ids)
                            elif mapped == "running" and raw.get('suspended_flows'):
                                job.error = ""
                            self._save(job)
                            self._append_event("event_flow_status_projected", job, flow_id=flow_id)
                            changed.append(job_id)
                        continue
                from partner.social_video.integration import job_outcome as social_job_outcome
                social_outcome = social_job_outcome(self.root, str(raw.get('request') or ''))
                if social_outcome:
                    job = JobRecord(**{k: v for k, v in raw.items() if k in JobRecord.__dataclass_fields__})
                    job.status, job.error = social_outcome['status'], social_outcome['error']
                    self._save(job)
                    self._append_event('social_workflow_terminal', job)
                    changed.append(job_id)
                    continue
                instance = str(raw.get("assigned_instance") or "")
                tasks = self.root / "instances" / instance / "state" / "tasks"
                matched: dict[str, Any] | None = None
                matched_tasks: list[dict[str, Any]] = []
                if tasks.exists():
                    task_paths = sorted(tasks.glob("*/task_instance.json"),
                                        key=lambda path: path.stat().st_mtime, reverse=True)
                    for path in task_paths:
                        try:
                            value = json.loads(path.read_text(encoding="utf-8"))
                        except (OSError, ValueError, TypeError):
                            continue
                        metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
                        haystack = " ".join((str(value.get("user_message") or ""),
                                              str(value.get("root_user_request") or ""),
                                              str(metadata.get("inbox_message_id") or ""),
                                              str(metadata.get("application_job_id") or "")))
                        request_fingerprint = re.sub(
                            r"\s+", " ", str(raw.get("request") or "").strip()
                        )[:120]
                        normalized_haystack = re.sub(r"\s+", " ", haystack)
                        # Recovery may redrive the exact bounded request after
                        # stripping transport markers.  The durable original
                        # request is then the only remaining correlation key.
                        exact_redrive = bool(
                            request_fingerprint
                            and "[application_bounded=true]" in haystack
                            and request_fingerprint in normalized_haystack
                        )
                        if (job_id in haystack
                                or str(raw.get("message_id") or "") in haystack
                                or exact_redrive):
                            matched_tasks.append(value)
                if matched_tasks:
                    # Restarts can touch an orphaned Task after a later,
                    # successfully redriven Task has already settled.  File
                    # mtime is therefore not terminal authority.  Prefer the
                    # highest Receipt iteration, then a verified terminal,
                    # and use timestamps only as a final tie-breaker.
                    def terminal_rank(value: Mapping[str, Any]) -> tuple[int, int, str]:
                        metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
                        governance = metadata.get("manual_iteration_governance") or {}
                        receipt = governance.get("receipt") or {}
                        dimensions = governance.get("completion_dimensions") or {}
                        try:
                            iteration = int(receipt.get("iteration") or -1)
                        except (TypeError, ValueError):
                            iteration = -1
                        verified = int(bool(
                            dimensions.get("execution") == "succeeded"
                            and dimensions.get("verification") == "accepted"
                        ))
                        timestamp = str(value.get("updated_at") or value.get("created_at") or "")
                        return iteration, verified, timestamp

                    matched_tasks.sort(key=terminal_rank, reverse=True)
                    matched = matched_tasks[0]
                if not matched:
                    continue
                task_status = str(matched.get("completion_status") or "").lower()
                mapped = ({"done": "completed", "completed": "completed", "success": "completed",
                           "failed": "failed", "cancelled": "cancelled"}
                          .get(task_status, "running"))
                matched_metadata = (
                    matched.get("metadata")
                    if isinstance(matched.get("metadata"), dict) else {}
                )
                # The batch harness writes a preliminary ``done`` checkpoint
                # before Receipt creation, evidence archival and final truth
                # dimensions.  A modern Application Job is not terminal at
                # that checkpoint.  Sending there produces a generic message
                # without the PDF, then makes the real terminal invisible.
                if (mapped == "completed"
                        and str(matched_metadata.get("application_job_id") or "") == job_id):
                    settled = matched_metadata.get("manual_iteration_governance") or {}
                    receipt = settled.get("receipt") or {}
                    dimensions = settled.get("completion_dimensions") or {}
                    terminal_ready = bool(
                        settled.get("status")
                        and receipt.get("receipt_id")
                        and dimensions.get("execution")
                        and dimensions.get("verification")
                    )
                    if not terminal_ready:
                        mapped = "running"
                # A bounded application Job can span project → external
                # learning/self-evolution → resumed project. Intermediate
                # Task terminals are milestones, not the Job terminal.
                if mapped in {"completed", "failed"}:
                    try:
                        from partner.governance.instance_native import load_state
                        native = load_state(self.root, instance)
                        task_id = str(matched.get("task_id") or "")
                        matched_governance = (
                            matched_metadata.get("manual_iteration_governance") or {}
                        )
                        restart_orphan_terminal = bool(
                            mapped == "failed"
                            and matched_governance.get("status")
                            == "runtime_restart_orphaned"
                        )
                        # The Application projector and native terminal
                        # consumer are independent loops.  Never notify from a
                        # Task terminal until the native owner has consumed
                        # that exact task; otherwise a learning continuation
                        # can be decided milliseconds after a false "final"
                        # message was already queued.
                        # A redriven bounded Job can finish after a runtime
                        # restart without being written into ``last_task_id``.
                        # Once the native owner is explicitly WAITING, has no
                        # pending message, and still owns this Job, governance
                        # is authoritative enough to close it.  Keeping the
                        # older unconditional equality check stranded a real
                        # completed report in ``running`` forever.
                        owner_settled = bool(
                            native.phase in {"WAITING", "BLOCKED"}
                            and not native.pending_message_id
                            and native.active_application_job_id == job_id
                            and (native.phase == "WAITING"
                                 or "bounded application job completed" in native.reason
                                 # A supervisor restart can replace the
                                 # reason after the Task already wrote a full
                                 # accepted Receipt.  BLOCKED + no pending
                                 # message is then a settled owner, not an
                                 # intermediate continuation.
                                 or (
                                     mapped == "completed"
                                     and matched_governance.get("status")
                                     and (matched_governance.get("receipt") or {}).get("receipt_id")
                                     and (matched_governance.get("completion_dimensions") or {}).get("execution")
                                     == "succeeded"
                                     and (matched_governance.get("completion_dimensions") or {}).get("verification")
                                     == "accepted"
                                 ))
                        )
                        if (str(matched_metadata.get("application_job_id") or "") == job_id
                                and native.last_task_id != task_id
                                and not owner_settled
                                and not restart_orphan_terminal):
                            mapped = "running"
                        elif (not restart_orphan_terminal
                                and native.active_application_job_id == job_id
                                and native.phase in {
                                    "LEARNING_TRIGGERED", "LEARNING_DISPATCHED",
                                    "EXTERNAL_LEARNING_DISPATCHED", "RESUME_PROJECT",
                                    "PROJECT_DISPATCHED", "ADVANCE_PROJECT",
                                }):
                            mapped = "running"
                    except Exception:
                        pass
                if mapped == raw.get("status"):
                    continue
                job = JobRecord(**{key: value for key, value in raw.items()
                                   if key in JobRecord.__dataclass_fields__})
                job.status = mapped
                if mapped == "failed":
                    governance = ((matched.get("metadata") or {}).get("manual_iteration_governance") or {})
                    job.error = str(governance.get("error") or "event_task_failed")
                self._save(job)
                self._append_event("job_status_projected", job,
                                   task_id=str(matched.get("task_id") or ""),
                                   task_status=task_status)
                changed.append(job.job_id)
                if mapped in {"completed", "failed", "cancelled"}:
                    terminal = self.fabric.create(
                        "project.job_terminal", "project", root_event_id=job.root_event_id,
                        correlation_id=job.job_id, project_id=job.project_id, job_id=job.job_id,
                        instance_id=job.assigned_instance, channel=job.channel,
                        payload={"task_id": str(matched.get("task_id") or "")},
                    )
                    governance = ((matched.get("metadata") or {}).get("manual_iteration_governance") or {})
                    summary_text = self._governance_summary(governance, matched)
                    files = self._governance_artifacts(governance, matched)
                    completion = dict(governance.get("completion_dimensions") or {})
                    self.fabric.complete(terminal, EventSummary(
                        event_id=terminal.event_id,
                        status="completed" if mapped == "completed" else ("cancelled" if mapped == "cancelled" else "failed"),
                        headline=("项目工作已完成" if mapped == "completed" else "项目工作未通过"),
                        outcome=summary_text or job.error or mapped,
                        evidence_refs=[f"task:{matched.get('task_id')}"],
                        artifacts=[{"path": str(path)} for path in files],
                        completion=completion,
                        business_delta=bool(mapped == "completed" and summary_text),
                        notification_kind="milestone" if mapped == "completed" else "blocker",
                        human_message=summary_text,
                    ))
                else:
                    running = self.fabric.create(
                        "project.job_running", "project", root_event_id=job.root_event_id,
                        correlation_id=job.job_id, project_id=job.project_id, job_id=job.job_id,
                        instance_id=job.assigned_instance, channel=job.channel,
                        payload={"task_id": str(matched.get("task_id") or "")},
                    )
                    self.fabric.complete(running, EventSummary(
                        event_id=running.event_id, status="completed", headline="项目工作已开始",
                        outcome="真实 Task 已进入执行状态", evidence_refs=[f"task:{matched.get('task_id')}"],
                        notification_kind="routine",
                    ))
                # Every QQ application job returns through the accepting Bot,
                # including same-specialist work. Native application rounds
                # deliberately keep their step stream local, so restricting
                # this to cross-specialist jobs made 02 appear to disappear
                # after the initial queue acknowledgement.
                if (mapped in {"completed", "failed", "cancelled"}
                        and job.channel == "qq" and job.origin_instance):
                    self._queue_origin_notification(
                        job, matched,
                        sorted(matched_tasks, key=terminal_rank),
                    )
        return changed

    def _queue_origin_notification(
        self, job: JobRecord, task: Mapping[str, Any],
        journey_tasks: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        """Return one evidence-bound Job narrative through the accepting Bot.

        Event handlers may emit machine summaries, but the user owns a Job, not
        an Event registry.  Build the terminal copy from the whole Job journey
        so project work, external learning and self-evolution do not appear as
        unrelated or contradictory messages.
        """
        directory = self.state / "outbound" / job.origin_instance
        directory.mkdir(parents=True, exist_ok=True)
        governance = ((task.get("metadata") or {}).get("manual_iteration_governance") or {})
        summary = self._governance_summary(governance, task)
        files = self._governance_artifacts(governance, task)
        pdfs = [str(path) for path in files
                if str(path).lower().endswith(".pdf") and Path(str(path)).is_file()]
        from .narrative import terminal_message

        content = terminal_message(
            job=job.to_dict(), task=task, files=files, summary=summary,
            tasks=journey_tasks,
        )
        payload = {
            "schema_version": 1,
            "job_id": job.job_id,
            "to_user": job.sender_id,
            "content": content,
            "pdf_artifacts": pdfs[:1],
            "text_delivered": False,
            "created_at": _now(),
            "narrative_version": 2,
            "journey_task_ids": [str(row.get("task_id") or "") for row in journey_tasks],
        }
        target = directory / f"{job.job_id}.json"
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    @staticmethod
    def _governance_artifacts(
        governance: Mapping[str, Any], task: Mapping[str, Any]
    ) -> list[str]:
        """Collect terminal artifacts without letting bookkeeping files hide reports.

        Governance ``files`` normally contains the receipt and project-state files,
        while the user-facing PDF lives in the immutable evidence archive.  An
        ``or`` fallback therefore silently discarded the PDF whenever ``files``
        was non-empty.  Merge every authoritative source and preserve order.
        """
        groups = (
            task.get("completed_files") or [],
            governance.get("files") or [],
            (governance.get("evidence_archive") or {}).get("artifacts") or [],
            (governance.get("receipt") or {}).get("artifacts") or [],
        )
        result: list[str] = []
        seen: set[str] = set()
        for group in groups:
            for raw in group if isinstance(group, (list, tuple)) else []:
                value = str(raw or "").strip()
                if value and value not in seen:
                    seen.add(value)
                    result.append(value)
        return result

    @staticmethod
    def _governance_summary(
        governance: Mapping[str, Any], task: Mapping[str, Any]
    ) -> str:
        summary = str(governance.get("summary") or task.get("result_summary") or "").strip()
        if summary:
            return summary
        findings = (governance.get("receipt") or {}).get("findings") or []
        if isinstance(findings, list):
            for finding in reversed(findings):
                value = str(finding or "").strip()
                if value:
                    return value
        return ""

    def _enqueue_outbound_text(self, *, job_id: str, sender_id: str,
                                content: str, persona_hint: str = "",
                                project_id: str = "") -> None:
        """Write a QQ outbound file so the instance notification_poller
        delivers `content` to `sender_id` over QQ. Reuses the schema
        delivery.py / qq_bridge already handle.
        """
        if not sender_id or not content:
            return
        try:
            target_dir = Path(self.root) / "state/application/outbound" / (persona_hint or "")
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / f"{job_id}.json"
            payload = {
                "schema_version": 2,
                "job_id": job_id,
                "to_user": sender_id,
                "content": content,
                "image_artifacts": [],
                "pdf_artifacts": [],
                "text_delivered": False,
                "delivery_state": "queued",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False),
                                encoding="utf-8")
            os.replace(temporary, target)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning(
                "[submit] outbound enqueue failed for %s: %s", job_id, exc)




    def submit(
        self,
        text: str,
        *,
        channel: str,
        sender_id: str,
        sender_name: str = "用户",
        persona_hint: str = "",
        project_id: str = "",
        attachments: Sequence[str | os.PathLike | Mapping[str, object]] = (),
        report_policy: str | None = None,
        execution_constraints: Mapping[str, object] | None = None,
        mode: str = "",
        scope: str = "",
        preallocated_job_id: str = "",
        intent_contract: Mapping | None = None,
    ) -> Submission:
        clean = str(text or "").replace("\x00", "").strip()
        incoming_constraints = dict(execution_constraints or {})
        # A user may request a duration from QQ/Web without knowing the API
        # schema. Structured fields remain authoritative when both are given.
        inferred_duration = _duration_constraints_from_text(clean)
        incoming_constraints = {**inferred_duration, **incoming_constraints}
        # Two-layer engine: progress spam is avoided by the publish_gate LLM
        # rewrite + notify decision inside delivery.py, NOT by suppressing the
        # final delivery.  (2026-10-22) 用户任务必须投递最终交付（总结/PDF）：
        # 此前默认 suppress=True 导致内层不投、外层 monitor 又只在有问题时投，
        # 用户 QQ 永远收不到运行结果。普通任务默认投递，benchmark/实验等
        # 审计类调用可显式传 suppress_user_delivery=True。
        incoming_constraints.setdefault("suppress_user_delivery", False)
        # Explicit slash syntax is a transport-level flag, not an LLM intent
        # guess.  Web/API callers should prefer mode=benchmark plus the same
        # structured fields.
        if clean.startswith("/benchmark"):
            first = clean.splitlines()[0].split()
            # A benchmark can either be the whole Job (legacy/standalone) or
            # an auditable child of the real project cycle.  The latter is
            # selected explicitly so the marker cannot silently discard
            # project iteration, learning, reporting and Partner evolution.
            mode = ("project_iteration" if incoming_constraints.get("benchmark_embedded")
                    else "benchmark")
            if len(first) > 1 and not incoming_constraints.get("benchmark_protocol_id"):
                incoming_constraints["benchmark_protocol_id"] = first[1].strip()
        if not clean and not attachments:
            return Submission(False, "", "", "", "rejected", "enqueue_work", "消息为空")

        # ---------------------------------------------------------------
        # 1. Intent flow: observe -> counter_read -> synthesize (LLM-driven).
        #    No regex / no hardcoded route / no hardcoded project_id.
        # ---------------------------------------------------------------
        from partner.events.interaction import (
            intent_observe, intent_counter_read, intent_synthesize,
            direct_answer as direct_answer_event,
        )
        from partner.projects.dynamic_project_registry import DynamicProjectRegistry
        from partner.runtime.status_context import runtime_status

        method_arm = str(incoming_constraints.get("method_arm")
                          or incoming_constraints.get("benchmark_method_arm")
                          or "")
        ablation_drop = str(incoming_constraints.get("ablation_drop") or "")
        conversation_project = ""
        if not project_id and persona_hint and sender_id:
            try:
                from partner.projects.session_context import SessionContext
                conversation_project = (SessionContext(self.root).lookup(
                    f"{channel}:{persona_hint}:{sender_id}") or "")
            except Exception:
                conversation_project = ""
        intent_params_base = {
            "request": clean,
            "attachments": list(attachments),
            "project_id": project_id or conversation_project or persona_hint or "",
            "available_projects": self._list_available_projects(persona_hint),
            "mode": mode,
            "scope": scope,
            "method_arm": method_arm,
            "ablation_drop": ablation_drop,
        }

        ctx_for_llm = _intent_ctx(self.root, persona_hint, project_id, channel, sender_id)
        # Message intake has one shared wall-clock budget across all intent
        # passes.  Without this, three passes could each consume two 180-second
        # provider timeouts before an explicit project request was even queued.
        import time as _time
        ctx_for_llm.event_deadline = _time.monotonic() + 150  # 增加到 150 秒，给三个 intent 调用足够时间
        benchmark_requested = mode == "benchmark" or bool(
            incoming_constraints.get('benchmark_embedded'))
        if intent_contract is not None:
            # -----------------------------------------------------------
            # 1b. Fast path: the message thread already classified the
            # request with one flash call and supplies the intent contract.
            # Skip the three LLM intent passes so the QQ event loop is
            # never blocked waiting on model calls.
            # -----------------------------------------------------------
            explicit = dict(intent_contract)
            explicit.setdefault("route", "project_iteration")
            explicit.setdefault("dispatch_target", project_id or persona_hint or "project_iteration")
            explicit.setdefault("warm_reply", "收到，正在处理。")
            explicit.setdefault("goal", [clean[:500]])
            explicit.setdefault("constraints", [])
            explicit.setdefault("success_criteria", ["依据原始请求产生真实执行、证据、结算与交付终态"])
            explicit.setdefault("workstream_type", "project_research")
            explicit.setdefault("report_policy", report_policy or "milestone")
            observe_out = {"ok": True, "status": "completed", "model_calls": 0,
                           "semantic_output": explicit}
            counter_out = {"ok": True, "status": "completed", "model_calls": 0,
                           "semantic_output": explicit}
            synth_out = {"ok": True, "status": "completed", "model_calls": 0,
                         "semantic_output": explicit}
        elif benchmark_requested:
            # A structured benchmark marker already freezes the route and
            # protocol. Running three open-ended intent calls here adds cost
            # and makes an explicit experiment depend on an unrelated model
            # availability check. Domain reasoning remains inside the isolated
            # benchmark_subject child and still fails closed when unavailable.
            dispatch = project_id or persona_hint or "benchmark"
            explicit = {
                "route": "project_iteration", "dispatch_target": dispatch,
                "warm_reply": "已接收结构化基准实验，正在按冻结协议运行。",
                "payload": {}, "reason": "structured_benchmark_contract",
            }
            observe_out = {"ok": True, "status": "completed", "model_calls": 0,
                           "semantic_output": explicit}
            counter_out = {"ok": True, "status": "completed", "model_calls": 0,
                           "semantic_output": explicit}
            synth_out = {"ok": True, "status": "completed", "model_calls": 0,
                         "semantic_output": explicit}
        else:
            observe_out = counter_out = synth_out = None
            try:
                # Each intent pass gets its own wall-clock budget.  A slow
                # observe/counter_read must not eat the synthesize budget and
                # turn an explicit project request into a rejected submission.
                ctx_for_llm.event_deadline = _time.monotonic() + 150
                observe_out = intent_observe(ctx_for_llm, dict(intent_params_base))
                ctx_for_llm.event_deadline = _time.monotonic() + 150
                counter_out = intent_counter_read(ctx_for_llm, {
                    **intent_params_base,
                    "upstream": {"understand_1": observe_out},
                })
                synth_params = {
                    **intent_params_base,
                    "upstream": {"understand_1": observe_out, "understand_2": counter_out},
                }
                ctx_for_llm.event_deadline = _time.monotonic() + 150
                synth_out = intent_synthesize(ctx_for_llm, synth_params)
            except Exception as exc:  # noqa: BLE001
                # Explicit project/mode requests remain executable when the
                # enrichment model is temporarily unavailable.  Freeze a
                # conservative contract from transport-authoritative fields;
                # never guess a project or silently turn a vague message into
                # work.  The degradation is preserved for run audit/reporting.
                explicit_dispatch = project_id or conversation_project or (
                    "partner_" + mode if mode in {"self_improvement", "learning_improvement"} else "")
                # intent_observe already confirmed an explicit project route:
                # keep the request executable from its conservative contract
                # instead of rejecting a clear task because the enrichment
                # (synthesize) call was slow or unavailable.
                if not explicit_dispatch and observe_out:
                    obs_sem = (observe_out or {}).get("semantic_output") or {}
                    if str(obs_sem.get("route") or "") == "project_iteration":
                        obs_target = str(obs_sem.get("dispatch_target") or "").strip()
                        if obs_target and obs_target != "direct_answer":
                            explicit_dispatch = obs_target
                            _intent_fallback_via_observe = True
                if not explicit_dispatch:
                    return Submission(False, "", "", persona_hint, "rejected", "enqueue_work",
                                      f"意图审议失败：{type(exc).__name__}: {exc}")
                fallback = {
                    "route": "project_iteration",
                    "dispatch_target": explicit_dispatch,
                    "warm_reply": "已收到明确项目任务；意图模型暂不可用，已按原始消息和结构化约束保守启动。",
                    "payload": {"mode": mode} if mode else {},
                    "reason": "explicit_transport_contract_with_intent_model_degraded",
                    "goal": [clean[:2000]],
                    "constraints": ["保留原始请求与结构化执行约束，不扩张授权"],
                    "success_criteria": ["依据原始请求产生真实执行、证据、结算与交付终态"],
                    "knowledge_gaps": [],
                    "workstream_type": ("active_learning" if mode == "learning_improvement" else
                                        "self_improvement" if mode == "self_improvement" else
                                        "project_research"),
                    "intent_degraded": True,
                    "intent_error": f"{type(exc).__name__}: {exc}"[:600],
                    "intent_fallback_source": ("observe-confirmed project route + original request + validated constraints"
                                               if explicit_dispatch and (locals().get("_intent_fallback_via_observe"))
                                               else "explicit project_id/mode + original request + validated constraints"),
                }
                observe_out = observe_out if (observe_out or {}).get("status") == "completed" else {
                    "ok": False, "status": "degraded", "model_calls": 0,
                    "semantic_output": fallback}
                counter_out = counter_out if (counter_out or {}).get("status") == "completed" else {
                    "ok": False, "status": "degraded", "model_calls": 0,
                    "semantic_output": fallback}
                synth_out = {"ok": True, "status": "completed", "model_calls": 0,
                             "semantic_output": fallback}

        synth_sem = (synth_out or {}).get("semantic_output") or {}
        route = str(synth_sem.get("route") or "").strip()
        dispatch_target = str(synth_sem.get("dispatch_target") or "").strip()
        warm_reply = str(synth_sem.get("warm_reply") or "").strip()
        payload = dict(synth_sem.get("payload") or {})
        # Surface improvement mode from payload so downstream routing picks
        # the dedicated partner dispatch target.
        explicit_mode = str(payload.get("mode") or "").strip()
        if explicit_mode in {"self_improvement", "learning_improvement"}:
            dispatch_target = "partner_" + explicit_mode
        # Improvement modes are explicit operator intents, not subject to the
        # LLM's direct_answer heuristic.  Force the bounded project path so the
        # dedicated improvement flow is always selected.
        if mode in {"self_improvement", "learning_improvement"}:
            route = "project_iteration"
            dispatch_target = "partner_" + mode
        if mode == "project_iteration":
            route = "project_iteration"
            instance_project = (PROJECTS.get(persona_hint) or (persona_hint, ""))[0]
            dispatch_target = (project_id or
                               (dispatch_target if dispatch_target not in {"", "direct_answer"} else "") or
                               instance_project or "project_iteration")
        benchmark_requested = mode == "benchmark" or bool(
            incoming_constraints.get('benchmark_embedded'))
        if benchmark_requested:
            route = "project_iteration"
            dispatch_target = project_id or dispatch_target or persona_hint or "benchmark"

        if route not in {"direct_answer", "project_iteration"}:
            return Submission(False, "", "", persona_hint, "rejected", "enqueue_work",
                              f"意图审议未给出有效 route：{route!r}")

        # 路由兜底（修复③）：含执行型意图的消息绝不允许落到 direct_answer 同步
        # 快速路径——01 复盘实锤：任务"调研文献"被切到 direct_answer flow，LLM 在
        # 未执行前直接引用历史 job 结论回答"做不了"。纯问答/进展查询除外。
        # v8 修复：workstream_type 在 1130 行被引用时尚未从 intent_contract 赋值
        # （该变量 1329 行才定义），direct_answer 路径触发 UnboundLocalError 崩溃
        # （测试 test_project_classifier 两个用例实证）。改用 synth_sem/payload 的
        # 流类型字段，未标记执行型流时再走执行型意图正则兜底。
        _ws_type = str(synth_sem.get('workstream_type') or payload.get('workstream_type') or '')
        if route == "direct_answer":
            _exe = re.search(
                r"调研|文献|论文|讲解|分析|看看|查看|了解|改进|修复|运行|执行|扫描|检查|总结|报告|学习|研究|阅读|设计|开发|编写|部署|测试",
                clean or "", re.I | re.S)
            _pure_status = re.fullmatch(
                r"\s*(?:现在|目前|当前|之前)?\s*(?:怎么样|咋样|情况|状态|进展|完成|好了|吗|什么|是谁|是什么|在哪|多少|为什么|怎么|行不行|可以吗|好不好)\s*[？?]?\s*",
                clean or "", re.I | re.S)
            if _exe and not _pure_status:
                route = "project_iteration"
                dispatch_target = (project_id or
                                   (dispatch_target if dispatch_target not in {"", "direct_answer"} else "") or
                                   persona_hint or "project_iteration")

        # ---------------------------------------------------------------
        # 2a. direct_answer: synchronously run direct_answer event, return text.
        # ---------------------------------------------------------------
        if route == "direct_answer":
            try:
                ans_out = direct_answer_event(ctx_for_llm, {
                    "request": clean,
                    "project_id": dispatch_target or persona_hint or "",
                    "intent_contract": synth_sem,
                })
                answer_text = str((ans_out or {}).get("answer") or warm_reply or
                                  "已收到你的问题，但当前没有可回复的具体内容。").strip()
                if channel == "qq" and sender_id:
                    self._enqueue_outbound_text(
                        job_id=f"da-{uuid.uuid4().hex[:16]}",
                        sender_id=sender_id, content=answer_text,
                        persona_hint=persona_hint or "",
                        project_id=dispatch_target or persona_hint or "",
                    )
                return Submission(True, "", conversation_project or dispatch_target or persona_hint or "",
                                  persona_hint, "completed", "direct_answer",
                                  answer_text, "")
            except Exception as exc:  # noqa: BLE001
                fallback_text = warm_reply or f"已收到；详细回复生成失败：{exc}"
                if channel == "qq" and sender_id:
                    self._enqueue_outbound_text(
                        job_id=f"da-{uuid.uuid4().hex[:16]}",
                        sender_id=sender_id, content=fallback_text,
                        persona_hint=persona_hint or "",
                        project_id=persona_hint or "",
                    )
                return Submission(True, "", "", persona_hint, "completed", "direct_answer",
                                  fallback_text, "")

        # ---------------------------------------------------------------
        # 2b. project_iteration: prepare run state, enqueue flow.
        # ---------------------------------------------------------------
        if not dispatch_target:
            dispatch_target = project_id or persona_hint or "project_iteration"

        # When dispatch points at social/video, materialise runs/<id>/owner.json
        # so downstream stages can verify ownership via trusted_request.
        if dispatch_target in {"browser_video_learning", "xhs_authoring"}:
            from partner.social_video.integration import ensure_edge
            import uuid as _uuid
            run_id = (('xhs-' if dispatch_target == 'xhs_authoring' else 'video-')
                      + _uuid.uuid4().hex[:12])
            from partner.social_video.integration import data_root, digest as _digest, write_json as _write_json
            base = data_root(self.root)
            run_dir = base / 'runs' / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            owner = _digest({'channel': channel, 'sender': sender_id, 'instance': persona_hint})
            params = {'run_id': run_id}
            url = str(payload.get('url') or '').strip()
            topic = str(payload.get('topic') or '').strip()
            media = payload.get('media') or []
            if dispatch_target == 'browser_video_learning':
                if not url:
                    return Submission(False, "", "", persona_hint, "rejected", "enqueue_work",
                                      "video 派发目标需要 url 字段")
                params['url'] = url
            else:
                params['topic'] = topic or clean
                params['media'] = [str(m) for m in media] if isinstance(media, list) else []
            _write_json(run_dir / 'owner.json',
                        {'owner': owner, 'event': dispatch_target, 'params': params})
            # Attach dispatch info so the flow worker threads run_id into stage params.
            intent_params_base['run_id'] = run_id
            intent_params_base['dispatch_event'] = dispatch_target

        job_id = preallocated_job_id if preallocated_job_id else f"job_{uuid.uuid4().hex[:16]}"
        assigned = persona_hint or ""
        intent_contract = dict(synth_sem) if synth_sem else {}
        intent_contract['original_request'] = clean
        intent_contract['mode'] = mode
        intent_contract['scope'] = scope
        intent_contract['dispatch_target'] = dispatch_target
        # New three-pass intent synthesis always emits a workstream.  Keep an
        # empty value for legacy/programmatic callers that supply the old
        # contract so already-pinned API expectations retain project_cycle.
        intent_contract['workstream_type'] = str(
            synth_sem.get('workstream_type') or '')
        intent_contract['warm_reply'] = warm_reply
        # Development rollout is scoped to explicitly configured instances.
        # This only changes a new project request; it never schedules work itself.
        cycle_policy = self._application_config().get('bounded_evolution_cycle') or {}
        # The intent Event may extract only user-explicit round bounds.  The
        # configured rollout supplies defaults, while structured API fields
        # remain authoritative.  Keeping this precedence prevents a default
        # two-round rollout from overriding an explicit "one run, then stop".
        synthesized_constraints = synth_sem.get('execution_constraints')
        if not isinstance(synthesized_constraints, Mapping):
            synthesized_constraints = {}
        synthesized_constraints = {
            key: value for key, value in synthesized_constraints.items()
            if key in {'max_rounds', 'run_duration_seconds', 'run_until_epoch',
                       'continuation_mode', 'finalization_reserve_seconds'}
            and value is not None
        }
        explicit_round_budget = ('max_rounds' in incoming_constraints
                                 or 'max_rounds' in synthesized_constraints)
        explicit_deadline_budget = any(
            key in incoming_constraints or key in synthesized_constraints
            for key in ('run_duration_seconds', 'run_until_epoch'))
        constraint_input = dict(synthesized_constraints)
        # research_explain (summary/research/explain/recommend tasks) must
        # never be pulled into the multi-round project cycle or self-evolution:
        # it is a bounded, single-pass knowledge-explanation task.
        _explain_only = str(synth_sem.get('workstream_type') or '') == 'research_explain'
        if (persona_hint in cycle_policy.get('instances', [])
                and dispatch_target not in {'browser_video_learning', 'xhs_authoring', 'direct_answer'}
                and not _explain_only
                and str(synth_sem.get('workstream_type') or '') == 'self_improvement'):
            defaults = {'evolution_cycle': True,
                        'evolution_apply': cycle_policy.get('apply') is True,
                        'action_seconds': cycle_policy.get('action_seconds', 300)}
            if not explicit_deadline_budget:
                defaults['max_rounds'] = 2
            constraint_input = {**defaults, **constraint_input, **incoming_constraints}
        else:
            constraint_input = {**constraint_input, **incoming_constraints}
        if _explain_only:
            # Single-pass guarantee: an explain task never carries the cycle
            # markers that would make downstream Events plan a continuation.
            constraint_input = {k: v for k, v in constraint_input.items()
                                if k not in {'evolution_cycle', 'evolution_apply',
                                             'max_rounds', 'continuation_mode'}}
        intent_contract['execution_constraints'] = (
            dict(validate_constraints(constraint_input))
            if constraint_input else {}
        )
        # Disabling the self-evolution cycle necessarily disables production
        # application.  Keep one normalized contract so downstream Events do
        # not see the contradictory pair cycle=false/apply=true.
        if intent_contract['execution_constraints'].get('evolution_cycle') is False:
            intent_contract['execution_constraints']['evolution_apply'] = False
        # A transport/API supplied policy is authoritative.  When the caller
        # omitted it, honour an explicit policy extracted from the user's
        # request (for example “不生成 PDF”), then fall back to milestone.
        effective_report_policy = str(
            report_policy if report_policy is not None
            else synth_sem.get('report_policy') or 'milestone'
        )
        if project_id:
            intent_contract['explicit_project_id'] = project_id
        benchmark_run_id = ""
        benchmark_protocol_id = ""
        checkpoint_policy_ref = ""
        benchmark_requested = mode == "benchmark" or bool(
            intent_contract['execution_constraints'].get('benchmark_embedded'))
        if benchmark_requested:
            benchmark_protocol_id = str(
                intent_contract['execution_constraints'].get('benchmark_protocol_id') or "")
            if not benchmark_protocol_id:
                return Submission(False, "", "", persona_hint, "rejected", "benchmark_experiment",
                                  "Benchmark 运行缺少 benchmark_protocol_id", "")
            benchmark_run_id = f"bench_{uuid.uuid4().hex[:16]}"
            checkpoint_policy_ref = str(
                intent_contract['execution_constraints'].get('checkpoint_policy') or "protocol")
            intent_contract['benchmark'] = {
                'run_id': benchmark_run_id,
                'run_mode': ('embedded' if intent_contract['execution_constraints'].get(
                    'benchmark_embedded') else 'benchmark'),
                'protocol_id': benchmark_protocol_id,
                'protocol_version': str(intent_contract['execution_constraints'].get(
                    'benchmark_protocol_version') or ''),
                'inputs': dict(intent_contract['execution_constraints'].get('benchmark_inputs') or {}),
                'guardrail_results': dict(intent_contract['execution_constraints'].get(
                    'benchmark_guardrail_results') or {}),
                'allow_external_judges': bool(intent_contract['execution_constraints'].get(
                    'benchmark_allow_external_judges')),
                'checkpoint_policy_ref': checkpoint_policy_ref,
            }

        # Decide flow name based on dispatch_target.
        # Improvement modes take precedence over project routing when explicitly set.
        mode = intent_contract.get('mode') or ''
        scope = intent_contract.get('scope') or ''
        user_urls = [u for u in re.findall(r'https?://[^\s"\'<>()]+', clean or '') if u]
        # Explicit local paths in the request ("看一看 /mnt/e/work/projects/tom") are
        # mandatory read targets, same as user links.  Extract them so input_resolve
        # and source_retrieve actually read the folder instead of reporting
        # "unreadable / no permission" for a path that exists.
        user_local_paths = [p for p in re.findall(
            r'(?:/mnt/[A-Za-z]/[^\s"\'<>，。；：、]+|/home/[^\s"\'<>，。；：、]+|/root/[^\s"\'<>，。；：、]+)',
            clean or '')]
        user_local_paths = list(dict.fromkeys(p for p in user_local_paths if p))
        workstream_type = intent_contract.get('workstream_type') or ''
        read_link_request = bool(user_urls) and (
            mode in {'learning_improvement', 'active_learning'}
            or workstream_type in {'active_learning', 'learning_improvement'})
        if mode == 'benchmark':
            flow_name = ('v4_benchmark_suite'
                         if benchmark_protocol_id == 'v4_longitudinal_closed_loop_v1'
                         else 'v5_research_study'
                         if benchmark_protocol_id == 'v5_open_generalization_study_v1'
                         else 'benchmark_experiment')
        elif read_link_request:
            flow_name = 'content_read_reply'
        elif (re.search(r'项目数据根|results/[A-Za-z0-9_./-]+|读取.{0,20}\.csv|读取.{0,20}CSV'
                        r'|计算.{0,30}(MAE|RMSE|指标|误差|对照表)', clean or '', re.I)
              and not re.search(r'讲一讲|解释一下|是什么意思|科普|介绍.{0,6}(概念|原理)|'
                                r'怎么理解|举.{0,4}例子|教学', clean or '', re.I)):
            # (2026-10-29 SPEED_8c 实证) 本地数据计算任务确定性路由：用户明确点名
            # 项目数据文件（results/...csv）并要求计算指标（MAE/RMSE/误差对照），
            # 属于项目迭代执行，不是讲解/调研。此前这类请求被意图审议 LLM 判成
            # workstream_type=research_explain → 走无 execute 的讲解快路径，
            # 两轮 SPEED_8/8b execute 均空转检索、不读 CSV。显式模式优先
            # （research_explain 由调用方指定时尊重）；否则强制 project_iteration。
            if mode != 'research_explain':
                intent_contract['workstream_type'] = 'project_iteration'
                flow_name = 'project_iteration'
                dispatch_target = (project_id or
                                   (dispatch_target if dispatch_target not in {'', 'direct_answer', 'research_explain'}
                                    else '') or
                                   persona_hint or 'project_iteration')
            else:
                flow_name = 'research_explain'
                dispatch_target = dispatch_target or 'research_explain'
        elif re.search(
                r'主动学习|学习.{0,10}(落地|借鉴|吸收|改进)|读一读.{0,10}(落地|借鉴)'
                r'|学习.{0,8}(论文|文献|项目|文章|开源).{0,10}(落地|借鉴|吸收|改进)',
                clean or ''):
            # v9（问题31 02/03 实证）：确定性学习意图路由。LLM intent synthesis
            # 不稳定——"主动学习 XX 并落地到咱们项目"常被误判为 workstream_type=
            # project_research，从而进入 project_research_cycle（CYCLE，无学习环节）
            # 导致主动学习 required=false 未执行、业务轮 failed。显式学习意图强制走
            # learning_improvement_cycle（自带 source_retrieve→local_read→judge→
            # learning_settlement→transfer_mapping 内建落地的完整闭环）。
            intent_contract['workstream_type'] = 'active_learning'
            intent_contract['execution_constraints'] = intent_contract.get('execution_constraints') or {}
            intent_contract['execution_constraints']['evolution_cycle'] = False
            flow_name = 'learning_improvement_cycle'
            dispatch_target = dispatch_target or 'partner_learning_improvement'
        elif re.search(
                r'调研|文献|论文|最新进展|代表性论文|综述|盘点|前沿|进展',
                clean or '') and not re.search(
                r'学习|读一读|吸收|借鉴|落地|改进|做成|实现|修复|部署',
                clean or ''):
            # v10（2026-10-25 st75 实证）：纯调研/文献类文字任务不应走 27 节点
            # project_iteration 主 flow（execute 无源先跑、execute 内 LLM 自主
            # 搜索不受年份剥离保护、主 flow"零检索"消息与子 flow 检索结果矛盾、
            # PDF 证据被旧 job 污染）。直接走 research_explain 快路径：
            # source_retrieve（新代码年份剥离）→ LLM 总结 → 发消息 →
            # LLM 生成 PDF → 发 PDF。显式学习意图（吸收/借鉴/落地）仍走
            # learning_improvement_cycle。
            # v11（2026-10-25 问题80 遗留1）：显式 mode='project_iteration'
            # （调用方/用户在 Web/QQ/CLI 明确指定推进项目迭代）优先级高于
            # 消息关键词快路径——"继续推进X项目并调研文献"这类混合任务含
            # 调研/文献字样但本质是项目迭代，若走 research_explain 则四性
            # 续轮、execute 落地全部丢失（st82 实证 route=research_explain
            # 只产出讲解不迭代）。
            if mode == 'project_iteration':
                flow_name = 'project_iteration'
                dispatch_target = dispatch_target or 'project_iteration'
            else:
                intent_contract['workstream_type'] = 'research_explain'
                intent_contract['execution_constraints'] = intent_contract.get('execution_constraints') or {}
                intent_contract['execution_constraints']['evolution_cycle'] = False
                flow_name = 'research_explain'
                dispatch_target = dispatch_target or 'research_explain'
        elif (user_urls or user_local_paths) and re.search(
                r'看一看|了解一下|讲解|介绍|调研|在做什么|干什么|是什么|总结一下',
                clean or '') and not re.search(
                r'学习|读一读|吸收|借鉴|采纳|改进|做成|实现',
                clean or ''):
            # Deterministic explain route: the user pointed at concrete sources
            # (URLs or local paths) AND used an explain intent ("看一看/了解
            # 一下/讲解/调研 X 在做什么").  LLM intent synthesis is unstable —
            # the same request flips between research_explain and
            # active_learning between runs — so do not let a probabilistic
            # workstream_type send "看一下这个项目在做什么" into the
            # 25-node learning_improvement_cycle.  An explicit learning intent
            # ("学习/读一读/借鉴…") keeps the learning path.
            flow_name = 'research_explain'
            dispatch_target = dispatch_target or 'research_explain'
            # The flow is deterministic research_explain, so the intent metadata
            # must match it: LLM synthesis may have stamped workstream_type=
            # active_learning + evolution_cycle=True, which would make
            # delivery.send_text reject the final message (evolution-cycle gate)
            # and downstream events read the wrong contract.  Override the
            # contract to what the routing actually decided.
            if not isinstance(intent_contract.get('execution_constraints'), dict):
                intent_contract['execution_constraints'] = {}
            intent_contract['execution_constraints']['evolution_cycle'] = False
            intent_contract['workstream_type'] = 'research_explain'
        elif mode == 'self_improvement':
            flow_name = 'self_improvement_cycle'
            dispatch_target = 'partner_self_improvement'
        elif mode == 'learning_improvement':
            flow_name = 'learning_improvement_cycle'
            dispatch_target = 'partner_learning_improvement'
        elif intent_contract.get('workstream_type') == 'active_learning':
            flow_name = 'learning_improvement_cycle'
        elif intent_contract.get('workstream_type') == 'research_explain':
            # Explain/research/report tasks must never enter the project
            # execution loop: they consume learned content and produce a
            # user-facing explanation + optional PDF, not code/experiment work.
            flow_name = 'research_explain'
            dispatch_target = dispatch_target or 'research_explain'
        elif intent_contract.get('workstream_type') == 'self_improvement':
            flow_name = 'self_improvement_cycle'
        elif intent_contract.get('workstream_type') == 'mixed':
            flow_name = 'meta_cycle'
        elif dispatch_target in {"browser_video_learning", "xhs_authoring"}:
            flow_name = dispatch_target
        elif dispatch_target == "direct_answer":
            flow_name = "direct_answer"
        else:
            flow_name = "project_iteration"

        # An explicit round budget selects the project-cycle orchestrator even
        # when post-run self-evolution is disabled.  These are independent
        # controls: ``max_rounds`` shapes project iteration, while
        # ``evolution_cycle`` decides whether Partner may evolve itself.
        cycle_constraints = intent_contract['execution_constraints']
        if (cycle_constraints.get('evolution_cycle')
                or explicit_round_budget or explicit_deadline_budget
                or cycle_constraints.get('continuation_mode') == 'until_deadline'
                ) and mode in {'', 'project_iteration'}:
            if intent_contract.get('workstream_type') not in {
                    'active_learning', 'self_improvement', 'mixed',
                    'research_explain'}:
                flow_name = ('project_research_cycle'
                             if intent_contract.get('workstream_type') == 'project_research'
                             else 'project_cycle')

        try:
            received = self.fabric.create(
                "interaction.message_received", "interaction", correlation_id=job_id,
                project_id=dispatch_target, job_id=job_id, instance_id=assigned,
                channel=channel, payload={"sender_name": sender_name, "has_attachments": bool(attachments)},
            )
            job = JobRecord(
                job_id=job_id, project_id=dispatch_target,
                title=(clean.splitlines()[0][:80] or dispatch_target or clean[:40]),
                request=clean, route=flow_name, channel=channel,
                sender_id=sender_id, sender_name=sender_name, persona_hint=persona_hint,
                origin_instance=persona_hint if persona_hint in PROJECTS else "",
                assigned_instance=assigned,
                intake_instance_id=persona_hint or "",
                # Report policy is a caller contract.  Intent synthesis may
                # recommend content, but it must never silently suppress a
                # report explicitly requested by Web/QQ/CLI.
                created_at=_now(), updated_at=_now(), report_policy=effective_report_policy,
                attachments=[{"path": str(item.get("path")) if isinstance(item, Mapping) else item}
                             for item in attachments],
                intent_contract_path="",
                intent_contract=intent_contract,
                intent_model_calls=sum(out.get('model_calls', 1) for out in (observe_out, counter_out, synth_out)),
                run_mode=('benchmark' if mode == 'benchmark' else
                          'project_benchmark' if benchmark_requested else 'normal'),
                benchmark_run_id=benchmark_run_id,
                benchmark_protocol_id=benchmark_protocol_id,
                checkpoint_policy_ref=checkpoint_policy_ref,
                evaluation_visibility=('hidden_until_terminal' if benchmark_requested else ''),
            )
            job.root_event_id = received.event_id
            self.fabric.complete(received, EventSummary(
                event_id=received.event_id, status="completed",
                headline="收到用户请求", outcome=clean[:240], notification_kind="routine",
            ))
            event_catalog = build_catalog(workspace=self.root)
            event_catalog.snapshot(self.root / "state/event_catalog" / f"catalog_{event_catalog.version}.json")
            flow_definition = build_flow_registry(workspace=self.root).get(flow_name)
            flow_state = EventFlowController(EventFlowStore(self.root)).start(
                flow_definition, catalog_version=event_catalog.version,
                builtin_catalog_version=event_catalog.builtin_version,
                task_id=job.job_id, project_id=dispatch_target, instance_id=assigned,
                run_context={
                    'runtime_trace_token': f'runtime_trace_{job.job_id}',
                    'run_mode': job.run_mode, 'benchmark_run_id': benchmark_run_id,
                    'benchmark_protocol_id': benchmark_protocol_id,
                    'benchmark_arm_id': '', 'checkpoint_policy_ref': checkpoint_policy_ref,
                    'evaluation_visibility': job.evaluation_visibility,
                    'catalog_version': event_catalog.version,
                } if mode == 'benchmark' else {
                    'runtime_trace_token': f'runtime_trace_{job.job_id}',
                    **({'user_sources': ([{'url': u, 'source_kind': 'user_link'}
                                          for u in user_urls]
                                         + [{'url': p, 'source_kind': 'local_path'}
                                            for p in user_local_paths])}
                       if (user_urls or user_local_paths) else {}),
                    'original_request': clean[:4000],
                },
            )
            flow_state.root_event_id = received.event_id
            # Intake owns the first two visible lifecycle transitions.  Mark
            # the plan here so the worker does not announce the same root plan
            # again; dynamically inserted child Flows still announce theirs.
            flow_state.run_context["lifecycle_plan_announced"] = True
            EventFlowStore(self.root).save(flow_state)
            try:
                from partner.runtime.event_run_log import EventRunLog
                EventRunLog(self.root, job.job_id).intake(
                    message=clean, channel=channel, sender_id=sender_id,
                    project_id=dispatch_target, instance_id=assigned,
                    intent_contract=intent_contract, flow_id=flow_state.flow_id,
                    definition=flow_definition,
                )
            except Exception:
                pass  # Run logs are non-authoritative and must fail open.
            job.event_catalog_version = event_catalog.version
            job.flow_id = flow_state.flow_id
            job.flow_type = flow_state.flow_type
            job.ready_event_ids = list(flow_state.ready_node_ids)
            with self._locked():
                self._save(job)
                self._append_event("job_accepted", job, route=flow_name, channel=channel)
                self._dispatch_locked(job)
            # Acceptance and the concrete Flow plan are user-facing work too:
            # compose, review and deliver them through dedicated Events.
            ctx_for_llm.job_id = job.job_id
            ctx_for_llm.project_id = dispatch_target
            ctx_for_llm.instance_id = assigned
            accepted_notice = {}
            try:
                from partner.runtime.lifecycle_notifications import publish_lifecycle
                accepted_notice = publish_lifecycle(
                    workspace=self.root, ctx=ctx_for_llm, lifecycle_phase="accepted",
                    root_event_id=received.event_id, request=clean, flow_name=flow_name,
                    intent_contract=intent_contract)
                planned = []
                for flow_node in flow_definition.nodes:
                    event_def = event_catalog.get(flow_node.event_type)
                    planned.append(event_def.description if event_def else flow_node.event_type)
                publish_lifecycle(
                    workspace=self.root, ctx=ctx_for_llm, lifecycle_phase="flow_planned",
                    root_event_id=received.event_id, flow_name=flow_name,
                    planned_events=planned, intent_contract=intent_contract)
            except Exception as exc:  # lifecycle projection cannot invalidate intake
                logging.getLogger(__name__).warning(
                    "lifecycle intake notification failed for %s: %s", job.job_id, exc)
            reply = str(accepted_notice.get("message") or warm_reply
                        or f"已派发到 {flow_name}。")
            return Submission(True, job.job_id, dispatch_target, assigned,
                              job.status, flow_name, reply, "")
        except Exception as exc:  # noqa: BLE001
            import logging as _logging
            _logging.getLogger(__name__).exception("submit dispatch failed for %s", received.event_id)
            return Submission(False, "", "", persona_hint, "rejected", flow_name,
                              f"派发失败：{type(exc).__name__}: {exc}", "")

    def submit_native(
        self,
        text: str,
        *,
        instance_id: str,
        project_id: str,
        kind: str = "project",
        channel: str = "local",
        sender_id: str = "",
    ) -> Submission:
        """Create a native continuation Job directly, skipping the LLM intent
        flow.

        Native continuation already knows its partner identity, project, and
        branch; re-running intent_observe/counter_read/synthesize would only
        re-burn LLM calls and could silently re-route the task.  This mirrors
        submit()'s job+flow creation (interaction.message_received -> JobRecord
        -> EventFlowController.start -> _save -> _dispatch_locked) but with the
        flow_name and dispatch_target fixed from ``kind``.
        """
        flow_name = {
            "learning": "self_improvement_cycle",
            "external_learning": "learning_improvement_cycle",
        }.get(kind, "project_iteration")
        dispatch_target = project_id or "project_iteration"
        assigned = instance_id
        job_id = f"job_{uuid.uuid4().hex[:16]}"
        # Native continuation must carry the instance_native marker so the
        # terminal bridge / handle_terminal recognise it as autonomous (not an
        # ordinary manual message).  The marker is a property of the native
        # dispatch, not the caller's request text.
        marker = f"\n\n[instance_native=true] [native_kind={kind}] [project_id={project_id}]"
        text = (text or "").rstrip() + marker
        intent_contract = {
            "original_request": text,
            "mode": ({"learning": "self_improvement",
                      "external_learning": "learning_improvement"}
                     .get(kind, "")),
            "scope": "partner" if kind in {"learning", "external_learning"} else "",
            "dispatch_target": dispatch_target,
            "execution_constraints": {},
            "explicit_project_id": project_id,
        }
        try:
            received = self.fabric.create(
                "interaction.message_received", "interaction", correlation_id=job_id,
                project_id=dispatch_target, job_id=job_id, instance_id=assigned,
                channel=channel or "local",
                payload={"sender_name": f"Partner{instance_id}项目内部续跑",
                         "has_attachments": False},
            )
            job = JobRecord(
                job_id=job_id, project_id=dispatch_target,
                title=(text.splitlines()[0][:80] or dispatch_target),
                request=text, route=flow_name, channel=channel or "local",
                sender_id=(sender_id or f"partner_{instance_id}_self"),
                sender_name=f"Partner{instance_id}项目内部续跑",
                persona_hint=instance_id,
                origin_instance=instance_id if instance_id in PROJECTS else "",
                assigned_instance=assigned,
                intake_instance_id=instance_id,
                created_at=_now(), updated_at=_now(), report_policy="milestone",
                attachments=[], intent_contract_path="",
                intent_contract=intent_contract, intent_model_calls=0,
            )
            job.root_event_id = received.event_id
            self.fabric.complete(received, EventSummary(
                event_id=received.event_id, status="completed",
                headline="收到内部续跑请求", outcome=text[:240],
                notification_kind="routine",
            ))
            event_catalog = build_catalog(workspace=self.root)
            event_catalog.snapshot(self.root / "state/event_catalog" / f"catalog_{event_catalog.version}.json")
            flow_definition = build_flow_registry(workspace=self.root).get(flow_name)
            if flow_definition is None:
                return Submission(False, "", "", instance_id, "rejected", flow_name,
                                  f"未注册的续跑 flow：{flow_name}")
            flow_state = EventFlowController(EventFlowStore(self.root)).start(
                flow_definition, catalog_version=event_catalog.version,
                builtin_catalog_version=event_catalog.builtin_version,
                task_id=job.job_id, project_id=dispatch_target, instance_id=assigned,
                run_context={'runtime_trace_token': f'runtime_trace_{job.job_id}'},
            )
            flow_state.root_event_id = received.event_id
            EventFlowStore(self.root).save(flow_state)
            try:
                from partner.runtime.event_run_log import EventRunLog
                EventRunLog(self.root, job.job_id).intake(
                    message=text, channel=channel or "local", sender_id=job.sender_id,
                    project_id=dispatch_target, instance_id=assigned,
                    intent_contract=intent_contract, flow_id=flow_state.flow_id,
                    definition=flow_definition,
                )
            except Exception:
                pass
            job.event_catalog_version = event_catalog.version
            job.flow_id = flow_state.flow_id
            job.flow_type = flow_state.flow_type
            job.ready_event_ids = list(flow_state.ready_node_ids)
            with self._locked():
                self._save(job)
                self._append_event("job_accepted", job, route=flow_name, channel="local")
                self._dispatch_locked(job)
            return Submission(True, job.job_id, dispatch_target, assigned,
                              job.status, flow_name, "内部续跑已派发", "")
        except Exception as exc:  # noqa: BLE001
            return Submission(False, "", "", instance_id, "rejected", flow_name,
                              f"内部续跑派发失败：{type(exc).__name__}: {exc}", "")

    def _list_available_projects(self, persona_hint: str = "") -> list[dict[str, str]]:
        """Return concise summary of projects this instance could route to."""
        from partner.projects.dynamic_project_registry import DynamicProjectRegistry
        registry = DynamicProjectRegistry(workspace_root=self.root)
        out: list[dict[str, str]] = []
        for project_id in PROJECTS.values():
            pid = project_id[0] if isinstance(project_id, tuple) else str(project_id)
            out.append({"project_id": pid,
                        "title": PROJECT_TITLES.get(pid, pid)})
        try:
            for row in registry.list_projects():
                pid = getattr(row, "project_id", None)
                if pid and not any(x["project_id"] == pid for x in out):
                    out.append({"project_id": pid,
                                "title": getattr(row, "summary", "") or pid})
        except Exception:
            pass
        return out

    def _dispatch_locked(self, job: JobRecord) -> None:
        # One active action per project. Other projects may run concurrently;
        # process admission remains controlled by the resource-adaptive arbiter.
        for other in self.list_jobs(project_id=job.project_id, limit=1000):
            if other.get("job_id") != job.job_id and other.get("status") in {"dispatched", "running"}:
                job.status = "queued"
                self._save(job)
                return
        selection = NextEventSelector(self.fabric).select([{
            "event_id": job.root_event_id,
            "correlation_id": job.job_id,
            "next_event_candidates": [{
                "event_type": "project.job_dispatch", "series": "project",
                "project_id": job.project_id,
                "concurrency_key": f"project:{job.project_id}",
                "prerequisites": [f"summary:{job.root_event_id}"],
            }],
        }])
        if not selection.selected:
            job.status = "queued"
            job.error = "selector deferred project dispatch"
            self._save(job)
            return
        if job.flow_id and EventFlowStore(self.root).path(job.flow_id).is_file():
            job.status = "dispatched"
            job.message_id = f"flow:{job.flow_id}"
            self._append_event("job_dispatched", job, instance_id=job.assigned_instance,
                               flow_id=job.flow_id, selection_id=selection.selection_id)
            dispatched = self.fabric.create(
                "project.job_dispatched", "project", root_event_id=job.root_event_id,
                correlation_id=job.job_id, project_id=job.project_id, job_id=job.job_id,
                instance_id=job.assigned_instance, channel=job.channel,
                payload={"flow_id": job.flow_id},
            )
            self.fabric.complete(dispatched, EventSummary(
                event_id=dispatched.event_id, status="completed", headline="后台工作已投递",
                outcome=f"由 {job.assigned_instance} 专业角色执行", notification_kind="routine",
            ))
        else:
            job.status = "failed"
            job.error = "event_flow_missing"
            self._append_event("job_dispatch_failed", job, error=job.error)
        self._save(job)

    def dispatch_ready(self) -> list[str]:
        """Dispatch one queued job per idle project; callable by supervisor."""
        self.refresh_jobs()
        dispatched: list[str] = []
        with self._locked():
            jobs = list(reversed(self.list_jobs(limit=1000)))
            active_projects = {str(j.get("project_id")) for j in jobs if j.get("status") in {"dispatched", "running"}}
            for raw in jobs:
                if raw.get("status") != "queued" or raw.get("project_id") in active_projects:
                    continue
                job = JobRecord(**{key: value for key, value in raw.items() if key in JobRecord.__dataclass_fields__})
                self._dispatch_locked(job)
                if job.status == "dispatched":
                    dispatched.append(job.job_id)
                    active_projects.add(job.project_id)
        return dispatched


def _intent_ctx(root, persona_hint, project_id, channel, sender_id):
    """Context for intent events. Adapter follows the workspace agent config
    (backend/model/provider), so the intent enrichment path uses the same
    backend as the runtime (e.g. ollama_lite) instead of always DirectAdapter."""
    from pathlib import Path as _Path
    from partner.adapters.adapter import create_adapter

    def _agent_cfg(ws):
        p = _Path(str(ws)).expanduser().resolve()
        if p.name == "instances":
            p = p.parent.parent
        for rel in ("config/partner_config.json", "partner_config.json",
                    "00_config/partner_config.json"):
            try:
                data = json.loads((p / rel).read_text(encoding="utf-8"))
                if isinstance(data.get("agent"), dict):
                    return dict(data["agent"])
            except (OSError, TypeError, ValueError):
                continue
        return {}

    agent = _agent_cfg(str(root))
    backend = str(agent.get("backend") or "direct")
    model = agent.get("model")
    provider = agent.get("provider")
    try:
        adapter = create_adapter(backend, str(root), model=model, provider=provider)
    except TypeError:
        adapter = create_adapter(backend, str(root))
    class _Stub:
        pass
    ctx = _Stub()
    ctx.workspace = str(root)
    ctx.project_id = project_id or persona_hint or ""
    ctx.instance_id = persona_hint or ""
    ctx.job_id = ""
    ctx.channel = channel or ""
    ctx.sender_id = sender_id or ""
    ctx.intake_instance_id = persona_hint or ""
    ctx.adapter = adapter
    ctx.event_deadline = None
    return ctx


def _route_improvement_mode(params: dict) -> dict:
    """路由改进模式到专用 Flow"""
    return route_improvement_mode(params)
