"""Legacy instance-host shim (QQ transport removed).

The product exposes exactly one user entry now: the web workbench
(``partner/web`` + ``scripts/runtime/run_partner_web.py``).  The QQ transport
host and its ``shells.frontend.qq_bot`` bridge were removed together with the
other non-web entries, so this module stays importable only to fail loudly if
some retired supervisor still tries to start a channel host.
"""
from __future__ import annotations


class InstanceHost:
    """Removed QQ transport host (kept for import compatibility)."""

    def __init__(self, workspace: str, instance_id: str = "01"):
        self.workspace = workspace
        self.instance_id = instance_id

    def run(self) -> None:
        raise RuntimeError(
            "InstanceHost (QQ transport) was removed: the web workbench is the "
            "only user entry; start scripts/runtime/run_partner_web.py instead"
        )


def run_instance_host(workspace: str, instance_id: str = "01") -> None:
    InstanceHost(workspace, instance_id).run()


__all__ = ["InstanceHost", "run_instance_host"]
