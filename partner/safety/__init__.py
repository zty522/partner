"""Unified safety / risk platform for the main agent and subagents.

Modules:

* :mod:`partner.safety.policy`     -- capability policy engine (roles, principal
  tree, path/command/network/CUA rules, explicit ``decide`` with reason/rule).
* :mod:`partner.safety.sandbox`    -- app-level path/command/URL validators.
* :mod:`partner.safety.injection`  -- prompt-injection / malicious-tool-output
  heuristic scanner and pipeline guard.
* :mod:`partner.safety.secrets`    -- secret/PII scanning, redaction, config and
  dependency deny-list checks.
* :mod:`partner.safety.audit`      -- append-only hash-chained safety audit.
* :mod:`partner.safety.budget`     -- rate/cost/token/turn caps, usage ledger,
  kill switch and cancel tokens.
* :mod:`partner.safety.remote`     -- host auth, loopback bind, SSRF and egress
  / exfiltration guards.
* :mod:`partner.safety.integrity`  -- release manifest / dependency / update
  source integrity checks (offline).
* :mod:`partner.safety.service`    -- ``SafetyService`` facade + pipeline hooks.

HTTP routes live in :mod:`partner.web.safety_api` (``register_safety_routes``).
"""
from __future__ import annotations

from .audit import AuditLog
from .budget import BudgetDecision, BudgetGuard, BudgetManager, KillSwitch
from .injection import InjectionGuard, ScanResult, guard_tool_result, scan_text
from .integrity import IntegrityChecker, ManifestResult, verify_manifest
from .policy import Decision, PolicyEngine, PolicyError, Principal, load_config
from .remote import RemoteGuard, validate_bind_host, verify_host_token
from .sandbox import Sandbox, validate_command, validate_path, validate_url
from .secrets import audit_requirements, redact_text, scan_text as scan_secrets
from .service import (
    OutputReview,
    SafetyApprovalGate,
    SafetyService,
    get_safety_service,
    reset_safety_services,
)

__all__ = [
    "AuditLog",
    "BudgetDecision",
    "BudgetGuard",
    "BudgetManager",
    "Decision",
    "InjectionGuard",
    "IntegrityChecker",
    "KillSwitch",
    "ManifestResult",
    "OutputReview",
    "PolicyEngine",
    "PolicyError",
    "Principal",
    "RemoteGuard",
    "SafetyApprovalGate",
    "SafetyService",
    "Sandbox",
    "ScanResult",
    "audit_requirements",
    "get_safety_service",
    "guard_tool_result",
    "load_config",
    "redact_text",
    "reset_safety_services",
    "scan_secrets",
    "scan_text",
    "validate_bind_host",
    "validate_command",
    "validate_path",
    "validate_url",
    "verify_host_token",
    "verify_manifest",
]
