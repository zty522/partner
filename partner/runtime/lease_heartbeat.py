"""Lease heartbeat policy: distinguish transient renewal errors from a lost lease.

Why this exists (2026-12-16 desktop-excel incident):
The old heartbeat treated *any* failure of ``renew_lease`` (including a
transient SQLite busy/IO error) or of ``scheduler.renew`` as an explicit lease
loss, immediately cancelling the in-flight Job.  A brief DB write lock therefore
killed the worker slot mid-CUA-turn, the handler result was never recorded, and
the recovery path replayed the whole turn (including non-idempotent
``local_write``/``local_run`` actions).

Policy:
- ``renew_lease`` raising a normal exception is **transient**: retry at a short
  interval while the lease is still safely held locally (``extend - margin``).
- An explicit rejection (``False`` / :class:`LeaseLostError`) is **lost**:
  cancel immediately.
- If transient errors persist past the safety window (close to expiry), treat
  as lost to avoid a double owner.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

logger = logging.getLogger("partner.runtime.lease_heartbeat")


class LeaseLostError(RuntimeError):
    """The DB/task lease explicitly says this worker no longer owns the Job."""


@dataclass
class LeaseDecision:
    action: str  # ok | retry | lost
    reason: str = ""
    transient: bool = False


class LeaseHeartbeat:
    """Decide whether to renew, retry, or cancel a running Job's lease."""

    def __init__(
        self,
        *,
        db_renew: Optional[Callable[[], object]] = None,
        scheduler_renew: Optional[Callable[[], object]] = None,
        db_extend_seconds: float = 300.0,
        scheduler_lease_seconds: float = 120.0,
        safety_margin_seconds: float = 20.0,
        interval: float = 10.0,
        retry_delays: Sequence[float] = (2.0, 5.0, 10.0),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db_renew = db_renew
        self.scheduler_renew = scheduler_renew
        self.db_extend_seconds = max(0.0, float(db_extend_seconds))
        self.scheduler_lease_seconds = max(0.0, float(scheduler_lease_seconds))
        self.safety_margin_seconds = max(0.0, float(safety_margin_seconds))
        self.interval = max(0.01, float(interval))
        self.retry_delays = tuple(max(0.01, float(v)) for v in retry_delays) or (2.0,)
        self.clock = clock
        now = self.clock()
        self.last_db_ok = now
        self.last_scheduler_ok = now
        self._retry_index = 0

    def _db_safe_window(self) -> float:
        return max(0.0, self.db_extend_seconds - self.safety_margin_seconds)

    def _scheduler_safe_window(self) -> float:
        return max(0.0, self.scheduler_lease_seconds - self.safety_margin_seconds)

    def check(self) -> LeaseDecision:
        """One renewal attempt.  Never raises; returns ok / retry / lost."""
        now = self.clock()
        transient: list[str] = []
        if self.db_renew is not None:
            try:
                result = self.db_renew()
            except LeaseLostError as exc:
                return LeaseDecision("lost", f"db lease lost: {exc}")
            except Exception as exc:  # noqa: BLE001 - transient DB/IO error
                age = max(0.0, now - self.last_db_ok)
                detail = f"db renew failed: {type(exc).__name__}: {exc}"
                if age >= self._db_safe_window():
                    return LeaseDecision(
                        "lost",
                        f"{detail}; no successful DB renew for {age:.0f}s "
                        f"(safe window {self._db_safe_window():.0f}s)",
                    )
                transient.append(f"{detail} (age {age:.0f}s < {self._db_safe_window():.0f}s)")
            else:
                if result is False:
                    return LeaseDecision(
                        "lost",
                        "db renew rejected: owner/fencing mismatch or cancel_requested",
                    )
                self.last_db_ok = now
        if self.scheduler_renew is not None:
            try:
                result = self.scheduler_renew()
            except LeaseLostError as exc:
                return LeaseDecision("lost", f"scheduler lease lost: {exc}")
            except Exception as exc:  # noqa: BLE001 - transient lock/file error
                age = max(0.0, now - self.last_scheduler_ok)
                detail = f"scheduler renew failed: {type(exc).__name__}: {exc}"
                if age >= self._scheduler_safe_window():
                    return LeaseDecision(
                        "lost",
                        f"{detail}; no successful task renew for {age:.0f}s "
                        f"(safe window {self._scheduler_safe_window():.0f}s)",
                    )
                transient.append(f"{detail} (age {age:.0f}s < {self._scheduler_safe_window():.0f}s)")
            else:
                if result is False:
                    return LeaseDecision(
                        "lost",
                        "scheduler renew rejected: task owner/expiry mismatch",
                    )
                self.last_scheduler_ok = now
        if transient:
            return LeaseDecision("retry", "; ".join(transient), transient=True)
        self._retry_index = 0
        return LeaseDecision("ok")

    def next_wait(self, decision: LeaseDecision) -> float:
        """Seconds to wait before the next check (10s normal, short on retry)."""
        if decision.action == "retry":
            index = min(self._retry_index, len(self.retry_delays) - 1)
            self._retry_index += 1
            return self.retry_delays[index]
        return self.interval

    def run(
        self,
        stop,
        cancel: Callable[[LeaseDecision], None],
        on_event: Optional[Callable[[LeaseDecision], None]] = None,
    ) -> Optional[LeaseDecision]:
        """Heartbeat loop; returns the losing decision or None when stopped."""
        wait = self.interval
        while not stop.wait(wait):
            decision = self.check()
            if on_event is not None:
                try:
                    on_event(decision)
                except Exception:  # noqa: BLE001 - observability must not kill the loop
                    logger.debug("lease heartbeat event callback failed", exc_info=True)
            if decision.action == "lost":
                cancel(decision)
                return decision
            wait = self.next_wait(decision)
        return None
