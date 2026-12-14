"""Independent evidence gate component (Partner component protocol v1)."""

from .component import (
    COMPONENT_KIND,
    COMPONENT_NAME,
    COMPONENT_SUMMARY,
    COMPONENT_VERSION,
    EMITTED_EVENTS,
    EVENT_EVIDENCE_RECORDED,
    EVENT_PROMOTION_VERDICT,
    EvidenceGateComponent,
    build,
    verify_ledger_chain,
)

__all__ = [
    "COMPONENT_KIND",
    "COMPONENT_NAME",
    "COMPONENT_SUMMARY",
    "COMPONENT_VERSION",
    "EMITTED_EVENTS",
    "EVENT_EVIDENCE_RECORDED",
    "EVENT_PROMOTION_VERDICT",
    "EvidenceGateComponent",
    "build",
    "verify_ledger_chain",
]
