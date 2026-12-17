"""Rate / cost / token / turn budgets + kill switch / cancel tokens.

* **Usage ledger**: append-only ``<workspace>/state/safety/usage.jsonl``.  Every
  call/token/turn/cost/subagent event carries ``job_id``, ``tree_id`` and
  ``principal_id`` so limits can be evaluated per job, per agent and per
  subagent tree (the tree total includes all descendants).
* **Enforcement**: hard caps deny (``effect="deny"``); a configurable soft
  ratio returns ``effect="ask"`` (approval required) before the hard cap; an
  explicit approval can bypass only the soft threshold, never the hard cap.
* **Kill switch**: ``<workspace>/state/safety/kill_switch.json``.  A corrupt
  file is treated as *engaged* (fail closed).  Per-job / per-agent cancel
  tokens live in ``state/safety/cancel.json``.  Runners/hooks should call
  :meth:`KillSwitch.check` (or use :class:`BudgetGuard`) before each step.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from . import audit as _audit
from . import policy as _policy

try:
    import fcntl as _fcntl
except Exception:  # pragma: no cover - Windows
    _fcntl = None  # type: ignore[assignment]

USAGE_RELATIVE = "state/safety/usage.jsonl"
KILL_SWITCH_RELATIVE = "state/safety/kill_switch.json"
CANCEL_RELATIVE = "state/safety/cancel.json"
DEFAULT_KILL_FILE_ENV = "PARTNER_SAFETY_KILL_FILE"

_TOOL_KINDS = ("tool_call", "turn", "tokens", "cost_usd", "subagent")
_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock(path: Path) -> threading.RLock:
    key = str(path)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


class _FileLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._tlock = _thread_lock(path)
        self._handle = None

    def __enter__(self) -> "_FileLock":
        self._tlock.acquire()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if _fcntl is not None:
            try:
                self._handle = open(self.path, "a+", encoding="utf-8")
                _fcntl.flock(self._handle.fileno(), _fcntl.LOCK_EX)
            except OSError:
                if self._handle is not None:
                    try:
                        self._handle.close()
                    except OSError:
                        pass
                self._handle = None
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._handle is not None:
            try:
                _fcntl.flock(self._handle.fileno(), _fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None
        self._tlock.release()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _audit_event(audit: Any, event_type: str, payload: Mapping[str, Any], *, actor: str = "safety") -> None:
    if audit is None:
        return
    try:
        audit.append(event_type, actor=actor, principal=actor, payload=dict(payload))
    except Exception:  # noqa: BLE001 - audit transport errors surface via verify/status
        pass


# ---------------------------------------------------------------------------
# Kill switch / cancel tokens
# ---------------------------------------------------------------------------


class KillSwitch:
    """Workspace kill switch + per-scope cancel tokens (fail closed)."""

    def __init__(self, workspace: str | Path, *,
                 config: Mapping[str, Any] | None = None,
                 audit: _audit.AuditLog | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        cfg = dict(config or {})
        ks_cfg = cfg.get("kill_switch") or {}
        env_override = os.environ.get(DEFAULT_KILL_FILE_ENV, "").strip()
        raw_path = env_override or str(ks_cfg.get("path") or KILL_SWITCH_RELATIVE)
        candidate = Path(raw_path).expanduser()
        self.path = candidate if candidate.is_absolute() else (self.workspace / candidate)
        self.cancel_path = self.workspace / CANCEL_RELATIVE
        self.audit = audit

    # -- kill switch --------------------------------------------------------

    def _read_state(self) -> tuple[dict[str, Any], bool]:
        """Return ``(state, corrupt)``; corrupt/unreadable -> treated as engaged."""
        if not self.path.exists():
            return {"engaged": False, "reason": "", "by": "", "at": "", "scope": "global"}, False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"engaged": True, "reason": "kill switch state unreadable/corrupt (fail closed)",
                    "by": "system", "at": "", "scope": "global"}, True
        if not isinstance(raw, Mapping):
            return {"engaged": True, "reason": "kill switch state invalid (fail closed)",
                    "by": "system", "at": "", "scope": "global"}, True
        engaged = bool(raw.get("engaged"))
        return {
            "engaged": engaged,
            "reason": str(raw.get("reason") or ""),
            "by": str(raw.get("by") or ""),
            "at": str(raw.get("at") or ""),
            "scope": str(raw.get("scope") or "global"),
        }, False

    def engage(self, *, reason: str = "", by: str = "operator", scope: str = "global") -> dict[str, Any]:
        text = str(reason or "").strip() or "emergency stop engaged"
        payload = {"engaged": True, "reason": text[:500], "by": str(by or "operator")[:120],
                   "at": _now_iso(), "scope": str(scope or "global")[:80]}
        with _FileLock(self.path.with_name(self.path.name + ".lock")):
            _atomic_json(self.path, payload)
        _audit_event(self.audit, "safety.kill_switch_engaged", payload, actor=str(by or "operator"))
        return self.status()

    def release(self, *, by: str = "operator", reason: str = "") -> dict[str, Any]:
        payload = {"engaged": False, "reason": str(reason or "")[:500],
                   "by": str(by or "operator")[:120], "at": _now_iso(), "scope": "global"}
        with _FileLock(self.path.with_name(self.path.name + ".lock")):
            _atomic_json(self.path, payload)
        _audit_event(self.audit, "safety.kill_switch_released", payload, actor=str(by or "operator"))
        return self.status()

    def is_engaged(self) -> bool:
        state, _corrupt = self._read_state()
        return bool(state.get("engaged"))

    def status(self) -> dict[str, Any]:
        state, corrupt = self._read_state()
        return {**state, "corrupt": corrupt, "path": str(self.path),
                "cancel_count": len(self._read_cancels()[0].get("scopes", {}))}

    # -- cancel tokens ------------------------------------------------------

    def _read_cancels(self) -> tuple[dict[str, Any], bool]:
        if not self.cancel_path.exists():
            return {"scopes": {}}, False
        try:
            raw = json.loads(self.cancel_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"scopes": {}, "_corrupt": True}, True
        if not isinstance(raw, Mapping) or not isinstance(raw.get("scopes"), Mapping):
            return {"scopes": {}, "_corrupt": True}, True
        return {"scopes": dict(raw.get("scopes") or {})}, False

    def request_cancel(self, scope_id: str, *, reason: str = "", by: str = "operator") -> dict[str, Any]:
        scope = str(scope_id or "").strip()
        if not scope:
            raise ValueError("scope_id is required")
        with _FileLock(self.cancel_path.with_name(self.cancel_path.name + ".lock")):
            state, _corrupt = self._read_cancels()
            scopes = dict(state.get("scopes") or {})
            scopes[scope] = {"reason": str(reason or "cancelled")[:500], "by": str(by or "operator")[:120],
                             "at": _now_iso()}
            _atomic_json(self.cancel_path, {"scopes": scopes, "updated_at": _now_iso()})
        _audit_event(self.audit, "safety.cancel_requested",
                     {"scope_id": scope, "reason": str(reason or "")[:300], "by": str(by or "operator")[:120]},
                     actor=str(by or "operator"))
        return {"ok": True, "scope_id": scope, "cancelled": True}

    def clear_cancel(self, scope_id: str, *, by: str = "operator") -> dict[str, Any]:
        scope = str(scope_id or "").strip()
        with _FileLock(self.cancel_path.with_name(self.cancel_path.name + ".lock")):
            state, _corrupt = self._read_cancels()
            scopes = dict(state.get("scopes") or {})
            removed = scope in scopes
            scopes.pop(scope, None)
            _atomic_json(self.cancel_path, {"scopes": scopes, "updated_at": _now_iso()})
        _audit_event(self.audit, "safety.cancel_cleared", {"scope_id": scope, "removed": removed},
                     actor=str(by or "operator"))
        return {"ok": True, "scope_id": scope, "removed": removed}

    def is_cancelled(self, scope_id: str) -> bool:
        scope = str(scope_id or "").strip()
        if not scope:
            return False
        state, corrupt = self._read_cancels()
        if corrupt:
            return True  # fail closed
        return scope in (state.get("scopes") or {})

    def check(self, scope_id: str = "") -> dict[str, Any]:
        """Return ``{"stopped": bool, "reason": ..., "source": ...}``."""
        state, corrupt = self._read_state()
        if state.get("engaged"):
            return {"stopped": True, "source": "kill_switch", "corrupt": corrupt,
                    "reason": state.get("reason") or "emergency stop engaged"}
        scope = str(scope_id or "").strip()
        if scope:
            cancels, cancel_corrupt = self._read_cancels()
            if cancel_corrupt:
                return {"stopped": True, "source": "cancel_token", "corrupt": True,
                        "reason": "cancel state unreadable/corrupt (fail closed)"}
            entry = (cancels.get("scopes") or {}).get(scope)
            if entry is not None:
                return {"stopped": True, "source": "cancel_token", "corrupt": False,
                        "reason": str((entry or {}).get("reason") or "cancelled")}
        return {"stopped": False, "source": "", "corrupt": corrupt, "reason": ""}


# ---------------------------------------------------------------------------
# Budget decisions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BudgetDecision:
    kind: str
    amount: float
    effect: str  # "allow" | "deny" | "ask"
    reason: str = ""
    rule: str = ""
    used: float = 0.0
    limit: float | None = None
    remaining: float | None = None
    scope: str = ""
    requires_approval: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return self.effect == "allow"

    @property
    def denied(self) -> bool:
        return self.effect == "deny"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "amount": self.amount,
            "effect": self.effect,
            "allowed": self.allowed,
            "requires_approval": bool(self.requires_approval or self.effect == "ask"),
            "reason": self.reason,
            "rule": self.rule,
            "used": self.used,
            "limit": self.limit,
            "remaining": self.remaining,
            "scope": self.scope,
            "metadata": dict(self.metadata),
        }


_KIND_LIMITS: dict[str, tuple[tuple[str, str], ...]] = {
    # kind -> ((scope, limit key), ...)
    "tool_call": (("job", "max_tool_calls_per_job"), ("agent", "max_tool_calls_per_agent"),
                  ("tree", "max_tool_calls_per_tree")),
    "turn": (("job", "max_turns_per_job"),),
    "tokens": (("job", "max_tokens_per_job"), ("tree", "max_tokens_per_tree")),
    "cost_usd": (("job", "max_cost_usd_per_job"), ("tree", "max_cost_usd_per_tree")),
    "subagent": (("agent", "max_children_per_agent"), ("tree", "max_children_per_tree")),
}


class BudgetManager:
    """Enforce configured caps and record usage in the append-only ledger."""

    def __init__(self, workspace: str | Path, *,
                 config: Mapping[str, Any] | None = None,
                 audit: _audit.AuditLog | None = None,
                 kill_switch: KillSwitch | None = None,
                 clock: Any = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.config = dict(config) if config is not None else _policy.load_config(self.workspace)
        self.audit = audit
        self.kill_switch = kill_switch
        self.path = self.workspace / USAGE_RELATIVE
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._clock = clock or (lambda: time.time())
        self.limits = dict((self.config.get("budget") or {}))
        self._seen_ids: set[str] = set()
        self._lock = threading.RLock()

    # -- ledger -------------------------------------------------------------

    def _load_events(self) -> tuple[list[dict[str, Any]], int]:
        if not self.path.exists():
            return [], 0
        events: list[dict[str, Any]] = []
        corrupt = 0
        try:
            for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except ValueError:
                    corrupt += 1
                    continue
                if isinstance(value, dict):
                    events.append(value)
                    event_id = str(value.get("id") or "")
                    if event_id:
                        self._seen_ids.add(event_id)
                else:
                    corrupt += 1
        except OSError:
            corrupt += 1
        return events, corrupt

    def _scope_usage(self, events: list[dict[str, Any]], kind: str, *,
                     job_id: str = "", tree_id: str = "", agent_id: str = "") -> dict[str, float]:
        usage = {"job": 0.0, "tree": 0.0, "agent": 0.0}
        for event in events:
            if str(event.get("kind") or "") != kind:
                continue
            try:
                amount = float(event.get("amount") or 0.0)
            except (TypeError, ValueError):
                amount = 0.0
            if job_id and str(event.get("job_id") or "") == job_id:
                usage["job"] += amount
            if tree_id and str(event.get("tree_id") or "") == tree_id:
                usage["tree"] += amount
            if agent_id and str(event.get("principal_id") or "") == agent_id:
                usage["agent"] += amount
        return usage

    def usage(self, *, kind: str | None = None, job_id: str = "", tree_id: str = "",
              principal_id: str = "") -> dict[str, float]:
        events, _corrupt = self._load_events()
        totals: dict[str, float] = {}
        for event in events:
            if kind and str(event.get("kind") or "") != kind:
                continue
            matches = False
            if job_id and str(event.get("job_id") or "") == job_id:
                matches = True
            if tree_id and str(event.get("tree_id") or "") == tree_id:
                matches = True
            if principal_id and str(event.get("principal_id") or "") == principal_id:
                matches = True
            if not (job_id or tree_id or principal_id):
                matches = True
            if not matches:
                continue
            event_kind = str(event.get("kind") or "unknown")
            try:
                totals[event_kind] = totals.get(event_kind, 0.0) + float(event.get("amount") or 0.0)
            except (TypeError, ValueError):
                continue
        return totals

    # -- check / charge -----------------------------------------------------

    def _limit_value(self, key: str) -> float | None:
        value = self.limits.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0  # invalid limit -> fail closed
        return float(value)

    def _audit_decision(self, decision: BudgetDecision, *, job_id: str, tree_id: str,
                        principal_id: str, source: str = "") -> None:
        if self.audit is None or decision.effect == "allow":
            return
        event_type = "safety.budget_denied" if decision.effect == "deny" else "safety.budget_approval_required"
        _audit_event(self.audit, event_type, {
            "kind": decision.kind, "amount": decision.amount, "effect": decision.effect,
            "rule": decision.rule, "reason": decision.reason, "used": decision.used,
            "limit": decision.limit, "remaining": decision.remaining, "scope": decision.scope,
            "job_id": job_id, "tree_id": tree_id, "principal_id": principal_id,
            "source": source,
        }, actor=principal_id or "safety")

    def check(
        self,
        kind: str,
        amount: float = 1,
        *,
        job_id: str = "",
        tree_id: str = "",
        principal_id: str = "",
        agent_id: str = "",
        depth: int | None = None,
        approval_granted: bool = False,
        source: str = "",
    ) -> BudgetDecision:
        """Check a prospective usage increment without recording it."""
        kind = str(kind or "")
        try:
            amount_f = float(amount)
        except (TypeError, ValueError):
            return BudgetDecision(kind, 0.0, "deny", "amount must be numeric",
                                  "budget_invalid_amount")
        if amount_f < 0:
            return BudgetDecision(kind, amount_f, "deny", "amount must be non-negative",
                                  "budget_invalid_amount")
        if kind not in _KIND_LIMITS:
            return BudgetDecision(kind, amount_f, "deny",
                                  f"unknown budget kind: {kind!r}", "budget_unknown_kind")
        if not bool(self.limits.get("enabled", True)):
            return BudgetDecision(kind, amount_f, "allow", "budget checks disabled by config",
                                  "budget_disabled")
        scope_ids = {"job": "", "tree": "", "agent": ""}
        if job_id:
            scope_ids["job"] = str(job_id)
        if tree_id:
            scope_ids["tree"] = str(tree_id)
        if kind in ("subagent", "tool_call"):
            scope_ids["agent"] = str(agent_id or principal_id or "")
        if kind == "subagent":
            if not scope_ids["agent"]:
                return BudgetDecision(kind, amount_f, "deny",
                                      "subagent budget check needs an agent/principal scope",
                                      "budget_scope_missing")
            max_depth = int(self.limits.get("max_depth", 2))
            if depth is not None and int(depth) > max_depth:
                return BudgetDecision(kind, amount_f, "deny",
                                      f"subagent depth {depth} exceeds max_depth {max_depth}",
                                      "subagent_depth_exceeded", scope="agent",
                                      metadata={"depth": int(depth), "max_depth": max_depth})
        elif kind == "tokens":
            if not (scope_ids["job"] or scope_ids["tree"]):
                return BudgetDecision(kind, amount_f, "deny",
                                      "token budget check needs job_id or tree_id",
                                      "budget_scope_missing")
        elif kind == "cost_usd":
            if not (scope_ids["job"] or scope_ids["tree"]):
                return BudgetDecision(kind, amount_f, "deny",
                                      "cost budget check needs job_id or tree_id",
                                      "budget_scope_missing")
        elif kind in ("tool_call", "turn"):
            if not (scope_ids["job"] or scope_ids["tree"] or scope_ids["agent"]):
                return BudgetDecision(kind, amount_f, "deny",
                                      f"{kind} budget check needs job/tree/agent scope",
                                      "budget_scope_missing")
        # Kill switch / cancel token always wins.
        if self.kill_switch is not None:
            stop = self.kill_switch.check(scope_id=str(job_id or agent_id or principal_id or ""))
            if stop.get("stopped"):
                return BudgetDecision(kind, amount_f, "deny",
                                      f"stopped by {stop.get('source')}: {stop.get('reason')}",
                                      str(stop.get("source") or "kill_switch"),
                                      metadata={"source": stop.get("source", "kill_switch")})
        events, corrupt = self._load_events()
        if corrupt:
            return BudgetDecision(kind, amount_f, "deny",
                                  f"usage ledger has {corrupt} unreadable line(s); fail closed",
                                  "budget_ledger_corrupt")
        usage = self._scope_usage(events, kind, job_id=scope_ids["job"],
                                  tree_id=scope_ids["tree"], agent_id=scope_ids["agent"])
        ratio = float(self.limits.get("approval_threshold_ratio", 0.9) or 0.9)
        soft_hit: dict[str, Any] | None = None
        hard_hit: dict[str, Any] | None = None
        for scope_name, limit_key in _KIND_LIMITS[kind]:
            scope_id = scope_ids.get(scope_name) or ""
            if not scope_id:
                continue
            limit = self._limit_value(limit_key)
            if limit is None:
                continue
            used = usage.get(scope_name, 0.0)
            projected = used + amount_f
            remaining = max(0.0, limit - used)
            if projected > limit:
                hard_hit = {"scope": f"{scope_name}:{scope_id}", "limit_key": limit_key,
                            "limit": limit, "used": used, "remaining": max(0.0, limit - used)}
                break
            if limit > 0 and ratio < 1.0 and not approval_granted:
                if projected > ratio * limit or used >= ratio * limit:
                    if soft_hit is None:
                        soft_hit = {"scope": f"{scope_name}:{scope_id}", "limit_key": limit_key,
                                    "limit": limit, "used": used,
                                    "remaining": max(0.0, limit - used)}
        if hard_hit is not None:
            decision = BudgetDecision(
                kind, amount_f, "deny",
                f"{kind} budget exceeded for {hard_hit['scope']}: "
                f"used={hard_hit['used']:g} + {amount_f:g} > limit={hard_hit['limit']:g}",
                f"budget_exceeded:{kind}:{hard_hit['scope']}", used=hard_hit["used"],
                limit=hard_hit["limit"], remaining=0.0, scope=hard_hit["scope"],
                metadata={"limit_key": hard_hit["limit_key"]},
            )
            self._audit_decision(decision, job_id=job_id, tree_id=tree_id,
                                 principal_id=principal_id, source=source)
            return decision
        if soft_hit is not None:
            decision = BudgetDecision(
                kind, amount_f, "ask",
                f"{kind} budget at approval threshold for {soft_hit['scope']}: "
                f"used={soft_hit['used']:g} limit={soft_hit['limit']:g} "
                f"(ratio={ratio:g})",
                f"budget_approval_required:{kind}:{soft_hit['scope']}",
                used=soft_hit["used"], limit=soft_hit["limit"],
                remaining=max(0.0, soft_hit["limit"] - soft_hit["used"]),
                scope=soft_hit["scope"], requires_approval=True,
                metadata={"limit_key": soft_hit["limit_key"], "ratio": ratio},
            )
            self._audit_decision(decision, job_id=job_id, tree_id=tree_id,
                                 principal_id=principal_id, source=source)
            return decision
        # Report the tightest remaining cap for visibility.
        tightest_scope = ""
        tightest_limit: float | None = None
        tightest_remaining: float | None = None
        for scope_name, limit_key in _KIND_LIMITS[kind]:
            scope_id = scope_ids.get(scope_name) or ""
            if not scope_id:
                continue
            limit = self._limit_value(limit_key)
            if limit is None:
                continue
            used = usage.get(scope_name, 0.0)
            remaining = max(0.0, limit - used)
            if tightest_remaining is None or remaining < tightest_remaining:
                tightest_scope = f"{scope_name}:{scope_id}"
                tightest_limit = limit
                tightest_remaining = remaining
        projected_scope = ""
        projected_used = 0.0
        for scope_name, limit_key in _KIND_LIMITS[kind]:
            scope_id = scope_ids.get(scope_name) or ""
            if scope_id:
                projected_scope = f"{scope_name}:{scope_id}"
                projected_used = usage.get(scope_name, 0.0)
                if tightest_remaining is not None:
                    break
        return BudgetDecision(
            kind, amount_f, "allow",
            "budget approved (user approval)" if approval_granted else "",
            "budget_approved" if approval_granted else "budget_allowed",
            used=projected_used, limit=tightest_limit, remaining=tightest_remaining,
            scope=tightest_scope or projected_scope,
            metadata={"limit_key": None} if tightest_limit is None else {},
        )

    def record(
        self,
        kind: str,
        amount: float = 1,
        *,
        job_id: str = "",
        tree_id: str = "",
        principal_id: str = "",
        parent_id: str = "",
        depth: int = 0,
        source: str = "",
        meta: Mapping[str, Any] | None = None,
        event_id: str = "",
    ) -> dict[str, Any]:
        """Append one usage event (idempotent when ``event_id`` is supplied)."""
        kind = str(kind or "")
        if kind not in _KIND_LIMITS:
            raise ValueError(f"unknown budget kind: {kind!r}")
        try:
            amount_f = float(amount)
        except (TypeError, ValueError) as exc:
            raise ValueError("amount must be numeric") from exc
        if amount_f < 0:
            raise ValueError("amount must be non-negative")
        with self._lock:
            events, _corrupt = self._load_events()
            if event_id and event_id in self._seen_ids:
                for event in events:
                    if str(event.get("id") or "") == event_id:
                        return {**event, "_deduplicated": True}
            generated = event_id or ("u_" + hashlib.sha256(
                f"{self._clock()}{kind}{amount_f}{job_id}{tree_id}{principal_id}{source}".encode("utf-8")
            ).hexdigest()[:16])
            event = {
                "schema": 1,
                "id": generated,
                "ts": _now_iso(),
                "ts_epoch": float(self._clock()),
                "kind": kind,
                "amount": amount_f,
                "job_id": str(job_id or ""),
                "tree_id": str(tree_id or ""),
                "principal_id": str(principal_id or ""),
                "parent_id": str(parent_id or ""),
                "depth": int(depth or 0),
                "source": str(source or ""),
                "meta": dict(meta or {}),
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with _FileLock(self.lock_path):
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                    handle.flush()
                    try:
                        os.fsync(handle.fileno())
                    except OSError:
                        pass
            self._seen_ids.add(generated)
            return event

    def charge(self, kind: str, amount: float = 1, **kwargs: Any) -> BudgetDecision:
        """Check then record atomically (best effort; idempotent via ``event_id``)."""
        event_id = str(kwargs.get("event_id", "") or "")
        check_keys = ("job_id", "tree_id", "principal_id", "agent_id", "depth",
                      "approval_granted", "source")
        check_kwargs = {key: kwargs[key] for key in check_keys if key in kwargs}
        decision = self.check(kind, amount, **check_kwargs)
        if not decision.allowed:
            return decision
        record_kwargs = {key: kwargs.get(key) for key in (
            "job_id", "tree_id", "principal_id", "parent_id", "depth", "source", "meta")}
        record_kwargs = {key: value for key, value in record_kwargs.items() if value not in (None, "")}
        event = self.record(kind, amount, event_id=event_id, **record_kwargs)
        return replace(decision, metadata={**decision.metadata, "recorded": True,
                                           "event_id": event.get("id", ""),
                                           "deduplicated": bool(event.get("_deduplicated"))})

    def consume(self, kind: str, amount: float = 1, **kwargs: Any) -> BudgetDecision:
        return self.charge(kind, amount, **kwargs)

    # -- status -------------------------------------------------------------

    def snapshot(self, *, job_id: str = "", tree_id: str = "", principal_id: str = "") -> dict[str, Any]:
        events, corrupt = self._load_events()
        totals: dict[str, float] = {}
        for event in events:
            kind = str(event.get("kind") or "unknown")
            try:
                totals[kind] = totals.get(kind, 0.0) + float(event.get("amount") or 0.0)
            except (TypeError, ValueError):
                continue
        scoped: dict[str, Any] = {"job_id": job_id, "tree_id": tree_id, "principal_id": principal_id}
        usage: dict[str, dict[str, float]] = {}
        for kind in _KIND_LIMITS:
            usage[kind] = self._scope_usage(events, kind, job_id=job_id,
                                            tree_id=tree_id, agent_id=principal_id)
        limits = {key: self.limits.get(key) for key in (
            "max_tool_calls_per_job", "max_tool_calls_per_agent", "max_tool_calls_per_tree",
            "max_turns_per_job", "max_tokens_per_job", "max_tokens_per_tree",
            "max_cost_usd_per_job", "max_cost_usd_per_tree", "max_children_per_agent",
            "max_children_per_tree", "max_depth", "approval_threshold_ratio",
            "cost_per_1k_tokens_usd",
        )}
        remaining: dict[str, dict[str, float | None]] = {}
        for kind, pairs in _KIND_LIMITS.items():
            remaining[kind] = {}
            for scope_name, limit_key in pairs:
                scope_id = job_id if scope_name == "job" else (tree_id if scope_name == "tree" else principal_id)
                if not scope_id:
                    continue
                limit = self._limit_value(limit_key)
                used = usage[kind].get(scope_name, 0.0)
                remaining[kind][f"{scope_name}:{scope_id}"] = (
                    None if limit is None else max(0.0, limit - used))
        kill = self.kill_switch.status() if self.kill_switch is not None else None
        return {
            "scope": scoped,
            "usage": usage,
            "totals": totals,
            "limits": limits,
            "remaining": remaining,
            "events": len(events),
            "ledger_corrupt_lines": corrupt,
            "ledger_path": str(self.path),
            "kill_switch": kill,
        }

    def summary(self, **kwargs: Any) -> dict[str, Any]:
        return self.snapshot(**kwargs)


# ---------------------------------------------------------------------------
# Pipeline hooks
# ---------------------------------------------------------------------------


def budget_hooks(
    manager: BudgetManager,
    *,
    principal_id: str = "",
    job_id: str = "",
    tree_id: str = "",
    agent_id: str = "",
    record_result_tokens: bool = False,
) -> dict[str, list[Any]]:
    """Return ``{"pre": [BudgetGuard], "post": [BudgetUsagePostHook]}``."""
    return {
        "pre": [BudgetGuard(manager, principal_id=principal_id, job_id=job_id,
                            tree_id=tree_id, agent_id=agent_id)],
        "post": [BudgetUsagePostHook(manager, principal_id=principal_id, job_id=job_id,
                                     tree_id=tree_id, agent_id=agent_id,
                                     record_result_tokens=record_result_tokens)],
    }


class BudgetGuard:
    """Pre-hook: kill switch / cancel token + tool-call budget check."""

    stage = "pre"

    def __init__(self, manager: BudgetManager, *, principal_id: str = "", job_id: str = "",
                 tree_id: str = "", agent_id: str = "") -> None:
        self.manager = manager
        self.principal_id = principal_id
        self.job_id = job_id
        self.tree_id = tree_id
        self.agent_id = agent_id

    def _scopes(self, ctx: Mapping[str, Any] | None = None) -> dict[str, str]:
        ctx = dict(ctx or {})
        return {
            "job_id": self.job_id or str(ctx.get("job_id") or ""),
            "tree_id": self.tree_id or str(ctx.get("tree_id") or ""),
            "principal_id": self.agent_id or self.principal_id or str(ctx.get("principal_id") or ""),
        }

    async def __call__(self, call: Any, ctx: dict[str, Any], next: Any) -> Any:
        scopes = self._scopes(ctx)
        stop = self.manager.kill_switch.check(scope_id=scopes["job_id"] or scopes["principal_id"]) \
            if self.manager.kill_switch is not None else {"stopped": False}
        if stop.get("stopped"):
            reason = f"stopped by {stop.get('source')}: {stop.get('reason')}"
            _audit_event(self.manager.audit, "safety.tool_blocked", {
                "tool": str(getattr(call, "name", "") or ""),
                "job_id": scopes["job_id"], "principal_id": scopes["principal_id"],
                "rule": str(stop.get("source") or "kill_switch"), "reason": reason,
            }, actor=scopes["principal_id"] or "safety")
            return self._outcome("deny", reason)
        decision = self.manager.check("tool_call", 1, **scopes,
                                      source=str(getattr(call, "name", "") or "tool"))
        if decision.denied:
            return self._outcome("deny", decision.reason)
        if decision.effect == "ask":
            return self._outcome("ask", decision.reason)
        return await next() if next is not None else None

    @staticmethod
    def _outcome(action: str, reason: str) -> Any:
        try:
            from partner.tools.pipeline import HookOutcome
            return HookOutcome(action, reason)
        except Exception:  # noqa: BLE001 - usable outside the pipeline package
            return {"action": action, "reason": reason}


class BudgetUsagePostHook:
    """Post-hook: record one tool_call (and optional token usage) after execution."""

    stage = "post"

    def __init__(self, manager: BudgetManager, *, principal_id: str = "", job_id: str = "",
                 tree_id: str = "", agent_id: str = "", record_result_tokens: bool = False) -> None:
        self.manager = manager
        self.principal_id = principal_id
        self.job_id = job_id
        self.tree_id = tree_id
        self.agent_id = agent_id
        self.record_result_tokens = record_result_tokens

    def _scopes(self, ctx: Mapping[str, Any] | None = None) -> dict[str, str]:
        ctx = dict(ctx or {})
        return {
            "job_id": self.job_id or str(ctx.get("job_id") or ""),
            "tree_id": self.tree_id or str(ctx.get("tree_id") or ""),
            "principal_id": self.agent_id or self.principal_id or str(ctx.get("principal_id") or ""),
        }

    async def __call__(self, call: Any, result: Any, ctx: dict[str, Any], next: Any) -> Any:
        processed = await next() if next is not None else result
        scopes = self._scopes(ctx)
        event_id = str(getattr(call, "call_id", "") or "")
        try:
            self.manager.record(
                "tool_call", 1,
                event_id=("tc_" + event_id) if event_id else "",
                source=str(getattr(call, "name", "") or "tool"), **scopes,
            )
            if self.record_result_tokens:
                meta = getattr(processed, "meta", None) or {}
                usage = meta.get("usage") if isinstance(meta, dict) else None
                tokens = 0
                if isinstance(usage, dict):
                    try:
                        tokens = int(usage.get("total_tokens") or usage.get("tokens") or 0)
                    except (TypeError, ValueError):
                        tokens = 0
                if tokens > 0:
                    self.manager.record("tokens", tokens, source="tool_result",
                                        event_id=("tok_" + event_id) if event_id else "", **scopes)
        except Exception:  # noqa: BLE001 - accounting failure must not break the tool result
            pass
        return processed


__all__ = [
    "BudgetDecision",
    "BudgetGuard",
    "BudgetManager",
    "BudgetUsagePostHook",
    "CANCEL_RELATIVE",
    "KillSwitch",
    "USAGE_RELATIVE",
    "budget_hooks",
]
