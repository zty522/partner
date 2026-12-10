"""Probe: approval providers are fail-closed and deterministic."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace


def run(fixtures_dir: Path) -> dict:
    from partner.tools.approval import CallbackApproval, HeadlessDeny, ReadOnlyAutoApprove

    async def check() -> dict:
        headless = await HeadlessDeny().request(object(), SimpleNamespace(side_effects="none"))
        readonly_read = await ReadOnlyAutoApprove().request(object(), SimpleNamespace(side_effects="read"))
        readonly_write = await ReadOnlyAutoApprove().request(object(), SimpleNamespace(side_effects="write"))
        callback = await CallbackApproval(lambda call: True).request(object(), None)
        return {"headless_denies": headless is False,
                "readonly_read": readonly_read is True,
                "readonly_write_denied": readonly_write is False,
                "callback_allows": callback is True}

    checks = asyncio.run(check())
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"checks": checks}}
