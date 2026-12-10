"""Approval providers for the tool pipeline (web/headless/read-only).

The pipeline only knows the ``Approval`` protocol: ``async request(call) -> bool``.
These providers cover non-web callers; the web adapter lives in
``partner.web.approvals.ApprovalProvider`` (web layer, so capability stays free
of upward imports).

Fail-closed rule: no provider, timeout or provider error == denied.
"""
from __future__ import annotations

import inspect
from typing import Any, Callable, Iterable

READ_SIDE_EFFECTS = frozenset({"none", "read"})
WRITE_SIDE_EFFECTS = frozenset({"write", "network", "execute"})


class HeadlessDeny:
    """Headless/no-human mode: every approval request is denied."""

    async def request(self, call: Any, descriptor: Any = None) -> bool:
        return False


class ReadOnlyAutoApprove:
    """Approve only side-effect-free/read calls; deny writes/exec/network.

    Intended for unattended review jobs where the model may still call read
    tools, but nothing that changes the world.
    """

    def __init__(self, approve: Iterable[str] = READ_SIDE_EFFECTS) -> None:
        self.approve = frozenset(str(item) for item in approve)

    async def request(self, call: Any, descriptor: Any = None) -> bool:
        side_effects = _side_effects_of(call, descriptor)
        return side_effects in self.approve


class CallbackApproval:
    """Adapt a sync/async callback ``callback(call) -> bool`` to the protocol."""

    def __init__(self, callback: Callable[[Any], Any]) -> None:
        if not callable(callback):
            raise TypeError("callback must be callable")
        self.callback = callback

    async def request(self, call: Any, descriptor: Any = None) -> bool:
        outcome = self.callback(call)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        return bool(outcome)


def _side_effects_of(call: Any, descriptor: Any = None) -> str:
    descriptor = descriptor or getattr(call, "descriptor", None)
    if descriptor is not None:
        return str(getattr(descriptor, "side_effects", "none"))
    # ``ToolCall`` does not carry a descriptor; pipeline passes descriptor via
    # ctx for hooks, approval providers only receive the call.  Unknown side
    # effects are treated as write (fail closed).
    return "write"


__all__ = ["CallbackApproval", "HeadlessDeny", "READ_SIDE_EFFECTS",
           "ReadOnlyAutoApprove", "WRITE_SIDE_EFFECTS"]
