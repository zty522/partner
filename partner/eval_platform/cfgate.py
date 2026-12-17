"""cf-gate evidence-gate adapter boundary.

``cf-gate`` is **one evidence-gate adapter** among others, not part of this
evaluation base.  Its verdict/audit rules live exclusively in the standalone
cf-gate package (``cf.verdict``) and are reached through partner's existing
``partner.evolution.cfgate_adapter``.  This module contains no verdict rule:

* when cf-gate is not installed the adapter reports ``available: false`` and
  ``verdict: "inconclusive"`` (fail closed, never promote on missing evidence);
* when cf-gate is installed the call is delegated and the result is returned
  verbatim with ``delegated: true``.

The gate/evidence JSON always records this boundary so a reader can tell which
verdicts came from deterministic eval-platform checks and which (if any) came
from cf-gate.  We never modify ``~/cf-gate``.
"""
from __future__ import annotations

from typing import Any, Mapping

ADAPTER_NAME = "cf-gate"
ADAPTER_MODULE = "partner.evolution.cfgate_adapter"
DELEGATED_TO = "cf.verdict.evaluate"


def _host_adapter():
    from partner.evolution import cfgate_adapter

    return cfgate_adapter


class CFGateEvidenceAdapter:
    """Thin shell over :mod:`partner.evolution.cfgate_adapter`."""

    adapter_name = ADAPTER_NAME

    def available(self) -> bool:
        try:
            return bool(_host_adapter().cf_available())
        except Exception:  # noqa: BLE001 - missing/broken package is data
            return False

    def boundary_info(self) -> dict[str, Any]:
        """Describe the boundary without running any verdict rule."""
        import os

        available = self.available()
        host = _host_adapter()
        source: dict[str, Any] = {}
        resolver = getattr(host, "resolve_cf_source", None)
        if callable(resolver):
            try:
                source = dict(resolver() or {})
            except Exception:  # noqa: BLE001 - diagnostics only
                source = {}
        env_roots = ("PARTNER_CFGATE_ROOT", "CFGATE_ROOT", "PARTNER_CFGATE_CONFIG")
        root_configured = any(bool(os.environ.get(name, "").strip()) for name in env_roots)
        source_label = str(source.get("source") or "")
        reason = ""
        if not available:
            reason = "cf-gate package unavailable; evidence gate verdict is inconclusive"
            detail = str(source.get("reason") or "") if source else ""
            if detail:
                reason = f"{reason} ({detail})"
        return {
            "adapter": ADAPTER_NAME,
            "adapter_module": ADAPTER_MODULE,
            "delegates_to": DELEGATED_TO,
            "rules_inlined": False,
            "available": available,
            "root_configured_via_env": root_configured,
            "root_configured_via_config": source_label.startswith("config:"),
            "cf_gate_source": source_label,
            "cf_gate_root": str(source.get("root") or ""),
            "cf_gate_version": str(source.get("version") or ""),
            "cf_gate_cli": str(source.get("cli") or ""),
            "reason": reason,
        }

    def evaluate(self, contract: Mapping[str, Any], arm_results: Mapping[str, Any]) -> dict[str, Any]:
        """Delegate one evidence-gate verdict to cf-gate (no local rules)."""
        host = _host_adapter()
        if not host.cf_available():
            return {
                "adapter": ADAPTER_NAME,
                "delegated": False,
                "available": False,
                "verdict": "inconclusive",
                "reason": "cf-gate package unavailable; verdict not computed by eval_platform",
                "effect": {},
                "dirty_arm": False,
                "dirty_arms": {},
                "checks": {},
            }
        try:
            result = dict(host.evaluate_verdict(contract, arm_results))
        except Exception as exc:  # noqa: BLE001 - fail closed, never inline rules
            return {
                "adapter": ADAPTER_NAME,
                "delegated": False,
                "available": True,
                "verdict": "inconclusive",
                "reason": f"cf-gate delegation failed: {type(exc).__name__}: {exc}",
                "effect": {},
                "dirty_arm": False,
                "dirty_arms": {},
                "checks": {},
            }
        return {
            "adapter": ADAPTER_NAME,
            "delegated": True,
            "available": True,
            "verdict": str(result.get("verdict") or "inconclusive"),
            "reason": str(result.get("reason") or ""),
            "effect": result.get("effect") or {},
            "dirty_arm": bool(result.get("dirty_arm")),
            "dirty_arms": result.get("dirty_arms") or {},
            "checks": result.get("checks") or {},
        }


def evidence_boundary() -> dict[str, Any]:
    return CFGateEvidenceAdapter().boundary_info()


__all__ = [
    "ADAPTER_MODULE",
    "ADAPTER_NAME",
    "CFGateEvidenceAdapter",
    "DELEGATED_TO",
    "evidence_boundary",
]
