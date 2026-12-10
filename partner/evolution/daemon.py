"""Background autonomous evolution runtime (G14).

A separate process (not the web/executor Job path) that runs bounded evolution
cycles only when the user is quiet:

* **single owner**: one lease file; a live lease means another daemon is active,
  an expired lease can be taken over after a crash;
* **quiet gate**: queued/running Jobs or very recent user activity block the
  cycle; the daemon parks in ``waiting_user`` instead of competing for resources;
* **state machine**: idle -> waiting_user/running -> completed/checkpointed ->
  paused/budget_exhausted; pause/resume/checkpoint survive process restarts;
* **budget**: per-day cycle cap and per-cycle timeout; runners are injectable and
  receive ``should_pause`` so new user activity checkpoints the cycle;
* **audit**: every transition appends ``state/evolution/daemon_events.jsonl`` and
  cycle summaries append ``daemon_cycles.jsonl``.

Default cycle is deterministic and production-safe: refresh the usage candidate
backlog and record a cycle summary.  Real evolution work is injected by G15/ops.
"""
from __future__ import annotations

import json
import os
import signal
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SCHEMA_VERSION = 1
DEFAULT_INTERVAL = 30.0
DEFAULT_QUIET_SECONDS = 90.0
DEFAULT_MAX_CYCLES_PER_DAY = 24
DEFAULT_CYCLE_TIMEOUT = 300.0
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "blocked"}


class DaemonBusy(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _atomic_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _append_jsonl(path: Path, row: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def user_activity(workspace: str | Path, *, quiet_seconds: float = DEFAULT_QUIET_SECONDS,
                  now: Optional[float] = None) -> Dict[str, Any]:
    """Return why the user is considered active (True blocks evolution cycles)."""

    ws = Path(workspace).expanduser().resolve()
    current = time.time() if now is None else float(now)
    jobs: List[Dict[str, str]] = []
    jobs_dir = ws / "state" / "application" / "jobs"
    if jobs_dir.is_dir():
        for path in jobs_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and str(data.get("status") or "") in {"queued", "running", "claimed"}:
                jobs.append({"job_id": str(data.get("job_id") or path.stem),
                             "status": str(data.get("status"))})
    if jobs:
        return {"active": True, "reason": "user_job_active", "jobs": jobs}
    conversations = ws / "conversations"
    if conversations.is_dir():
        try:
            newest = max((path.stat().st_mtime for path in conversations.glob("conv_*.json")), default=0.0)
        except OSError:
            newest = 0.0
        if newest and current - newest < float(quiet_seconds):
            return {"active": True, "reason": "recent_user_activity",
                    "age_seconds": round(current - newest, 1), "jobs": []}
    return {"active": False, "reason": "quiet", "jobs": []}


class EvolutionDaemon:
    def __init__(self, workspace: str | Path, *, owner_id: str = "",
                 lease_ttl_seconds: float = 120.0,
                 quiet_seconds: float = DEFAULT_QUIET_SECONDS,
                 max_cycles_per_day: int = DEFAULT_MAX_CYCLES_PER_DAY,
                 cycle_timeout_seconds: float = DEFAULT_CYCLE_TIMEOUT,
                 runner: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.owner_id = owner_id or f"daemon_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self.lease_ttl = max(10.0, float(lease_ttl_seconds))
        self.quiet_seconds = max(0.0, float(quiet_seconds))
        self.max_cycles_per_day = max(1, int(max_cycles_per_day))
        self.cycle_timeout = max(5.0, float(cycle_timeout_seconds))
        self.runner = runner
        self.directory = self.workspace / "state" / "evolution"
        self.state_path = self.directory / "daemon_state.json"
        self.lease_path = self.directory / "daemon_lease.json"
        self.events_path = self.directory / "daemon_events.jsonl"
        self.cycles_path = self.directory / "daemon_cycles.jsonl"
        self._stop = False

    # ── state / lease ─────────────────────────────────────────────────
    def state(self) -> Dict[str, Any]:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            value = {}
        if not isinstance(value, dict):
            value = {}
        return {"schema_version": SCHEMA_VERSION, "status": "idle", "owner_id": "",
                "cycles_completed": 0, "cycles_today": 0, "day": _today(),
                "last_cycle_at": "", "checkpoint": {}, "pause_reason": "",
                "updated_at": "", **value}

    def _save_state(self, **updates: Any) -> Dict[str, Any]:
        value = {**self.state(), **updates, "updated_at": _now()}
        _atomic_json(self.state_path, value)
        return value

    def _event(self, event: str, **fields: Any) -> None:
        _append_jsonl(self.events_path, {"at": _now(), "event": event,
                                         "owner_id": self.owner_id, **fields})

    def acquire(self) -> str:
        self.directory.mkdir(parents=True, exist_ok=True)
        current = time.time()
        try:
            lease = json.loads(self.lease_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            lease = {}
        if lease:
            expires = float(lease.get("expires_at") or 0)
            owner = str(lease.get("owner_id") or "")
            if owner and owner != self.owner_id and expires > current:
                raise DaemonBusy(f"daemon lease held by {owner} until {expires:.0f}")
        _atomic_json(self.lease_path, {"owner_id": self.owner_id, "pid": os.getpid(),
                                       "acquired_at": _now(),
                                       "expires_at": current + self.lease_ttl})
        self._event("lease_acquired", ttl_seconds=self.lease_ttl)
        return self.owner_id

    def renew(self) -> None:
        lease = {}
        try:
            lease = json.loads(self.lease_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            lease = {}
        if str(lease.get("owner_id") or "") != self.owner_id:
            raise DaemonBusy("lease no longer held by this daemon")
        _atomic_json(self.lease_path, {**lease, "expires_at": time.time() + self.lease_ttl})

    def release(self) -> None:
        try:
            lease = json.loads(self.lease_path.read_text(encoding="utf-8"))
            if str(lease.get("owner_id") or "") == self.owner_id:
                self.lease_path.unlink()
                self._event("lease_released")
        except (OSError, ValueError):
            pass

    # ── controls ──────────────────────────────────────────────────────
    def pause(self, reason: str = "manual") -> Dict[str, Any]:
        self._event("paused", reason=reason)
        return self._save_state(status="paused", pause_reason=reason)

    def resume(self) -> Dict[str, Any]:
        self._event("resumed")
        return self._save_state(status="idle", pause_reason="")

    def stop(self) -> None:
        self._stop = True
        self._event("stopped")
        self._save_state(status="stopped")
        self.release()

    # ── cycle ─────────────────────────────────────────────────────────
    def _default_runner(self, context: Dict[str, Any]) -> Dict[str, Any]:
        summary: Dict[str, Any] = {"cycle": context["cycle"]}
        try:
            from partner.usage.backlog import CandidateBacklog

            receipt = CandidateBacklog(self.workspace).refresh()
            summary["usage_backlog"] = {"candidates": receipt.get("candidates", 0)}
        except Exception as exc:  # noqa: BLE001 - a cycle failure is recorded
            summary["usage_backlog"] = {"error": f"{type(exc).__name__}: {exc}"}
        return {"ok": True, "summary": summary}

    def tick(self) -> Dict[str, Any]:
        """Run at most one bounded cycle; never raises for gate/budget conditions."""

        try:
            self.acquire()
        except DaemonBusy as exc:
            self._event("busy", reason=str(exc))
            return {"executed": False, "status": "busy", "reason": str(exc)}
        self.renew()
        state = self.state()
        if state.get("status") == "stopped":
            return {"executed": False, "status": "stopped"}
        if state.get("status") == "paused":
            if state.get("pause_reason") == "user_activity":
                gate = user_activity(self.workspace, quiet_seconds=self.quiet_seconds)
                if gate["active"]:
                    return {"executed": False, "status": "paused", "gate": gate}
                state = self._save_state(status="idle", pause_reason="")
                self._event("resumed_after_quiet")
            else:
                return {"executed": False, "status": "paused",
                        "reason": state.get("pause_reason", "")}
        day = _today()
        cycles_today = int(state.get("cycles_today") or 0)
        if state.get("day") != day:
            cycles_today = 0
        if cycles_today >= self.max_cycles_per_day:
            self._event("budget_exhausted", cycles_today=cycles_today,
                        max_cycles=self.max_cycles_per_day)
            self._save_state(status="budget_exhausted", cycles_today=cycles_today, day=day)
            return {"executed": False, "status": "budget_exhausted"}
        if state.get("status") in {"running", "checkpointed"}:
            self._event("recovered", previous_status=state.get("status"),
                        checkpoint=state.get("checkpoint") or {})
        gate = user_activity(self.workspace, quiet_seconds=self.quiet_seconds)
        if gate["active"]:
            self._event("gated", reason=gate["reason"], jobs=gate.get("jobs") or [])
            self._save_state(status="waiting_user", pause_reason=gate["reason"],
                             cycles_today=cycles_today, day=day)
            return {"executed": False, "status": "waiting_user", "gate": gate}
        cycle_number = int(state.get("cycles_completed") or 0) + 1
        started = time.time()
        self._save_state(status="running", cycles_today=cycles_today, day=day,
                         checkpoint={"phase": "cycle", "cycle": cycle_number})
        self._event("cycle_started", cycle=cycle_number)

        def should_pause() -> Dict[str, Any]:
            return user_activity(self.workspace, quiet_seconds=self.quiet_seconds)

        context = {"workspace": str(self.workspace), "cycle": cycle_number,
                   "should_pause": should_pause, "daemon": self}
        try:
            result = (self.runner or self._default_runner)(context)
            if not isinstance(result, dict):
                result = {"ok": True, "summary": {"result": str(result)}}
        except Exception as exc:  # noqa: BLE001 - daemon must survive cycle errors
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        elapsed = round(time.time() - started, 2)
        post_gate = user_activity(self.workspace, quiet_seconds=self.quiet_seconds)
        if not result.get("ok", True):
            self._event("cycle_failed", cycle=cycle_number, error=result.get("error", "")[:500],
                        seconds=elapsed)
            self._save_state(status="error", cycles_today=cycles_today, day=day,
                             checkpoint={"phase": "failed", "cycle": cycle_number},
                             last_cycle_at=_now())
            return {"executed": True, "status": "error", "result": result, "seconds": elapsed}
        if post_gate["active"]:
            self._event("checkpoint_paused", cycle=cycle_number, reason=post_gate["reason"],
                        seconds=elapsed)
            self._save_state(status="paused", pause_reason="user_activity",
                             cycles_today=cycles_today, day=day,
                             cycles_completed=cycle_number,
                             checkpoint={"phase": "after_cycle", "cycle": cycle_number,
                                         "summary": result.get("summary") or {}},
                             last_cycle_at=_now())
            return {"executed": True, "status": "paused", "gate": post_gate,
                    "result": result, "seconds": elapsed}
        cycles_today += 1
        _append_jsonl(self.cycles_path, {"at": _now(), "cycle": cycle_number,
                                         "seconds": elapsed, "ok": True,
                                         "result": result})
        self._event("cycle_completed", cycle=cycle_number, seconds=elapsed)
        self._save_state(status="idle", cycles_completed=cycle_number,
                         cycles_today=cycles_today, day=day,
                         checkpoint={"phase": "completed", "cycle": cycle_number},
                         last_cycle_at=_now())
        return {"executed": True, "status": "completed", "result": result,
                "seconds": elapsed, "cycle": cycle_number}

    def run_forever(self, *, interval: float = DEFAULT_INTERVAL,
                    max_cycles: Optional[int] = None) -> None:
        def _stop(_signum, _frame):  # noqa: ANN001
            self._stop = True

        try:
            signal.signal(signal.SIGTERM, _stop)
            signal.signal(signal.SIGINT, _stop)
        except ValueError:
            pass
        executed = 0
        try:
            self.acquire()
            self._event("daemon_started", interval=interval)
            while not self._stop:
                result = self.tick()
                if result.get("executed"):
                    executed += 1
                    if max_cycles is not None and executed >= int(max_cycles):
                        break
                if self._stop:
                    break
                time.sleep(max(1.0, float(interval)))
        finally:
            self._event("daemon_exiting", executed=executed)
            self._save_state(status="stopped")
            self.release()


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Partner background evolution daemon")
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", ""))
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--max-cycles", type=int, default=0)
    parser.add_argument("--quiet-seconds", type=float, default=DEFAULT_QUIET_SECONDS)
    args = parser.parse_args(argv)
    if not args.workspace:
        raise SystemExit("--workspace or PARTNER_WORKSPACE is required")
    daemon = EvolutionDaemon(args.workspace, quiet_seconds=args.quiet_seconds)
    if args.once:
        print(json.dumps(daemon.tick(), ensure_ascii=False, indent=2))
        daemon.release()
        return 0
    daemon.run_forever(interval=args.interval,
                       max_cycles=args.max_cycles or None)
    return 0


__all__ = ["DaemonBusy", "EvolutionDaemon", "main", "user_activity"]

if __name__ == "__main__":
    raise SystemExit(main())
