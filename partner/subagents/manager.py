"""Asynchronous subagent manager: lifecycle, parent approval gate, audit.

``SubagentManager(workspace, runner=..., ...)`` is the single integration point
for the web API, the parent tool bridge and tests.

Lifecycle
---------

``spawn`` is **non-blocking**: it validates limits, creates the child's own
``SessionLog`` (independent session/task/context), inserts a ``queued`` row and
starts a daemon worker thread.  The parent session keeps sending/receiving
messages; nothing in the manager blocks it.  ``wait_agent`` is the only blocking
call and only runs when explicitly invoked.

State machine (see :data:`partner.subagents.models.STATES`)::

    queued ──► running ──► waiting_parent_approval ──► approved ──► done
      │           │  ▲                │
      │           │  └─ waiting ──────┤ (pause/resume only while running)
      │           │                   └──────────────► rejected ──► running (continue w/ feedback)
      │           ├──► interrupted ──► running (retry)        │
      │           ├──► failed ───────► running (retry)        └──► done (close)
      │           └──► cancelled (terminal)
      └──────────────► interrupted / cancelled

* Every completion — even a clean answer — first enters
  ``waiting_parent_approval``.  It is never auto-accepted.  An approval record
  is persisted and a wake hook (if injected) is called for the parent.
* ``approve`` moves the child to ``approved`` (accepted).  ``reject`` moves it
  to ``rejected``; the parent may then ``continue_child(feedback=...)`` to send
  the feedback back and run another attempt, or ``close`` it (``done``).
* High-risk results set ``requires_human``.  A parent-role decision is refused
  with ``ERR_HUMAN_APPROVAL_REQUIRED``; only ``actor="human"`` settles it.
* ``interrupt`` stops the current turn (retryable); ``cancel`` closes the child
  and withdraws its pending approval.  Both are idempotent.
* Restart recovery: at startup, active rows not owned by a live manager are
  reclaimed as ``interrupted`` (see :meth:`SubagentStore.recover_orphans`).
  Rows in ``waiting_parent_approval`` survive restarts with their approval
  queue intact.

Audit
-----

Every mutation writes an ``audit`` row in the same SQLite transaction:
``spawn``, ``start``, ``message.steer`` / ``message.queued`` /
``message.delivered``, ``approval.requested``, ``approval.decided``,
``approval.blocked``, ``approval.withdrawn``, ``parent.wake``, ``interrupt``,
``cancel``, ``retry``, ``continue``, ``approved``, ``rejected``, ``failed``,
``recover.orphan``, ``close`` ...

Parent tool mapping
-------------------

======================== ===============================================
Parent tool              Manager call / HTTP route
======================== ===============================================
``spawn_subagent``       ``spawn`` / ``POST /api/subagents``
``send_message``         ``send_message`` / ``POST /api/subagents/<ref>/messages``
``interrupt_agent``      ``interrupt`` / ``POST /api/subagents/<ref>/interrupt``
``wait_agent``           ``wait_agent`` / ``POST /api/subagents/<ref>/wait``
``list_agents``          ``list_agents`` / ``GET /api/subagents``
``approve_subagent``     ``decide`` / ``POST /api/subagents/approvals/<id>``
======================== ===============================================
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from .models import (
    ACTIVE_STATES,
    CLOSABLE_STATES,
    CONTINUABLE_STATES,
    ERR_MAX_ACTIVE,
    ERR_MAX_DEPTH,
    ERR_NAME_EXISTS,
    ERR_NOT_FOUND,
    ERR_RUNNER,
    ERR_STATE,
    ERR_VALIDATION,
    ERROR_HTTP_STATUS,
    RETRYABLE_STATES,
    SETTLED_STATES,
    STATES,
    ApprovalNotFound,
    ApprovalStateError,
    HumanApprovalRequired,
    RunnerResult,
    SubagentConfig,
    SubagentError,
    SubagentInterrupted,
    SubagentLimitError,
    SubagentNameError,
    SubagentNotFound,
    SubagentStateError,
    SubagentTask,
    child_depth,
    child_name,
    clip_text,
    load_config,
    name_depth,
    normalize_runner_result,
    now_ts,
    parent_of,
    redact,
    slugify,
    validate_agent_name,
)

_log = logging.getLogger("partner.subagents.manager")

# ---------------------------------------------------------------------------
# Process-wide live-owner registry (restart recovery vs. sibling managers)
# ---------------------------------------------------------------------------

_LIVE_LOCK = threading.Lock()
_LIVE_OWNERS: Dict[str, set] = {}


def _register_live_owner(workspace: str, owner_id: str) -> None:
    with _LIVE_LOCK:
        _LIVE_OWNERS.setdefault(workspace, set()).add(owner_id)


def _unregister_live_owner(workspace: str, owner_id: str) -> None:
    with _LIVE_LOCK:
        owners = _LIVE_OWNERS.get(workspace)
        if owners is not None:
            owners.discard(owner_id)
            if not owners:
                _LIVE_OWNERS.pop(workspace, None)


def live_owner_ids(workspace: Any) -> set:
    key = str(Path(workspace).expanduser().resolve())
    with _LIVE_LOCK:
        return set(_LIVE_OWNERS.get(key, set()))


def reset_live_owners(workspace: Any = None) -> None:
    """Drop live-owner registrations (tests / simulated process restart)."""
    with _LIVE_LOCK:
        if workspace is None:
            _LIVE_OWNERS.clear()
        else:
            _LIVE_OWNERS.pop(str(Path(workspace).expanduser().resolve()), None)


_SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def _default_risk_policy(task: SubagentTask, result: RunnerResult) -> bool:
    """Fail-closed default: anything that smells high-risk needs a human."""
    if result.requires_human:
        return True
    if str(result.risk or "").strip().lower() in {"high", "critical", "human"}:
        return True
    metadata = dict(task.metadata or {})
    for key in ("requires_human", "high_risk", "human_approval"):
        if metadata.get(key):
            return True
    for key in ("requires_human", "high_risk"):
        if result.metadata.get(key):
            return True
    return False


class SubagentManager:
    """Native subagent runtime for one workspace."""

    def __init__(
        self,
        workspace: Any,
        *,
        runner: Any = None,
        config: Optional[SubagentConfig] = None,
        max_depth: Optional[int] = None,
        max_active: Optional[int] = None,
        wake_hook: Optional[Callable[[Dict[str, Any]], Any]] = None,
        risk_policy: Optional[Callable[[SubagentTask, RunnerResult], bool]] = None,
        parent_default: str = "parent",
        owner_id: Optional[str] = None,
        recover: bool = True,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        cfg = config if config is not None else load_config(
            self.workspace,
            overrides={"max_depth": max_depth, "max_active": max_active},
        )
        if config is not None:
            # Explicit limits still win over a passed config object.
            if max_depth is not None:
                cfg.max_depth = max(0, min(4, int(max_depth)))
            if max_active is not None:
                cfg.max_active = max(1, min(32, int(max_active)))
        self.config = cfg
        self.max_depth = int(cfg.max_depth)
        self.max_active = int(cfg.max_active)
        self.parent_default = validate_agent_name(parent_default or "parent")
        self.wake_hook = wake_hook
        self.risk_policy = risk_policy or _default_risk_policy
        self._owner_id = str(owner_id or uuid.uuid4().hex)
        self._crashed = False
        self._closed = False
        self._lock = threading.RLock()
        self._workers: Dict[str, threading.Thread] = {}
        self._controls: Dict[str, Any] = {}
        self._waiters: Dict[str, threading.Event] = {}

        from .store import SubagentStore

        self.store = SubagentStore(self.workspace)
        if runner is None:
            from .runner import AgentLoopRunner

            runner = AgentLoopRunner(
                self.workspace,
                max_steps=cfg.child_max_steps,
                max_tokens=cfg.child_max_tokens,
                timeout=cfg.child_timeout_seconds,
            )
        self.runner = runner

        _register_live_owner(str(self.workspace), self._owner_id)
        if recover:
            self.recover()

    # ------------------------------------------------------------------
    # Startup recovery / shutdown
    # ------------------------------------------------------------------

    def recover(self) -> List[Dict[str, Any]]:
        """Reclaim active rows that no live manager owns (orphan reclaim)."""
        live = live_owner_ids(self.workspace)
        reclaimed = self.store.recover_orphans(live)
        if reclaimed:
            _log.warning(
                "subagents: reclaimed %d orphaned child(ren): %s",
                len(reclaimed), [row.get("name") for row in reclaimed],
            )
        return [self._view(row) for row in reclaimed]

    def crash(self) -> None:
        """Simulate a process crash for recovery tests.

        Unregisters this manager and stops accepting runner completions.  Worker
        threads that are still running are left alone (the fake runner in tests
        is released separately) and their late results are ignored because
        ``_crashed`` is set and state transitions are compare-and-set.
        """
        self._crashed = True
        _unregister_live_owner(str(self.workspace), self._owner_id)

    def shutdown(self, *, stop_workers: bool = True) -> None:
        """Stop accepting work and unregister; used by tests and process exit."""
        self._closed = True
        if stop_workers:
            controls = list(self._controls.values())
            for control in controls:
                try:
                    control.interrupt()
                except Exception:  # noqa: BLE001
                    pass
            for worker in list(self._workers.values()):
                try:
                    worker.join(timeout=0.5)
                except Exception:  # noqa: BLE001
                    pass
        _unregister_live_owner(str(self.workspace), self._owner_id)

    # ------------------------------------------------------------------
    # Naming / limits
    # ------------------------------------------------------------------

    def _new_name(self, parent: str, title: str, prompt: str, name: str) -> str:
        parent = validate_agent_name(parent or self.parent_default)
        if name:
            segment = str(name).strip().lower()
            if not _SEGMENT_RE.match(segment):
                raise SubagentNameError(
                    f"invalid child segment {name!r}; use lowercase letters/digits/_/-"
                )
            full = child_name(parent, segment)
            if child_depth(parent, segment) > self.max_depth:
                raise SubagentLimitError(
                    f"maxDepth={self.max_depth} exceeded: {full!r} would be depth "
                    f"{child_depth(parent, segment)}",
                    code=ERR_MAX_DEPTH,
                )
            return full
        base = slugify(title or prompt, fallback="task", max_length=28)
        for _ in range(6):
            segment = f"{base}-{secrets.token_hex(2)}"
            full = child_name(parent, segment)
            if child_depth(parent, segment) > self.max_depth:
                raise SubagentLimitError(
                    f"maxDepth={self.max_depth} exceeded: {full!r} would be depth "
                    f"{child_depth(parent, segment)}",
                    code=ERR_MAX_DEPTH,
                )
            if self.store.get_subagent(full) is None:
                return full
        raise SubagentError("could not allocate a unique subagent name", code=ERR_NAME_EXISTS)

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    def _view(self, row: Mapping[str, Any]) -> Dict[str, Any]:
        now = now_ts()
        status = str(row.get("status") or "")
        started = row.get("started_at")
        recorded_elapsed = float(row.get("elapsed_seconds") or 0.0)
        if status in {"running", "waiting"} and started:
            elapsed = max(0.0, now - float(started))
        else:
            elapsed = recorded_elapsed
        waiting_since = row.get("waiting_since")
        wait_seconds = 0.0
        if status in {"waiting_parent_approval", "waiting"} and waiting_since:
            wait_seconds = max(0.0, now - float(waiting_since))
        elif status == "waiting_parent_approval" and row.get("created_at"):
            wait_seconds = max(0.0, now - float(row["created_at"]))
        approval_id = str(row.get("approval_id") or "")
        approval = self.store.get_approval(approval_id) if approval_id else None
        requires_human = bool(row.get("requires_human")) or bool(
            approval and approval.get("requires_human"))
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        result_text = str(row.get("result_text") or "")
        view: Dict[str, Any] = {
            "id": str(row.get("id") or ""),
            "name": str(row.get("name") or ""),
            "parent": str(row.get("parent_name") or ""),
            "root": str(row.get("root_name") or ""),
            "depth": int(row.get("depth") or 0),
            "title": str(row.get("title") or ""),
            "status": status,
            "prompt_preview": clip_text(row.get("prompt") or "", 280),
            "parent_session_id": str(row.get("parent_session_id") or ""),
            "parent_agent": str(row.get("parent_agent") or ""),
            "child_session_id": str(row.get("child_session_id") or ""),
            "session_id": str(row.get("child_session_id") or ""),
            "attempt": int(row.get("attempt") or 1),
            "requires_human": requires_human,
            "approval_id": approval_id,
            "approval_status": str(
                (approval or {}).get("status") or row.get("approval_decision") or ""
            ),
            "approval_decision": str(row.get("approval_decision") or ""),
            "decided_by": str(row.get("decided_by") or ""),
            "decision_role": str(row.get("decision_role") or ""),
            "decision_reason": str(row.get("decision_reason") or ""),
            "feedback": str(row.get("feedback") or ""),
            "result_text": clip_text(result_text, 4000),
            "result_preview": clip_text(result_text, 280),
            "result": result,
            "error": str(row.get("error") or ""),
            "usage": row.get("usage") if isinstance(row.get("usage"), dict) else {},
            "cost": float(row.get("cost") or 0.0),
            "steps": int(row.get("steps") or 0),
            "tool_calls": int(row.get("tool_calls") or 0),
            "elapsed_seconds": round(float(elapsed), 3),
            "wait_seconds": round(wait_seconds, 3),
            "wait_minutes": int(wait_seconds // 60),
            "created_at": row.get("created_at"),
            "started_at": row.get("started_at"),
            "waiting_since": row.get("waiting_since"),
            "ended_at": row.get("ended_at"),
            "updated_at": row.get("updated_at"),
            "metadata": row.get("metadata") if isinstance(row.get("metadata"), dict) else {},
            "connection_state": "disconnected" if self._crashed else "connected",
            "disconnected": bool(self._crashed),
            "is_active": status in ACTIVE_STATES,
        }
        if approval is not None:
            view["approval"] = self._approval_view(approval, subagent=row)
        return view

    def _approval_view(
        self,
        row: Mapping[str, Any],
        *,
        subagent: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = now_ts()
        created = float(row.get("created_at") or 0.0)
        wait_seconds = max(0.0, now - created) if created else 0.0
        child = dict(subagent) if subagent is not None else (
            self.store.get_subagent(str(row.get("subagent_id") or "")) or {}
        )
        return {
            "approval_id": str(row.get("id") or ""),
            "id": str(row.get("id") or ""),
            "subagent_id": str(row.get("subagent_id") or ""),
            "agent_name": str(row.get("agent_name") or ""),
            "agent_title": str(child.get("title") or ""),
            "child_session_id": str(child.get("child_session_id") or ""),
            "parent_session_id": str(row.get("parent_session_id") or ""),
            "parent_agent": str(row.get("parent_agent") or ""),
            "kind": str(row.get("kind") or "completion"),
            "status": str(row.get("status") or "pending"),
            "requires_human": bool(row.get("requires_human")),
            "reason": str(row.get("reason") or ""),
            "result_text": clip_text(row.get("result_text") or "", 4000),
            "result_preview": clip_text(row.get("result_text") or "", 280),
            "result": row.get("result") if isinstance(row.get("result"), dict) else {},
            "created_at": created,
            "decided_at": row.get("decided_at"),
            "decided_by": str(row.get("decided_by") or ""),
            "decision_role": str(row.get("decision_role") or ""),
            "decision_reason": str(row.get("decision_reason") or ""),
            "feedback": str(row.get("feedback") or ""),
            "wait_seconds": round(wait_seconds, 3),
            "wait_minutes": int(wait_seconds // 60),
            "source": "subagent",
        }

    # ------------------------------------------------------------------
    # Spawn
    # ------------------------------------------------------------------

    def spawn(
        self,
        prompt: str,
        *,
        title: str = "",
        parent: str = "",
        parent_session_id: str = "",
        parent_agent: str = "",
        name: str = "",
        metadata: Optional[Mapping[str, Any]] = None,
        actor: str = "parent",
    ) -> Dict[str, Any]:
        """Queue a child attempt and return immediately (never blocks the parent)."""
        if self._crashed:
            raise SubagentError("manager is shutting down", code=ERR_STATE)
        text = str(prompt or "").strip()
        if not text:
            raise SubagentError("prompt is required", code=ERR_VALIDATION)
        if len(text) > self.config.max_prompt_chars:
            raise SubagentError(
                f"prompt exceeds {self.config.max_prompt_chars} characters",
                code=ERR_VALIDATION,
            )
        title_text = clip_text(str(title or "").strip() or text[:60], 120)
        parent_name = validate_agent_name(parent or self.parent_default)
        meta = dict(metadata or {})
        try:
            import json

            json.dumps(meta)
        except (TypeError, ValueError) as exc:
            raise SubagentError(f"metadata must be JSON-serializable: {exc}", code=ERR_VALIDATION)

        from partner.session.log import SessionLog

        with self._lock:
            full_name = self._new_name(parent_name, title_text, text, name)
            if self.store.get_subagent(full_name) is not None:
                raise SubagentNameError(
                    f"subagent name already exists: {full_name}", code=ERR_NAME_EXISTS)
            if self.store.count_active() >= self.max_active:
                raise SubagentLimitError(
                    f"maxActive={self.max_active} reached; wait for a child to settle "
                    "or cancel/interrupt one",
                    code=ERR_MAX_ACTIVE,
                )
            agent_id = "sub_" + uuid.uuid4().hex[:12]
            try:
                session = SessionLog.create(
                    self.workspace, title=f"{full_name}: {title_text}"[:120], model="")
            except Exception as exc:  # noqa: BLE001 - surface as a runner/session failure
                raise SubagentError(
                    f"could not create child session: {type(exc).__name__}: {exc}",
                    code=ERR_RUNNER,
                ) from exc
            child_session_id = str(session.session_id or "")
            moment = now_ts()
            row = {
                "id": agent_id,
                "name": full_name,
                "parent_name": parent_name,
                "root_name": parent_name.split("/")[0],
                "depth": name_depth(full_name),
                "title": title_text,
                "prompt": text,
                "status": "queued",
                "parent_session_id": str(parent_session_id or ""),
                "parent_agent": str(parent_agent or ""),
                "child_session_id": child_session_id,
                "attempt": 1,
                "owner_id": self._owner_id,
                "owner_pid": os.getpid(),
                "metadata_json": meta,
                "created_at": moment,
                "updated_at": moment,
            }
            control = self._make_control(agent_id, full_name)
            self._controls[agent_id] = control
            try:
                self.store.create_subagent(
                    row,
                    max_active=self.max_active,
                    audit={
                        "action": "spawn",
                        "actor": str(actor or "parent"),
                        "subagent_id": agent_id,
                        "agent_name": full_name,
                        "detail": {
                            "parent": parent_name,
                            "parent_session_id": str(parent_session_id or ""),
                            "parent_agent": str(parent_agent or ""),
                            "title": title_text,
                            "prompt_preview": clip_text(text, 400),
                            "child_session_id": child_session_id,
                            "attempt": 1,
                            "metadata": meta,
                        },
                    },
                )
            except Exception:
                self._controls.pop(agent_id, None)
                # The pre-check passed but the atomic insert lost a race (or the
                # name collided); the freshly created empty session is harmless
                # evidence, so it is left in place.
                raise
            self._start_worker(agent_id)
        row_now = self.store.get_subagent(agent_id) or row
        return self._view(row_now)

    # ------------------------------------------------------------------
    # Worker / runner lifecycle
    # ------------------------------------------------------------------

    def _make_control(self, agent_id: str, agent_name: str):
        from .runner import RunControl

        return RunControl(
            subagent_id=agent_id,
            agent_name=agent_name,
            on_steer_delivered=lambda ids: self._on_steer_delivered(ids, agent_id, agent_name),
            on_progress=lambda stage, detail: self._on_progress(agent_id, agent_name, stage, detail),
        )

    def _start_worker(self, agent_id: str) -> None:
        worker = threading.Thread(
            target=self._run_worker,
            args=(agent_id,),
            name=f"subagent-{agent_id}",
            daemon=True,
        )
        self._workers[agent_id] = worker
        worker.start()

    def _task_snapshot(self, row: Mapping[str, Any]) -> SubagentTask:
        """Task view for risk evaluation without consuming pending messages."""
        return SubagentTask(
            subagent_id=str(row["id"]),
            name=str(row.get("name") or ""),
            parent=str(row.get("parent_name") or ""),
            title=str(row.get("title") or ""),
            prompt=str(row.get("prompt") or ""),
            attempt=int(row.get("attempt") or 1),
            workspace=str(self.workspace),
            child_session_id=str(row.get("child_session_id") or ""),
            parent_session_id=str(row.get("parent_session_id") or ""),
            parent_agent=str(row.get("parent_agent") or ""),
            feedback=[],
            metadata=dict(row.get("metadata") or {}),
            max_steps=self.config.child_max_steps,
            max_tokens=self.config.child_max_tokens,
            timeout_seconds=self.config.child_timeout_seconds,
        )

    def _build_task(self, row: Mapping[str, Any]) -> SubagentTask:
        agent_id = str(row["id"])
        pending = self.store.pending_messages(agent_id, kinds=("steer", "feedback", "continue"))
        feedback = [str(item.get("text") or "") for item in pending]
        if pending:
            self.store.mark_messages_delivered([int(item["id"]) for item in pending])
        return SubagentTask(
            subagent_id=agent_id,
            name=str(row.get("name") or ""),
            parent=str(row.get("parent_name") or ""),
            title=str(row.get("title") or ""),
            prompt=str(row.get("prompt") or ""),
            attempt=int(row.get("attempt") or 1),
            workspace=str(self.workspace),
            child_session_id=str(row.get("child_session_id") or ""),
            parent_session_id=str(row.get("parent_session_id") or ""),
            parent_agent=str(row.get("parent_agent") or ""),
            feedback=feedback,
            metadata=dict(row.get("metadata") or {}),
            max_steps=self.config.child_max_steps,
            max_tokens=self.config.child_max_tokens,
            timeout_seconds=self.config.child_timeout_seconds,
        )

    def _call_runner(self, task: SubagentTask, control: Any) -> Any:
        run = getattr(self.runner, "run", None)
        if callable(run):
            return run(task, control)
        if callable(self.runner):
            return self.runner(task, control)
        raise SubagentError(
            "runner must provide run(task, control) or be callable", code=ERR_RUNNER)

    def _run_worker(self, agent_id: str) -> None:
        row = self.store.get_subagent(agent_id)
        if row is None or self._crashed:
            return
        control = self._controls.get(agent_id) or self._make_control(agent_id, str(row["name"]))
        self._controls[agent_id] = control
        started = now_ts()
        changed = self.store.transition(
            agent_id,
            ("queued",),
            "running",
            fields={"started_at": started, "waiting_since": None, "error": ""},
            audit={
                "action": "start",
                "actor": "subagent",
                "subagent_id": agent_id,
                "agent_name": str(row["name"]),
                "detail": {"attempt": int(row.get("attempt") or 1)},
            },
        )
        if not changed:
            return  # cancelled/interrupted before the worker got the slot
        row = self.store.get_subagent(agent_id) or row
        self._notify(agent_id)
        task = self._build_task(row)
        try:
            raw = self._call_runner(task, control)
        except SubagentInterrupted:
            self._finish_interrupted(agent_id, row, started)
            return
        except Exception as exc:  # noqa: BLE001 - runner bugs become failed children
            self._finish_failed(
                agent_id, row, started,
                f"{ERR_RUNNER}: {type(exc).__name__}: {exc}")
            return
        if self._crashed:
            return
        self._finish_run(agent_id, row, started, control, raw)

    def _finish_interrupted(self, agent_id: str, row: Mapping[str, Any], started: float) -> None:
        if self._crashed:
            return
        elapsed = round(max(0.0, now_ts() - float(started or now_ts())), 3)
        self.store.transition(
            agent_id,
            ("running", "waiting"),
            "interrupted",
            fields={
                "ended_at": now_ts(),
                "elapsed_seconds": elapsed,
                "waiting_since": None,
                "error": "interrupted by parent",
            },
            audit={
                "action": "interrupted",
                "actor": "subagent",
                "subagent_id": agent_id,
                "agent_name": str(row.get("name") or ""),
                "detail": {"elapsed_seconds": elapsed},
            },
        )
        self._notify(agent_id)

    def _finish_failed(
        self,
        agent_id: str,
        row: Mapping[str, Any],
        started: float,
        error: str,
        *,
        result: Optional[RunnerResult] = None,
    ) -> None:
        if self._crashed:
            return
        elapsed = round(max(0.0, now_ts() - float(started or now_ts())), 3)
        fields: Dict[str, Any] = {
            "ended_at": now_ts(),
            "elapsed_seconds": elapsed,
            "waiting_since": None,
            "error": clip_text(error or "child failed", 1200),
        }
        if result is not None:
            fields.update({
                "usage_json": dict(result.usage or {}),
                "cost": float(result.cost or 0.0),
                "steps": int(result.steps or 0),
                "tool_calls": int(result.tool_calls or 0),
                "result_text": clip_text(result.text or "", 4000),
            })
        self.store.transition(
            agent_id,
            ("running", "waiting"),
            "failed",
            fields=fields,
            audit={
                "action": "failed",
                "actor": "subagent",
                "subagent_id": agent_id,
                "agent_name": str(row.get("name") or ""),
                "detail": {"error": clip_text(error or "child failed", 400), "elapsed_seconds": elapsed},
            },
        )
        self._notify(agent_id)

    def _finish_run(
        self,
        agent_id: str,
        row: Mapping[str, Any],
        started: float,
        control: Any,
        raw: Any,
    ) -> None:
        if self._crashed:
            return
        if control.is_interrupted():
            self._finish_interrupted(agent_id, row, started)
            return
        current = self.store.get_subagent(agent_id) or row
        if str(current.get("status")) not in {"running", "waiting"}:
            _log.info("subagent %s: ignoring stale runner result (status=%s)",
                      current.get("name"), current.get("status"))
            return
        elapsed = round(max(0.0, now_ts() - float(started or now_ts())), 3)
        result = normalize_runner_result(raw, elapsed_hint=elapsed)
        if result.status == "interrupted":
            self._finish_interrupted(agent_id, current, started)
            return
        if result.status != "done":
            self._finish_failed(
                agent_id, current, started,
                result.error or "runner reported failure", result=result)
            return

        task = self._task_snapshot(current)
        try:
            requires_human = bool(self.risk_policy(task, result))
        except Exception as exc:  # noqa: BLE001 - fail closed: risk policy error -> human
            requires_human = True
            self.store.add_audit(
                "risk_policy.error",
                actor="system",
                subagent_id=agent_id,
                agent_name=str(current.get("name") or ""),
                detail={"error": f"{type(exc).__name__}: {exc}"},
            )
        if result.requires_human:
            requires_human = True

        approval_id = "sap_" + uuid.uuid4().hex[:12]
        moment = now_ts()
        child_session_id = result.child_session_id or str(current.get("child_session_id") or "")
        result_payload = {
            "status": "done",
            "text": clip_text(result.text or "", 4000),
            "usage": dict(result.usage or {}),
            "steps": int(result.steps or 0),
            "tool_calls": int(result.tool_calls or 0),
            "elapsed_seconds": elapsed,
            "cost": float(result.cost or 0.0),
            "requires_human": requires_human,
            "risk": result.risk or ("high" if requires_human else ""),
            "metadata": dict(result.metadata or {}),
        }
        fields = {
            "approval_id": approval_id,
            "approval_decision": "",
            "decided_by": "",
            "decision_role": "",
            "decision_reason": "",
            "feedback": "",
            "requires_human": 1 if requires_human else 0,
            "child_session_id": child_session_id,
            "result_text": clip_text(result.text or "", 4000),
            "result_json": result_payload,
            "error": "",
            "usage_json": dict(result.usage or {}),
            "cost": float(result.cost or 0.0),
            "steps": int(result.steps or 0),
            "tool_calls": int(result.tool_calls or 0),
            "elapsed_seconds": elapsed,
            "waiting_since": moment,
            "ended_at": None,
        }
        approval_row = {
            "id": approval_id,
            "subagent_id": agent_id,
            "agent_name": str(current.get("name") or ""),
            "parent_session_id": str(current.get("parent_session_id") or ""),
            "parent_agent": str(current.get("parent_agent") or ""),
            "kind": "high_risk" if requires_human else "completion",
            "status": "pending",
            "requires_human": 1 if requires_human else 0,
            "reason": "high-risk result requires human approval" if requires_human else "",
            "result_text": clip_text(result.text or "", 4000),
            "result_json": result_payload,
            "created_at": moment,
            "meta_json": {"attempt": int(current.get("attempt") or 1)},
        }
        with self.store.transaction():
            changed = self.store.transition(
                agent_id,
                ("running", "waiting"),
                "waiting_parent_approval",
                fields=fields,
                audit={
                    "action": "waiting_parent_approval",
                    "actor": "subagent",
                    "subagent_id": agent_id,
                    "agent_name": str(current.get("name") or ""),
                    "detail": {
                        "approval_id": approval_id,
                        "requires_human": requires_human,
                        "elapsed_seconds": elapsed,
                        "result_preview": clip_text(result.text or "", 280),
                    },
                },
            )
            if not changed:
                return
            self.store.create_approval(
                approval_row,
                audit={
                    "action": "approval.requested",
                    "actor": "subagent",
                    "subagent_id": agent_id,
                    "agent_name": str(current.get("name") or ""),
                    "detail": {
                        "approval_id": approval_id,
                        "kind": approval_row["kind"],
                        "requires_human": requires_human,
                        "parent_session_id": approval_row["parent_session_id"],
                        "parent_agent": approval_row["parent_agent"],
                        "result_preview": clip_text(result.text or "", 280),
                    },
                },
            )
        self._notify(agent_id)
        self._wake_parent(approval_id)
        _log.info(
            "subagent %s completed -> waiting_parent_approval (approval=%s requires_human=%s)",
            current.get("name"), approval_id, requires_human,
        )

    def _wake_parent(self, approval_id: str) -> None:
        """Queue/wake the parent for an approval; never blocks the child path."""
        approval = self.store.get_approval(approval_id)
        if approval is None:
            return
        view = self._approval_view(approval)
        if self.wake_hook is None:
            return
        self.store.add_audit(
            "parent.wake",
            actor="system",
            subagent_id=str(approval.get("subagent_id") or ""),
            agent_name=str(approval.get("agent_name") or ""),
            detail={
                "approval_id": approval_id,
                "parent_session_id": str(approval.get("parent_session_id") or ""),
                "parent_agent": str(approval.get("parent_agent") or ""),
                "requires_human": bool(approval.get("requires_human")),
            },
        )
        try:
            self.wake_hook(view)
        except Exception as exc:  # noqa: BLE001 - a broken wake hook must not lose the child
            self.store.add_audit(
                "parent.wake.failed",
                actor="system",
                subagent_id=str(approval.get("subagent_id") or ""),
                agent_name=str(approval.get("agent_name") or ""),
                detail={"approval_id": approval_id, "error": f"{type(exc).__name__}: {exc}"},
            )

    def _on_steer_delivered(
        self, message_ids: List[int], agent_id: str = "", agent_name: str = ""
    ) -> None:
        if not message_ids:
            return
        self.store.mark_messages_delivered(message_ids)
        self.store.add_audit(
            "message.delivered",
            actor="subagent",
            subagent_id=agent_id,
            agent_name=agent_name,
            detail={"message_ids": [int(item) for item in message_ids]},
        )

    def _on_progress(self, agent_id: str, agent_name: str, stage: str, detail: str) -> None:
        self.store.add_audit(
            "progress",
            actor="subagent",
            subagent_id=agent_id,
            agent_name=agent_name,
            detail={"stage": stage, "detail": detail},
        )

    # ------------------------------------------------------------------
    # Approval gate
    # ------------------------------------------------------------------

    def _resolve_approval(self, approval_ref: str) -> Dict[str, Any]:
        ref = str(approval_ref or "").strip()
        row = self.store.get_approval(ref)
        if row is not None:
            return row
        # Convenience: accept a child id/name or its pending approval id.
        agent = self.store.get_subagent(ref)
        if agent is not None:
            pending = self.store.list_approvals(status="pending", subagent_id=str(agent["id"]))
            if len(pending) == 1:
                return pending[0]
            if len(pending) > 1:
                raise ApprovalStateError(
                    f"{ref} has multiple pending approvals; pass the approval_id")
        raise ApprovalNotFound(f"approval not found: {approval_ref}")

    def list_approvals(
        self,
        *,
        status: str = "pending",
        requires_human: Optional[bool] = None,
        parent_session_id: str = "",
        agent: str = "",
    ) -> List[Dict[str, Any]]:
        subagent_id = ""
        if agent:
            row = self.store.get_subagent(agent)
            if row is None:
                raise SubagentNotFound(f"subagent not found: {agent}")
            subagent_id = str(row["id"])
        rows = self.store.list_approvals(
            status=str(status or ""),
            subagent_id=subagent_id,
            requires_human=requires_human,
            parent_session_id=str(parent_session_id or ""),
        )
        return [self._approval_view(row) for row in rows]

    def get_approval(self, approval_ref: str) -> Dict[str, Any]:
        return self._approval_view(self._resolve_approval(approval_ref))

    def decide(
        self,
        approval_ref: str,
        approve: bool,
        *,
        reason: str = "",
        feedback: str = "",
        actor: str = "parent",
        decided_by: str = "",
        continue_child: bool = False,
    ) -> Dict[str, Any]:
        """Parent/human decision on a completed child's approval request.

        ``actor="parent"`` (default) cannot settle a ``requires_human`` result;
        ``actor="human"`` can.  Rejecting with ``feedback`` and
        ``continue_child=True`` immediately sends the feedback back to the child
        and starts the next attempt.
        """
        role = "human" if str(actor or "").strip().lower() in {"human", "user", "operator", "web"} else "parent"
        who = str(decided_by or actor or role).strip() or role
        reason_text = clip_text(str(reason or "").strip(), 1000)
        feedback_text = clip_text(str(feedback or "").strip(), 4000)
        if continue_child and not feedback_text:
            raise SubagentError("continue_child requires non-empty feedback", code=ERR_VALIDATION)
        if continue_child and approve:
            raise SubagentError("continue_child only applies to a rejection", code=ERR_VALIDATION)

        approval = self._resolve_approval(approval_ref)
        if (not approve) and continue_child and self.store.count_active() >= self.max_active:
            # Refuse before recording the rejection so the decision is not
            # half-applied when no execution slot is free for the next attempt.
            raise SubagentLimitError(
                f"maxActive={self.max_active} reached; cannot continue the child yet",
                code=ERR_MAX_ACTIVE,
            )
        approval_id = str(approval["id"])
        agent_id = str(approval["subagent_id"])
        target = "approved" if approve else "rejected"

        if bool(approval.get("requires_human")) and role != "human":
            self.store.add_audit(
                "approval.blocked",
                actor=who,
                subagent_id=agent_id,
                agent_name=str(approval.get("agent_name") or ""),
                detail={
                    "approval_id": approval_id,
                    "attempted": target,
                    "reason": "requires_human",
                    "actor": who,
                    "role": role,
                },
            )
            raise HumanApprovalRequired(
                "high-risk subagent result requires human approval; "
                "a parent-role decision is not allowed"
            )

        if str(approval.get("status")) != "pending":
            if str(approval.get("status")) == target:
                # Idempotent retry: same decision already recorded.
                child = self.store.get_subagent(agent_id)
                return {
                    "approval": self._approval_view(approval),
                    "subagent": self._view(child) if child else None,
                    "continued": False,
                    "idempotent": True,
                }
            raise ApprovalStateError(
                f"approval {approval_id} is already {approval.get('status')}; cannot set {target}")

        moment = now_ts()
        decision_fields = {
            "status": target,
            "decided_at": moment,
            "decided_by": who,
            "decision_role": role,
            "decision_reason": reason_text,
            "feedback": feedback_text,
        }
        subagent_fields: Dict[str, Any] = {
            "approval_decision": target,
            "decided_by": who,
            "decision_role": role,
            "decision_reason": reason_text,
            "feedback": feedback_text,
            "ended_at": moment,
            "waiting_since": None,
        }
        with self.store.transaction():
            changed = self.store.decide_approval(
                approval_id,
                ("pending",),
                decision_fields,
                audit={
                    "action": "approval.decided",
                    "actor": who,
                    "subagent_id": agent_id,
                    "agent_name": str(approval.get("agent_name") or ""),
                    "detail": {
                        "approval_id": approval_id,
                        "decision": target,
                        "role": role,
                        "reason": reason_text,
                        "feedback": clip_text(feedback_text, 400),
                        "requires_human": bool(approval.get("requires_human")),
                    },
                },
            )
            if not changed:
                raise ApprovalStateError(f"approval {approval_id} is no longer pending")
            child_changed = self.store.transition(
                agent_id,
                ("waiting_parent_approval",),
                target,
                fields=subagent_fields,
                audit={
                    "action": target,
                    "actor": who,
                    "subagent_id": agent_id,
                    "agent_name": str(approval.get("agent_name") or ""),
                    "detail": {
                        "approval_id": approval_id,
                        "role": role,
                        "reason": reason_text,
                        "feedback": clip_text(feedback_text, 400),
                    },
                },
            )
            if not child_changed:
                current = self.store.get_subagent(agent_id)
                raise SubagentStateError(
                    f"child {approval.get('agent_name')} is no longer waiting_parent_approval "
                    f"(status={current.get('status') if current else 'missing'})"
                )
        self._notify(agent_id)
        continued = False
        if (not approve) and continue_child and feedback_text:
            self.continue_child(agent_id, feedback=feedback_text, actor=who)
            continued = True
        approval_now = self.store.get_approval(approval_id) or approval
        child_now = self.store.get_subagent(agent_id)
        return {
            "approval": self._approval_view(approval_now),
            "subagent": self._view(child_now) if child_now else None,
            "continued": continued,
            "idempotent": False,
        }

    # ------------------------------------------------------------------
    # Continue / retry / close
    # ------------------------------------------------------------------

    def _restart_attempt(
        self,
        row: Mapping[str, Any],
        *,
        from_states: Iterable[str],
        action: str,
        actor: str,
        feedback: str = "",
        audit_extra: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        agent_id = str(row["id"])
        name = str(row["name"])
        status = str(row["status"])
        if self.store.count_active() >= self.max_active:
            raise SubagentLimitError(
                f"maxActive={self.max_active} reached; wait for a child to settle "
                "or cancel/interrupt one",
                code=ERR_MAX_ACTIVE,
            )
        attempt = int(row.get("attempt") or 1) + 1
        moment = now_ts()
        with self._lock, self.store.transaction():
            # Re-check capacity inside the same transaction as the transition
            # (the row itself is not active, so it does not count yet).
            if self.store.count_active() >= self.max_active:
                raise SubagentLimitError(
                    f"maxActive={self.max_active} reached; wait for a child to settle "
                    "or cancel/interrupt one",
                    code=ERR_MAX_ACTIVE,
                )
            control = self._make_control(agent_id, name)
            self._controls[agent_id] = control
            fields = {
                "attempt": attempt,
                "started_at": None,
                "ended_at": None,
                "waiting_since": None,
                "approval_id": "",
                "approval_decision": "",
                "decided_by": "",
                "decision_role": "",
                "decision_reason": "",
                "requires_human": 0,
                "result_text": "",
                "result_json": {},
                "error": "",
                "usage_json": {},
                "cost": 0.0,
                "steps": 0,
                "tool_calls": 0,
                "elapsed_seconds": 0.0,
                "owner_id": self._owner_id,
                "owner_pid": os.getpid(),
            }
            audit_detail = {"attempt": attempt, "previous_status": status}
            if audit_extra:
                audit_detail.update(dict(audit_extra))
            transitioned = self.store.transition(
                agent_id,
                tuple(from_states),
                "queued",
                fields=fields,
                audit={
                    "action": action,
                    "actor": str(actor or "parent"),
                    "subagent_id": agent_id,
                    "agent_name": name,
                    "detail": audit_detail,
                },
            )
            if not transitioned:
                self._controls.pop(agent_id, None)
                current = self.store.get_subagent(agent_id)
                raise SubagentStateError(
                    f"cannot {action} {name}: status changed to "
                    f"{current.get('status') if current else 'missing'}")
            self._start_worker(agent_id)
        updated = self.store.get_subagent(agent_id) or row
        return self._view(updated)

    def continue_child(self, agent_ref: str, *, feedback: str = "", actor: str = "parent") -> Dict[str, Any]:
        """Send rejection feedback back to a rejected child and run another attempt."""
        row = self.store.require_subagent(agent_ref)
        if str(row.get("status")) not in CONTINUABLE_STATES:
            raise SubagentStateError(
                f"cannot continue {row['name']}: status is {row['status']} "
                f"(expected one of {sorted(CONTINUABLE_STATES)})")
        text = clip_text(str(feedback or "").strip(), 4000)
        if not text:
            # Re-use feedback recorded on the rejection when the parent only
            # says "continue"; explicit new feedback wins.
            text = clip_text(str(row.get("feedback") or "").strip(), 4000)
        with self.store.transaction():
            if text:
                self.store.add_message(
                    subagent_id=str(row["id"]),
                    agent_name=str(row["name"]),
                    direction="parent_to_child",
                    kind="feedback",
                    text=text,
                )
            pending = self.store.pending_messages(
                str(row["id"]), kinds=("steer", "feedback", "continue"))
        if not pending:
            raise SubagentError(
                "feedback is required to continue a rejected child", code=ERR_VALIDATION)
        self.store.add_audit(
            "feedback",
            actor=str(actor or "parent"),
            subagent_id=str(row["id"]),
            agent_name=str(row["name"]),
            detail={"feedback": clip_text(text, 400), "pending_messages": len(pending)},
        )
        return self._restart_attempt(
            row,
            from_states=("rejected",),
            action="continue",
            actor=actor,
            audit_extra={"feedback": clip_text(text, 400)},
        )

    def retry(self, agent_ref: str, *, feedback: str = "", actor: str = "parent") -> Dict[str, Any]:
        """Start a fresh attempt for a failed / interrupted / cancelled / rejected child."""
        row = self.store.require_subagent(agent_ref)
        status = str(row.get("status"))
        if status not in RETRYABLE_STATES:
            raise SubagentStateError(
                f"cannot retry {row['name']}: status is {status} "
                f"(retryable: {sorted(RETRYABLE_STATES)})")
        text = clip_text(str(feedback or "").strip(), 4000)
        if text:
            self.store.add_message(
                subagent_id=str(row["id"]),
                agent_name=str(row["name"]),
                direction="parent_to_child",
                kind="feedback",
                text=text,
            )
        return self._restart_attempt(
            row,
            from_states=(status,),
            action="retry",
            actor=actor,
            audit_extra={"feedback": clip_text(text, 400)} if text else None,
        )

    def close(self, agent_ref: str, *, actor: str = "parent", reason: str = "") -> Dict[str, Any]:
        """Close an accepted/rejected/interrupted child (terminal ``done``)."""
        row = self.store.require_subagent(agent_ref)
        status = str(row.get("status"))
        if status == "done":
            return self._view(row)
        if status == "waiting_parent_approval":
            raise SubagentStateError(
                f"cannot close {row['name']}: approve/reject the pending approval or cancel it first")
        if status in ACTIVE_STATES:
            raise SubagentStateError(
                f"cannot close {row['name']}: interrupt or cancel the running child first")
        if status not in CLOSABLE_STATES:
            raise SubagentStateError(f"cannot close {row['name']}: status is {status}")
        moment = now_ts()
        self.store.transition(
            str(row["id"]),
            CLOSABLE_STATES,
            "done",
            fields={"ended_at": row.get("ended_at") or moment, "waiting_since": None},
            audit={
                "action": "close",
                "actor": str(actor or "parent"),
                "subagent_id": str(row["id"]),
                "agent_name": str(row["name"]),
                "detail": {"previous_status": status, "reason": clip_text(reason, 400)},
            },
        )
        self._notify(str(row["id"]))
        return self._view(self.store.get_subagent(str(row["id"])) or row)

    # ------------------------------------------------------------------
    # Steering / pause / interrupt / cancel
    # ------------------------------------------------------------------

    def send_message(
        self,
        agent_ref: str,
        text: str,
        *,
        actor: str = "parent",
        continue_child: bool = False,
    ) -> Dict[str, Any]:
        """Steer a running child, or queue a message for its next attempt."""
        message_text = str(text or "").strip()
        if not message_text:
            raise SubagentError("message text is required", code=ERR_VALIDATION)
        message_text = clip_text(message_text, 4000)
        row = self.store.require_subagent(agent_ref)
        agent_id = str(row["id"])
        name = str(row["name"])
        status = str(row["status"])
        if status == "rejected" and continue_child:
            view = self.continue_child(agent_id, feedback=message_text, actor=actor)
            return {"subagent": view, "delivered": True, "continued": True, "message": None}
        if status in {"approved", "done", "cancelled"}:
            raise SubagentStateError(
                f"cannot message {name}: status is {status}")
        message = self.store.add_message(
            subagent_id=agent_id,
            agent_name=name,
            direction="parent_to_child",
            kind="steer",
            text=message_text,
        )
        delivered = False
        if status in {"queued", "running", "waiting"}:
            control = self._controls.get(agent_id)
            if control is not None:
                control.push_steer(message_text, message_id=int(message["id"]))
                delivered = True
                action = "message.steer"
            else:
                # Worker not started yet / control missing: leave it queued in
                # the DB; the next attempt picks it up from pending messages.
                action = "message.queued"
        else:
            action = "message.queued"
        self.store.add_audit(
            action,
            actor=str(actor or "parent"),
            subagent_id=agent_id,
            agent_name=name,
            detail={
                "message_id": int(message["id"]),
                "status": status,
                "text_preview": clip_text(message_text, 280),
                "delivered": delivered,
            },
        )
        updated = self.store.get_subagent(agent_id) or row
        return {
            "subagent": self._view(updated),
            "message": message,
            "delivered": delivered,
            "continued": False,
        }

    def pause(self, agent_ref: str, *, actor: str = "parent") -> Dict[str, Any]:
        row = self.store.require_subagent(agent_ref)
        status = str(row.get("status"))
        if status == "waiting":
            return self._view(row)
        if status != "running":
            raise SubagentStateError(
                f"cannot pause {row['name']}: status is {status} (only running can pause)")
        control = self._controls.get(str(row["id"]))
        if control is not None:
            control.pause()
        changed = self.store.transition(
            str(row["id"]),
            ("running",),
            "waiting",
            fields={"waiting_since": now_ts()},
            audit={
                "action": "pause",
                "actor": str(actor or "parent"),
                "subagent_id": str(row["id"]),
                "agent_name": str(row["name"]),
                "detail": {},
            },
        )
        if not changed:
            if control is not None:
                control.resume()
            current = self.store.get_subagent(str(row["id"]))
            if current is not None and str(current.get("status")) == "waiting":
                return self._view(current)
            raise SubagentStateError(
                f"cannot pause {row['name']}: it finished before pause took effect")
        self._notify(str(row["id"]))
        return self._view(self.store.get_subagent(str(row["id"])) or row)

    def resume(self, agent_ref: str, *, actor: str = "parent") -> Dict[str, Any]:
        row = self.store.require_subagent(agent_ref)
        status = str(row.get("status"))
        if status == "running":
            return self._view(row)
        if status != "waiting":
            raise SubagentStateError(
                f"cannot resume {row['name']}: status is {status} (only paused/waiting can resume)")
        control = self._controls.get(str(row["id"]))
        if control is not None:
            control.resume()
        changed = self.store.transition(
            str(row["id"]),
            ("waiting",),
            "running",
            fields={"waiting_since": None},
            audit={
                "action": "resume",
                "actor": str(actor or "parent"),
                "subagent_id": str(row["id"]),
                "agent_name": str(row["name"]),
                "detail": {},
            },
        )
        if not changed:
            current = self.store.get_subagent(str(row["id"]))
            if current is not None and str(current.get("status")) == "running":
                return self._view(current)
            raise SubagentStateError(
                f"cannot resume {row['name']}: status changed to "
                f"{current.get('status') if current else 'missing'}")
        self._notify(str(row["id"]))
        return self._view(self.store.get_subagent(str(row["id"])) or row)

    def interrupt(self, agent_ref: str, *, actor: str = "parent", reason: str = "") -> Dict[str, Any]:
        """Stop the current turn (retryable); idempotent."""
        row = self.store.require_subagent(agent_ref)
        status = str(row.get("status"))
        agent_id = str(row["id"])
        name = str(row["name"])
        if status in {"interrupted", "cancelled", "failed", "approved", "rejected", "done"}:
            return self._view(row)
        reason_text = clip_text(str(reason or "").strip() or "interrupted by parent", 400)
        control = self._controls.get(agent_id)
        if control is not None:
            control.interrupt()
        moment = now_ts()
        with self.store.transaction():
            if status == "waiting_parent_approval":
                self.store.withdraw_pending_approvals(
                    agent_id, reason=reason_text, actor=str(actor or "parent"),
                    agent_name=name,
                )
            changed = self.store.transition(
                agent_id,
                ACTIVE_STATES if status in ACTIVE_STATES else (status,),
                "interrupted",
                fields={
                    "ended_at": moment,
                    "waiting_since": None,
                    "error": reason_text,
                },
                audit={
                    "action": "interrupt",
                    "actor": str(actor or "parent"),
                    "subagent_id": agent_id,
                    "agent_name": name,
                    "detail": {"previous_status": status, "reason": reason_text},
                },
            )
        if changed:
            self._notify(agent_id)
            _log.info("subagent %s interrupted (from %s)", name, status)
        return self._view(self.store.get_subagent(agent_id) or row)

    def cancel(self, agent_ref: str, *, actor: str = "parent", reason: str = "") -> Dict[str, Any]:
        """Cancel a child (terminal); idempotent.  Withdraws pending approvals."""
        row = self.store.require_subagent(agent_ref)
        status = str(row.get("status"))
        agent_id = str(row["id"])
        name = str(row["name"])
        if status == "cancelled":
            return self._view(row)
        if status in {"approved", "done"}:
            # Accepted results are not silently retracted by a late cancel.
            return self._view(row)
        reason_text = clip_text(str(reason or "").strip() or "cancelled by parent", 400)
        control = self._controls.get(agent_id)
        if control is not None:
            control.interrupt()
        moment = now_ts()
        with self.store.transaction():
            withdrawn = self.store.withdraw_pending_approvals(
                agent_id, reason=reason_text, actor=str(actor or "parent"), agent_name=name)
            changed = self.store.transition(
                agent_id,
                ("queued", "running", "waiting", "waiting_parent_approval",
                 "rejected", "interrupted", "failed"),
                "cancelled",
                fields={
                    "ended_at": moment,
                    "waiting_since": None,
                    "error": reason_text,
                },
                audit={
                    "action": "cancel",
                    "actor": str(actor or "parent"),
                    "subagent_id": agent_id,
                    "agent_name": name,
                    "detail": {
                        "previous_status": status,
                        "reason": reason_text,
                        "withdrawn_approvals": withdrawn,
                    },
                },
            )
        if changed:
            self._notify(agent_id)
            _log.info("subagent %s cancelled (from %s)", name, status)
        return self._view(self.store.get_subagent(agent_id) or row)

    # ------------------------------------------------------------------
    # Explicit wait / result / queries
    # ------------------------------------------------------------------

    def wait_agent(self, agent_ref: str, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Explicit optional wait: block until the child needs attention or settles.

        Never called implicitly by spawn/send/list.  Returns when the child
        reaches ``waiting_parent_approval`` or any terminal state, or when
        ``timeout`` elapses (default: config ``wait_default_timeout``).
        """
        row = self.store.require_subagent(agent_ref)
        agent_id = str(row["id"])
        if timeout is None:
            timeout = self.config.wait_default_timeout
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            current = self.store.get_subagent(agent_id) or row
            if str(current.get("status")) in SETTLED_STATES:
                view = self._view(current)
                view["timed_out"] = False
                return view
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                view = self._view(current)
                view["timed_out"] = True
                return view
            event = self._waiter(agent_id)
            event.wait(min(remaining, 0.1))
            event.clear()

    def result(self, agent_ref: str) -> Dict[str, Any]:
        """Accepted result or pending-approval status for a child."""
        row = self.store.require_subagent(agent_ref)
        status = str(row.get("status"))
        approval_id = str(row.get("approval_id") or "")
        approval = self.store.get_approval(approval_id) if approval_id else None
        return {
            "agent": str(row.get("name") or ""),
            "id": str(row.get("id") or ""),
            "status": status,
            "accepted": status in {"approved", "done"},
            "result_text": clip_text(row.get("result_text") or "", 4000),
            "result": row.get("result") if isinstance(row.get("result"), dict) else {},
            "requires_human": bool(row.get("requires_human")),
            "approval": self._approval_view(approval) if approval is not None else None,
            "approval_decision": str(row.get("approval_decision") or ""),
            "decided_by": str(row.get("decided_by") or ""),
            "decision_reason": str(row.get("decision_reason") or ""),
            "feedback": str(row.get("feedback") or ""),
            "error": str(row.get("error") or ""),
        }

    def get(
        self,
        agent_ref: str,
        *,
        include_messages: bool = True,
        include_audit: bool = True,
        audit_limit: int = 50,
    ) -> Dict[str, Any]:
        row = self.store.require_subagent(agent_ref)
        agent_id = str(row["id"])
        view = self._view(row)
        payload: Dict[str, Any] = {
            "subagent": view,
            "messages": self.store.list_messages(agent_id) if include_messages else [],
            "audit": self.store.list_audit(agent_id=agent_id, limit=audit_limit)
            if include_audit else [],
        }
        approval = self.store.get_approval(str(row.get("approval_id") or "")) if row.get("approval_id") else None
        payload["approval"] = self._approval_view(approval, subagent=row) if approval else None
        return payload

    def list_agents(
        self,
        *,
        parent_session_id: str = "",
        parent: str = "",
        status: str = "",
        root: str = "",
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        rows = self.store.list_subagents(
            parent_session_id=str(parent_session_id or ""),
            parent=str(parent or ""),
            status=str(status or ""),
            root=str(root or ""),
            limit=limit,
        )
        return [self._view(row) for row in rows]

    def parents(self, rows: Optional[Sequence[Mapping[str, Any]]] = None) -> List[Dict[str, Any]]:
        """Aggregate parent lines for the HUD (parent still working or idle)."""
        source = list(rows) if rows is not None else self.store.list_subagents(limit=2000)
        by_parent: Dict[str, Dict[str, Any]] = {}
        for row in source:
            parent = str(row.get("parent_name") or "")
            entry = by_parent.setdefault(parent, {
                "name": parent,
                "depth": name_depth(parent),
                "root": str(row.get("root_name") or parent.split("/")[0]),
                "children": 0,
                "active_children": 0,
                "waiting_approval": 0,
                "working": False,
            })
            entry["children"] += 1
            status = str(row.get("status") or "")
            if status in ACTIVE_STATES:
                entry["active_children"] += 1
                entry["working"] = True
            if status == "waiting_parent_approval":
                entry["waiting_approval"] += 1
        return sorted(by_parent.values(), key=lambda item: (item["depth"], item["name"]))

    def snapshot(
        self,
        *,
        parent_session_id: str = "",
        parent: str = "",
        status: str = "",
        approval_status: str = "pending",
        include_approvals: bool = True,
    ) -> Dict[str, Any]:
        rows = self.store.list_subagents(
            parent_session_id=str(parent_session_id or ""),
            parent=str(parent or ""),
            status=str(status or ""),
            limit=1000,
        )
        views = [self._view(row) for row in rows]
        approvals = (
            self.list_approvals(
                status=str(approval_status or ""),
                parent_session_id=str(parent_session_id or ""),
            )
            if include_approvals else []
        )
        return {
            "subagents": views,
            "parents": self.parents(rows),
            "approvals": approvals,
            "server_time": now_ts(),
            "capacity": {
                "active": self.store.count_active(),
                "max_active": self.max_active,
                "max_depth": self.max_depth,
            },
            "states": list(STATES),
        }

    def audit(self, *, agent: str = "", action: str = "", limit: int = 100) -> List[Dict[str, Any]]:
        agent_id = ""
        agent_name = ""
        if agent:
            row = self.store.get_subagent(agent)
            if row is not None:
                agent_id = str(row["id"])
                agent_name = str(row["name"])
            else:
                agent_name = str(agent)
        return self.store.list_audit(
            agent_id=agent_id, agent_name=agent_name, action=str(action or ""), limit=limit)

    # ------------------------------------------------------------------
    # Parent conversation while children run
    # ------------------------------------------------------------------

    def parent_message(
        self,
        parent_session_id: str,
        text: str,
        *,
        session_log: Any = None,
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Record a message the parent session received while children run.

        The manager never blocks the parent turn: this only writes the parent
        inbox row (+ the parent's own ``SessionLog`` when supplied) and audit.
        A caller can therefore keep appending user/assistant messages to the
        parent session while any number of children execute.
        """
        message_text = str(text or "").strip()
        if not message_text:
            raise SubagentError("parent message text is required", code=ERR_VALIDATION)
        message_text = clip_text(message_text, 8000)
        session_id = str(parent_session_id or "")
        record = self.store.add_parent_message(
            session_id, message_text, meta=dict(metadata or {}))
        audit_detail: Dict[str, Any] = {
            "message_id": record["id"],
            "parent_session_id": session_id,
            "text_preview": clip_text(message_text, 280),
        }
        if session_log is not None:
            try:
                appended = session_log.append(
                    "message/user",
                    {"message_id": f"msg_{uuid.uuid4().hex[:12]}", "text": message_text},
                    actor="user",
                )
                audit_detail["session_appended"] = bool(appended)
            except Exception as exc:  # noqa: BLE001 - surface, don't lose the message
                audit_detail["session_error"] = f"{type(exc).__name__}: {exc}"
        self.store.add_audit(
            "parent.message",
            actor="user",
            detail=audit_detail,
        )
        record["session_appended"] = bool(audit_detail.get("session_appended"))
        return record

    def list_parent_messages(self, parent_session_id: str = "", *, limit: int = 100) -> List[Dict[str, Any]]:
        return self.store.list_parent_messages(str(parent_session_id or ""), limit=limit)

    # ------------------------------------------------------------------
    # Internal waiter registry
    # ------------------------------------------------------------------

    def _waiter(self, agent_id: str) -> threading.Event:
        with self._lock:
            event = self._waiters.get(agent_id)
            if event is None:
                event = threading.Event()
                self._waiters[agent_id] = event
            return event

    def _notify(self, agent_id: str) -> None:
        with self._lock:
            event = self._waiters.get(agent_id)
        if event is not None:
            event.set()


__all__ = [
    "SubagentManager",
    "live_owner_ids",
    "reset_live_owners",
]
