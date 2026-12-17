"""Evidence-gate adapter slot for the evaluation base.

The external evidence-gate adapter is intentionally **not wired in this
version**: the slot is left empty.  No external verdict package is imported
and no external path is read; this module contains no verdict rule:

* the adapter reports ``available: false`` and
  ``verdict: "inconclusive"`` (fail closed, never promote on missing evidence);
* nothing is delegated to an external package (``delegated: false``).

The gate/evidence JSON always records this boundary so a reader can tell which
verdicts came from deterministic eval-platform checks and that no external
evidence-gate verdicts were computed.
"""
from __future__ import annotations

from typing import Any, Mapping

ADAPTER_NAME = ""
ADAPTER_MODULE = ""
DELEGATED_TO = ""
UNAVAILABLE_REASON = "本版未接入外部证据门适配器"


class EvidenceGateAdapter:
    """Empty evidence-gate adapter slot (no external package, no verdict rules)."""

    adapter_name = ADAPTER_NAME

    def available(self) -> bool:
        return False

    def boundary_info(self) -> dict[str, Any]:
        """Describe the boundary without running any verdict rule."""
        return {
            "adapter": ADAPTER_NAME,
            "adapter_module": ADAPTER_MODULE,
            "delegates_to": DELEGATED_TO,
            "rules_inlined": False,
            "available": False,
            "root_configured_via_env": False,
            "root_configured_via_config": False,
            "adapter_source": "",
            "adapter_root": "",
            "adapter_version": "",
            "adapter_cli": "",
            "reason": UNAVAILABLE_REASON,
        }

    def evaluate(self, contract: Mapping[str, Any], arm_results: Mapping[str, Any]) -> dict[str, Any]:
        """Return the fail-closed result for the empty slot (no local rules)."""
        return {
            "adapter": ADAPTER_NAME,
            "delegated": False,
            "available": False,
            "verdict": "inconclusive",
            "reason": UNAVAILABLE_REASON,
            "effect": {},
            "dirty_arm": False,
            "dirty_arms": {},
            "checks": {},
        }


def evidence_boundary() -> dict[str, Any]:
    return EvidenceGateAdapter().boundary_info()


__all__ = [
    "ADAPTER_MODULE",
    "ADAPTER_NAME",
    "DELEGATED_TO",
    "EvidenceGateAdapter",
    "UNAVAILABLE_REASON",
    "evidence_boundary",
]
