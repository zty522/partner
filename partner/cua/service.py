"""Durable, thread-safe Computer Use service: approvals, bridge protocol, audit.

State lives under ``<workspace>/state/cua/`` and is shared process-wide per
workspace so a blocking tool call, the web approval route and a bridge long-poll
can wake each other through one condition variable.

Security invariants:
* default-off config + app allowlist;
* every action is pending approval; only a web-session approval moves it on;
* bridge tokens can only register/heartbeat/poll/submit results, never approve;
* timeout, cancel and missing heartbeats terminate fail-closed;
* audit records carry params digest (not raw secrets), result text, screenshot
  sha256, model fingerprint and elapsed time; raw params stay local for dispatch.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from contextlib import contextmanager

try:
    import fcntl
except Exception:  # pragma: no cover - non-POSIX fallback
    fcntl = None
import uuid
from pathlib import Path
from typing import Any, Mapping

from .config import load_config, validate_action
from .errors import CuaError
from .redact import (decode_screenshot_base64, params_digest, redact_text,
                     sanitize_screenshot, summarise_params)
from .config import cua_enabled

_log = logging.getLogger("partner.cua.service")

_SERVICES: dict[str, "CuaService"] = {}
_SERVICES_LOCK = threading.Lock()


def _now() -> float:
    return time.time()


def _replace_with_retry(src: Path, dst: Path, *, attempts: int = 40) -> None:
    """``os.replace`` with retries for transient Windows sharing errors.

    The web process, the executor and the bridge each read ``state.json``; a
    reader holding the target open makes ``os.replace`` fail with
    ``PermissionError`` (WinError 5/32) on Windows.  Retrying briefly lets the
    reader close the handle instead of failing an approval.
    """
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.01 if attempt < 10 else 0.05)


def _action_id() -> str:
    return "act_" + uuid.uuid4().hex[:12]


class CuaService:
    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.state_dir = self.workspace / "state" / "cua"
        self.state_path = self.state_dir / "state.json"
        from .config import config_path as _config_path
        self.config_path = _config_path(self.workspace)
        self.audit_path = self.state_dir / "audit.jsonl"
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._state = self._load()

    # -- persistence --------------------------------------------------------
    @contextmanager
    def _state_file_lock(self):
        """Cross-process advisory lock for load-modify-persist sections."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_dir / "state.lock"
        handle = open(lock_path, "a+")
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()

    def _load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        raw.setdefault("schema_version", 1)
        raw.setdefault("pairing_tokens", {})
        raw.setdefault("bridge", None)
        raw.setdefault("actions", {})
        return raw

    def _reload_locked(self) -> None:
        """Reload the on-disk state (web/executor/bridge are separate processes).

        Caller must hold ``self._lock``/``self._cond``.  Mutations always persist
        before returning; re-reading here lets the executor's approval wait see a
        web approval and lets the web/bridge see executor-created actions.
        """
        if not self.state_path.is_file():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        raw.setdefault("schema_version", 1)
        raw.setdefault("pairing_tokens", {})
        raw.setdefault("bridge", None)
        raw.setdefault("actions", {})
        self._state = raw

    def _persist(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(f".{self.state_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        payload = json.dumps(self._state, ensure_ascii=False, indent=1)
        try:
            tmp.write_text(payload, encoding="utf-8")
            _replace_with_retry(tmp, self.state_path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    # -- audit / ledger -----------------------------------------------------
    def _audit(self, event: str, action: Mapping[str, Any] | None = None, *,
               extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        action = action or {}
        row: dict[str, Any] = {
            "ts": _now(),
            "event": event,
            "action_id": str(action.get("action_id") or (extra or {}).get("action_id") or ""),
            "app": str(action.get("app") or ""),
            "session_id": str(action.get("session_id") or ""),
            "action": str(action.get("action") or ""),
            "status": str(action.get("status") or (extra or {}).get("status") or ""),
            "params_summary": action.get("params_summary") or {},
            "params_digest": str(action.get("params_digest") or ""),
            "result": redact_text(action.get("result") or "", limit=2000),
            "error": redact_text(action.get("error") or "", limit=500),
            "screenshot_sha256": str((action.get("screenshot") or {}).get("sha256") or ""),
            "model_fingerprint": str(action.get("model_fingerprint") or "unknown"),
            "elapsed_ms": int(action.get("elapsed_ms") or 0),
            "decided_by": str(action.get("decided_by") or ""),
            "reason": redact_text(action.get("reason") or "", limit=300),
        }
        if extra:
            for key, value in extra.items():
                if key in {"app", "session_id", "action", "params_summary", "result", "error"}:
                    row[key] = redact_text(value, limit=500) if isinstance(value, str) else value
                else:
                    row[key] = value
        row["screenshot_sha256"] = str((action.get("screenshot") or {}).get("sha256") or row.get("screenshot_sha256") or "")
        ledger_ref = ""
        try:
            from partner.evolution.ledger import append_event
            record = append_event(
                self.workspace, event_type="cua." + event, subject_id=row["action_id"] or "cua",
                project_id="computer_use", actor="computer_use",
                payload={k: row.get(k, "") for k in ("event", "app", "session_id", "action", "status",
                                                    "params_digest", "params_summary", "result", "error",
                                                    "reason", "decided_by", "screenshot_sha256",
                                                    "model_fingerprint", "elapsed_ms")},
                evidence_refs=(str((action.get("screenshot") or {}).get("path") or ""),) if action.get("screenshot") else (),
            )
            ledger_ref = str(record.get("event_hash") or "")
            row["ledger_event_hash"] = ledger_ref
            if record.get("anchor_error"):
                row["ledger_anchor_error"] = str(record.get("anchor_error"))[:200]
        except Exception as exc:  # noqa: BLE001 - audit failure is surfaced, never silent
            _log.warning("CUA ledger append failed: %s", exc)
            row["ledger_error"] = f"{type(exc).__name__}: {exc}"[:200]
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            _log.warning("CUA audit append failed: %s", exc)
            row["audit_error"] = str(exc)[:200]
        return row

    def events(self, *, action_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        if not self.audit_path.exists():
            return rows
        for line in self.audit_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if action_id and str(row.get("action_id") or "") != action_id:
                continue
            rows.append(row)
        return rows[-max(1, int(limit)):]

    # -- config / status ----------------------------------------------------
    def config(self) -> dict[str, Any]:
        return load_config(self.workspace)

    def status(self) -> dict[str, Any]:
        config = self.config()
        with self._lock:
            self._reload_locked()
            pending = sum(1 for a in self._state["actions"].values()
                          if a.get("status") == "pending_approval")
            bridge = self._state.get("bridge")
            bridge_view = None
            if isinstance(bridge, dict):
                bridge_view = {
                    "bridge_id": bridge.get("bridge_id"),
                    "connected": self._bridge_alive(bridge),
                    "last_seen_at": bridge.get("last_seen"),
                    "apps": list(bridge.get("apps") or []),
                    "platform": bridge.get("platform"),
                }
        return {
            "enabled": bool(config.get("enabled") and config.get("allowed_apps")),
            "allowed_apps": list(config.get("allowed_apps") or []),
            "allowed_actions": list(config.get("allowed_actions") or []),
            "bridge": bridge_view,
            "pending_approvals": pending,
            "config_path": str(self.config_path),
            "artifact_relative": config.get("artifact_relative"),
        }

    # -- pairing / bridge ---------------------------------------------------
    def create_pairing_token(self, *, created_by: str = "") -> dict[str, Any]:
        config = self.config()
        if not (config.get("enabled") and config.get("allowed_apps")):
            raise CuaError("cua_disabled", "computer use is disabled", 404)
        token = "cua_pair_" + secrets.token_urlsafe(24)
        now = _now()
        expires = now + float(config["pairing_ttl_seconds"])
        with self._cond, self._state_file_lock():
            self._reload_locked()
            self._state["pairing_tokens"][hashlib.sha256(token.encode()).hexdigest()] = {
                "created_at": now, "expires_at": expires, "used_at": None,
                "created_by": str(created_by or "web"),
            }
            self._persist()
        return {"pairing_token": token, "expires_at": expires, "server_time": now,
                "bridge_endpoint": "/api/cua/bridge/register"}

    def register_bridge(self, pairing_token: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        config = self.config()
        if not (config.get("enabled") and config.get("allowed_apps")):
            raise CuaError("cua_disabled", "computer use is disabled", 404)
        payload = payload if isinstance(payload, Mapping) else {}
        digest = hashlib.sha256(str(pairing_token or "").encode()).hexdigest()
        now = _now()
        with self._cond, self._state_file_lock():
            self._reload_locked()
            record = self._state["pairing_tokens"].get(digest)
            if not record:
                raise CuaError("invalid_pairing_token", "pairing token is invalid", 401)
            if record.get("used_at"):
                raise CuaError("pairing_token_used", "pairing token was already used", 401)
            if now >= float(record.get("expires_at") or 0):
                raise CuaError("pairing_token_expired", "pairing token expired", 410)
            record["used_at"] = now
            bridge_id = "bridge_" + uuid.uuid4().hex[:10]
            token = "cua_bridge_" + secrets.token_urlsafe(32)
            apps = payload.get("apps")
            apps = [str(app) for app in apps] if isinstance(apps, list) else []
            self._state["bridge"] = {
                "bridge_id": bridge_id,
                "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                "name": str(payload.get("name") or "local-bridge")[:120],
                "platform": str(payload.get("platform") or "")[:80],
                "apps": apps,
                "registered_at": now,
                "last_seen": now,
                "active_polls": 0,  # reset stale counters from a previous bridge
            }
            # A replaced bridge must not keep a previously running action.
            replaced: list[dict[str, Any]] = []
            for action in self._state["actions"].values():
                if action.get("status") in {"approved", "queued", "running"}:
                    action["status"] = "failed"
                    action["error"] = "bridge_replaced"
                    action["finished_at"] = now
                    action["elapsed_ms"] = int(max(
                        0.0, (now - float(action.get("created_at") or now)) * 1000))
                    replaced.append(dict(action))
            self._persist()
            self._cond.notify_all()
        # D9: append one terminal audit/ledger row for every action failed by
        # bridge replacement (previously state changed with no cua.failed row).
        for action in replaced:
            self._audit("failed", action, extra={"reason": "bridge_replaced"})
        self._audit("bridge.registered", {"action_id": bridge_id, "app": "", "action": "register",
                                          "status": "registered", "model_fingerprint": "bridge"})
        return {"bridge_id": bridge_id, "bridge_token": token,
                "heartbeat_interval_seconds": float(config["bridge_heartbeat_interval_seconds"]),
                "poll_timeout_seconds": float(config["poll_timeout_seconds"]),
                "heartbeat_timeout_seconds": float(config["bridge_heartbeat_timeout_seconds"]),
                "server_time": now}

    def _bridge_for(self, token: str) -> dict[str, Any]:
        with self._lock:
            bridge = self._state.get("bridge")
        if not isinstance(bridge, dict):
            raise CuaError("bridge_not_registered", "no bridge registered", 401)
        digest = hashlib.sha256(str(token or "").encode()).hexdigest()
        if not secrets.compare_digest(digest, str(bridge.get("token_hash") or "")):
            raise CuaError("invalid_bridge_token", "bridge token is invalid", 401)
        return dict(bridge)

    def _bridge_alive(self, bridge: Mapping[str, Any] | None) -> bool:
        if not isinstance(bridge, Mapping):
            return False
        try:
            timeout = float(self.config()["bridge_heartbeat_timeout_seconds"])
        except Exception:  # noqa: BLE001
            timeout = 10.0
        try:
            last = float(bridge.get("last_seen") or 0.0)
        except (TypeError, ValueError):
            last = 0.0
        # A stale active_polls counter must never keep a dead bridge "connected":
        # the old bridge process can be killed mid-long-poll, leaving the
        # persisted counter > 0 forever.  Liveness is heartbeat age only.
        return bool((_now() - last) <= timeout)

    def heartbeat(self, token: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        payload = payload if isinstance(payload, Mapping) else {}
        config = self.config()
        with self._cond, self._state_file_lock():
            self._reload_locked()
            self._bridge_for(token)
            bridge = self._state["bridge"]
            bridge["last_seen"] = _now()
            if isinstance(payload.get("apps"), list):
                bridge["apps"] = [str(app) for app in payload["apps"]]
            if payload.get("platform"):
                bridge["platform"] = str(payload["platform"])[:80]
            cancels = [aid for aid, action in self._state["actions"].items()
                       if action.get("cancel_requested") and action.get("status") == "cancelled"]
            self._persist()
            self._cond.notify_all()
        return {"ok": True, "server_time": _now(), "bridge_id": bridge["bridge_id"],
                "heartbeat_interval_seconds": float(config["bridge_heartbeat_interval_seconds"]),
                "cancel_requested": cancels}

    def poll_action(self, token: str, wait: float = 0.0) -> dict[str, Any] | None:
        config = self.config()
        wait = max(0.0, min(float(wait or 0.0), float(config["poll_timeout_seconds"])))
        deadline = _now() + wait
        with self._cond:
            self._reload_locked()
            self._bridge_for(token)
            bridge = self._state["bridge"]
            bridge["last_seen"] = _now()
            try:
                while True:
                    self._reload_locked()
                    self._bridge_for(token)
                    bridge = self._state["bridge"]
                    bridge["last_seen"] = _now()
                    queued = sorted(
                        (action for action in self._state["actions"].values()
                         if action.get("status") in {"queued", "approved"}),
                        key=lambda row: float(row.get("created_at") or 0.0),
                    )
                    if queued:
                        with self._state_file_lock():
                            self._reload_locked()
                            current = self._state["actions"].get(queued[0]["action_id"])
                            if not isinstance(current, dict):
                                continue
                            action = current
                            bridge = self._state.get("bridge") or bridge
                            if action.get("status") == "approved":
                                # API/operator-requested actions have no in-process
                                # tool waiter to promote approved -> queued; the
                                # paired bridge's poll is the delivery signal.
                                action["status"] = "queued"
                                self._persist()
                                self._audit("queued", action)
                            action["status"] = "running"
                            action["delivered_at"] = _now()
                            action["bridge_id"] = bridge.get("bridge_id")
                            self._persist()
                            self._audit("delivered", action)
                            self._cond.notify_all()
                        return {
                            "action_id": action["action_id"],
                            "app": action["app"],
                            "action": action["action"],
                            "params": action.get("params") or {},
                            "session_id": action.get("session_id") or "",
                            "timeout_seconds": action.get("timeout_seconds"),
                            "redact_regions": action.get("redact_regions") or [],
                        }
                    remaining = deadline - _now()
                    if remaining <= 0:
                        return None
                    self._cond.wait(min(remaining, 0.1))
                    # Liveness is heartbeat age only; long-poll does not persist
                    # state (avoids clobbering executor-created pending actions).
            finally:
                self._cond.notify_all()

    def submit_result(self, token: str, action_id: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        payload = payload if isinstance(payload, Mapping) else {}
        config = self.config()
        with self._cond, self._state_file_lock():
            self._reload_locked()
            bridge = self._bridge_for(token)
            action = self._state["actions"].get(str(action_id))
            if not action:
                raise CuaError("action_not_found", "action not found", 404)
            if action.get("bridge_id") and action["bridge_id"] != bridge.get("bridge_id"):
                raise CuaError("bridge_mismatch", "action belongs to another bridge", 409)
            status = str(action.get("status") or "")
            if status in {"cancelled", "timed_out", "disconnected", "expired", "denied"} or action.get("cancel_requested"):
                raise CuaError("action_closed", f"action is already {status or 'cancelled'}", 409)
            if status in {"done", "failed"}:
                raise CuaError("action_finished", "action already has a result", 409)
            if status != "running":
                raise CuaError("action_not_running", "action was not delivered to the bridge", 409)
            ok = bool(payload.get("ok"))
            text = redact_text(payload.get("text") or "", limit=4000)
            error = redact_text(payload.get("error") or "", limit=1000) if not ok else ""
            regions = action.get("redact_regions") or []
            if isinstance(payload.get("redact_regions"), list):
                regions = list(regions) + list(payload.get("redact_regions") or [])
            screenshot = None
            if payload.get("screenshot_base64"):
                try:
                    data = decode_screenshot_base64(payload.get("screenshot_base64"),
                                                    max_bytes=int(config["max_screenshot_bytes"]))
                    target = (self.workspace / str(config["artifact_relative"])
                              / f"{action['action_id']}.png")
                    screenshot = sanitize_screenshot(data, target=target, redact_regions=regions,
                                                     max_bytes=int(config["max_screenshot_bytes"]))
                except CuaError as exc:
                    action["status"] = "failed"
                    action["error"] = f"{exc.code}: {exc.message}"
                    action["finished_at"] = _now()
                    self._persist()
                    self._audit("failed", action)
                    self._cond.notify_all()
                    raise
            now = _now()
            try:
                elapsed = int(payload.get("elapsed_ms"))
            except (TypeError, ValueError):
                elapsed = int((now - float(action.get("delivered_at") or action.get("created_at") or now)) * 1000)
            action.update({
                "status": "done" if ok else "failed",
                "result": text,
                "error": error,
                "elapsed_ms": max(0, elapsed),
                "screenshot": screenshot,
                "finished_at": now,
            })
            self._persist()
            self._audit("completed" if ok else "failed", action)
            self._cond.notify_all()
            return self.public_action(action)

    # -- actions / approvals ------------------------------------------------
    def request_action(self, *, call_id: str, app: str, action: str, params: Mapping[str, Any] | None,
                       session_id: str = "", model_fingerprint: str = "",
                       timeout_seconds: float | None = None,
                       extra_apps: list[str] | tuple[str, ...] = (),
                       auto_approve: bool = False, auto_reason: str = "自动审批模式",
                       no_approval_expiry: bool = False) -> dict[str, Any]:
        """Create a CUA action request.

        ``auto_approve=True`` writes the row already *approved* (decided_by
        "auto") in the same locked write as the request, so no ``pending``
        state ever reaches the web dock (2026-12-17: auto mode must not flash
        an approval prompt).

        ``no_approval_expiry=True`` stores ``expires_at = 0`` (sentinel: never
        expires) for manual approval: the user asked that a manual approval
        card is never auto-confirmed or auto-closed.
        """
        config = self.config()
        params = params if isinstance(params, Mapping) else {}
        validate_action(config, app, action, params, extra_apps=extra_apps)
        auto_apps = {str(item) for item in (extra_apps or []) if str(item)}
        # "turn_request" = the user explicitly named this app in the turn (so
        # it was auto-allowed / persisted); "" = not named this turn.
        allow_via = "turn_request" if str(app) in auto_apps else ""
        now = _now()
        with self._cond, self._state_file_lock():
            self._reload_locked()
            for existing in self._state["actions"].values():
                if existing.get("call_id") == call_id and existing.get("status") in {
                        "pending_approval", "approved", "queued", "running"}:
                    return self.public_action(existing)
            timeout = float(timeout_seconds if timeout_seconds is not None else config["action_timeout_seconds"])
            timeout = max(0.05, timeout)
            action_id = _action_id()
            auto = bool(auto_approve)
            expires_at = (0.0 if (auto or no_approval_expiry)
                          else now + float(config["approval_timeout_seconds"]))
            row = {
                "action_id": action_id,
                "call_id": str(call_id or ""),
                "app": str(app),
                "session_id": str(session_id or "default")[:160],
                "action": str(action),
                "params": dict(params),
                # 2026-12-23: only screenshots flagged with `show` are attached
                # to the user's bubble; plain screenshots stay model-only.
                "attach": bool(params.get("attach")),
                "params_summary": summarise_params(params),
                "params_digest": params_digest(params),
                "redact_regions": list(params.get("redact_regions") or []) if isinstance(params.get("redact_regions"), list) else [],
                "model_fingerprint": str(model_fingerprint or config.get("model_fingerprint") or "unknown")[:120],
                # "" = statically allowlisted; "turn_request" = allowed because the
                # user's message explicitly named this app for this turn.
                "allow_via": allow_via,
                "status": "approved" if auto else "pending_approval",
                "decision": "approved" if auto else "pending",
                "reason": redact_text(auto_reason, limit=300) if auto else "",
                "created_at": now,
                "expires_at": expires_at,
                "timeout_seconds": timeout,
                "decided_at": now if auto else None,
                "decided_by": "auto" if auto else "",
                "bridge_id": "",
                "delivered_at": None,
                "finished_at": None,
                "result": "",
                "error": "",
                "elapsed_ms": 0,
                "screenshot": None,
                "cancel_requested": False,
            }
            self._state["actions"][action_id] = row
            self._persist()
            self._audit("requested", row)
            if auto:
                # Audit the automatic decision in the same locked write; the row
                # never existed as pending_approval.
                self._audit("approved", row)
            self._cond.notify_all()
            return self.public_action(row)

    def wait_for_approval(self, action_id: str) -> bool:
        with self._cond:
            self._reload_locked()
            action = self._state["actions"].get(str(action_id))
            if not action:
                raise CuaError("action_not_found", "action not found", 404)
            while action.get("status") == "pending_approval":
                expires = float(action.get("expires_at") or 0.0)
                if expires > 0:
                    remaining = expires - _now()
                    if remaining <= 0:
                        action["status"] = "expired"
                        action["decision"] = "expired"
                        action["reason"] = "approval_timeout"
                        action["decided_at"] = _now()
                        action["finished_at"] = _now()
                        self._persist()
                        self._audit("expired", action)
                        self._cond.notify_all()
                        break
                    self._cond.wait(min(remaining, 0.1))
                else:
                    # expires_at <= 0: manual approval never auto-expires; wait
                    # until the user allows/denies (or the action is cancelled).
                    self._cond.wait(0.1)
                self._reload_locked()
                action = self._state["actions"].get(str(action_id)) or action
            # The bridge may poll and move an approved action to queued/running
            # before this waiter wakes; approval itself still succeeded.
            return (str(action.get("decision") or "") == "approved"
                    or action.get("status") in {"approved", "queued", "running", "done"})

    def approve(self, action_id: str, allow: bool, *, decided_by: str = "web", reason: str = "") -> dict[str, Any]:
        with self._cond, self._state_file_lock():
            self._reload_locked()
            action = self._state["actions"].get(str(action_id))
            if not action:
                raise CuaError("action_not_found", "action not found", 404)
            if action.get("status") != "pending_approval":
                raise CuaError("action_not_pending", f"action is {action.get('status')}", 409)
            now = _now()
            expires = float(action.get("expires_at") or 0.0)
            if expires > 0 and now >= expires:
                action["status"] = "expired"
                action["decision"] = "expired"
                action["reason"] = "approval_timeout"
                action["decided_at"] = now
                action["finished_at"] = now
                self._persist()
                self._audit("expired", action)
                self._cond.notify_all()
                raise CuaError("approval_expired", "approval window expired", 409)
            action["status"] = "approved" if allow else "denied"
            action["decision"] = "approved" if allow else "denied"
            action["decided_at"] = now
            action["decided_by"] = str(decided_by or "web")
            action["reason"] = redact_text(reason, limit=300)
            self._persist()
            self._audit("approved" if allow else "denied", action)
            self._cond.notify_all()
            return self.public_action(action)

    def cancel(self, action_id: str, *, actor: str = "web", reason: str = "") -> dict[str, Any]:
        with self._cond, self._state_file_lock():
            self._reload_locked()
            action = self._state["actions"].get(str(action_id))
            if not action:
                raise CuaError("action_not_found", "action not found", 404)
            if action.get("status") in {"done", "failed", "timed_out", "disconnected", "expired", "denied", "cancelled"}:
                return self.public_action(action)
            now = _now()
            action["cancel_requested"] = True
            action["status"] = "cancelled"
            action["error"] = "cancelled"
            action["decision"] = "cancelled"
            action["reason"] = redact_text(reason or f"cancelled by {actor}", limit=300)
            action["finished_at"] = now
            action["decided_at"] = action.get("decided_at") or now
            action["decided_by"] = action.get("decided_by") or str(actor or "web")
            self._persist()
            self._audit("cancelled", action)
            self._cond.notify_all()
            return self.public_action(action)

    def wait_for_result(self, action_id: str) -> dict[str, Any]:
        with self._cond:
            self._reload_locked()
            action = self._state["actions"].get(str(action_id))
            if not action:
                raise CuaError("action_not_found", "action not found", 404)
            if action.get("status") == "approved":
                bridge = self._state.get("bridge")
                if not self._bridge_alive(bridge):
                    self._finish_locked(action, "failed", "bridge_disconnected")
                    return self.public_action(action)
                action["status"] = "queued"
                action["finished_at"] = None
                self._persist()
                self._audit("queued", action)
                self._cond.notify_all()
            deadline = _now() + float(action.get("timeout_seconds") or self.config()["action_timeout_seconds"])
            while action.get("status") in {"approved", "queued", "running"}:
                self._reload_locked()
                action = self._state["actions"].get(str(action_id)) or action
                if action.get("status") == "approved":
                    # 2026-12-18: another process (e.g. the web process persisting a
                    # bridge heartbeat) can write back a stale "approved" snapshot
                    # after we queued the action (lost update).  Re-queue and keep
                    # waiting instead of returning a non-terminal state to the tool.
                    bridge = self._state.get("bridge")
                    if not self._bridge_alive(bridge):
                        self._finish_locked(action, "failed", "bridge_disconnected")
                        break
                    action["status"] = "queued"
                    action["finished_at"] = None
                    self._persist()
                    self._audit("queued", action)
                    self._cond.notify_all()
                    continue
                if action.get("status") not in {"queued", "running"}:
                    break
                if action.get("cancel_requested"):
                    self._finish_locked(action, "cancelled", "cancelled")
                    break
                now = _now()
                if now >= deadline:
                    self._finish_locked(action, "timed_out", "action_timeout")
                    break
                bridge = self._state.get("bridge")
                if not self._bridge_alive(bridge):
                    self._finish_locked(action, "failed", "bridge_disconnected")
                    break
                self._cond.wait(min(0.1, max(0.01, deadline - now)))
            return self.public_action(action)

    def _finish_locked(self, action: dict[str, Any], status: str, error: str) -> None:
        if action.get("status") in {"done", "failed", "cancelled", "timed_out", "disconnected", "expired", "denied"}:
            return
        action["status"] = status
        action["error"] = redact_text(error, limit=500)
        action["finished_at"] = _now()
        action["elapsed_ms"] = int((action["finished_at"] - float(action.get("created_at") or action["finished_at"])) * 1000)
        self._persist()
        self._audit(status if status in {"cancelled", "denied", "expired", "timed_out", "disconnected"} else "failed", action)
        self._cond.notify_all()

    def action_for_call(self, call_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._reload_locked()
            rows = [a for a in self._state["actions"].values() if a.get("call_id") == str(call_id)]
        if not rows:
            return None
        rows.sort(key=lambda row: float(row.get("created_at") or 0.0), reverse=True)
        return dict(rows[0])

    def get_action(self, action_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._reload_locked()
            action = self._state["actions"].get(str(action_id))
            return self.public_action(action) if action else None

    def list_actions(self, *, status: str = "", app: str = "", session_id: str = "",
                     limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            self._reload_locked()
            rows = list(self._state["actions"].values())
        if status:
            rows = [row for row in rows if row.get("status") == status]
        if app:
            rows = [row for row in rows if row.get("app") == app]
        if session_id:
            rows = [row for row in rows if row.get("session_id") == session_id]
        rows.sort(key=lambda row: float(row.get("created_at") or 0.0), reverse=True)
        return [self.public_action(row) for row in rows[:max(1, int(limit))]]

    def list_approvals(self, *, app: str = "", session_id: str = "") -> list[dict[str, Any]]:
        return self.list_actions(status="pending_approval", app=app, session_id=session_id,
                                 limit=200)

    def public_action(self, action: Mapping[str, Any]) -> dict[str, Any]:
        screenshot = action.get("screenshot") if isinstance(action.get("screenshot"), Mapping) else None
        return {
            "action_id": action.get("action_id"),
            "call_id": action.get("call_id"),
            "app": action.get("app"),
            "session_id": action.get("session_id"),
            "action": action.get("action"),
            "params_summary": action.get("params_summary") or {},
            "params_digest": action.get("params_digest"),
            "model_fingerprint": action.get("model_fingerprint"),
            "allow_via": action.get("allow_via") or "",
            "attach": bool(action.get("attach")),
            "status": action.get("status"),
            "decision": action.get("decision"),
            "reason": action.get("reason") or "",
            "created_at": action.get("created_at"),
            "expires_at": action.get("expires_at"),
            "decided_at": action.get("decided_at"),
            "decided_by": action.get("decided_by"),
            "delivered_at": action.get("delivered_at"),
            "finished_at": action.get("finished_at"),
            "elapsed_ms": int(action.get("elapsed_ms") or 0),
            "result": action.get("result") or "",
            "error": action.get("error") or "",
            "screenshot": dict(screenshot) if screenshot else None,
            "screenshot_sha256": str((screenshot or {}).get("sha256") or ""),
            "bridge_id": action.get("bridge_id") or "",
        }


def get_cua_service(workspace: str | Path) -> CuaService:
    key = str(Path(workspace).expanduser().resolve())
    with _SERVICES_LOCK:
        service = _SERVICES.get(key)
        if service is None:
            service = CuaService(key)
            _SERVICES[key] = service
        return service


def reset_cua_services(workspace: str | Path | None = None) -> None:
    with _SERVICES_LOCK:
        if workspace is None:
            _SERVICES.clear()
        else:
            _SERVICES.pop(str(Path(workspace).expanduser().resolve()), None)


__all__ = ["CuaService", "get_cua_service", "reset_cua_services"]
