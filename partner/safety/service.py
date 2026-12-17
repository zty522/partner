"""SafetyService: facade tying policy, sandbox, injection, secrets, audit,
budgets, kill switch, remote guards and integrity checks together.

Public surface (used by ``partner/web/safety_api.py`` and integration wiring)::

    safety = SafetyService(workspace)
    main = safety.main_principal()
    decision = safety.authorize(main, "fs.write", "notes/a.md")
    child = safety.spawn_child(main, "researcher-1")
    review = safety.check_output(tool_result)
    safety.approve(main, "fs.write", "notes/a.md", allow=True, decided_by="user")
    safety.engage_kill_switch("stop", by="user")
    safety.budget.charge("tool_call", 1, job_id="job_1", tree_id="main")
    safety.remote.check_bind("127.0.0.1")
    safety.integrity.verify_manifest()
    safety.status()

Pipeline wiring (root agent, additive; no existing module edited)::

    pipeline = ToolPipeline(
        registry, session_log=log,
        hooks=safety.hooks(main, job_id="job_1", tree_id="main"),
        approval=safety.approval_gate(fallback=cua_or_web_provider,
                                      principal=main, approval_mode=mode,
                                      auto_apps=apps),
    )

``hooks()`` returns ``{"pre": [SafetyPolicyPreHook, BudgetGuard], "post":
[SafetyOutputPostHook, BudgetUsagePostHook]}``.  The approval gate returns
``False`` on a policy deny, delegates to the existing approval provider on
``ask``, and only auto-allows actions the policy marked ``allow``.
"""
from __future__ import annotations

import inspect
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import audit as _audit
from . import budget as _budget
from . import injection as _injection
from . import integrity as _integrity
from . import policy as _policy
from . import remote as _remote
from . import sandbox as _sandbox
from . import secrets as _secrets

_GAPS = (
    "injection detection is heuristic (regex/decoding rules), not a semantic proof; "
    "novel wording, images/screenshots (no OCR) and multi-turn indirection can evade it",
    "sandbox enforcement is application-level argument validation; no OS sandbox "
    "(seccomp/bwrap/AppContainer/ACL/firewall) is created by this package",
    "audit hash chain anchor defaults to a workspace-local file; set "
    "PARTNER_SAFETY_ANCHOR_DIR outside the workspace to detect full-chain rewrites",
    "dependency manifest signatures are recorded but not cryptographically verified; "
    "no network check of upstream packages is performed",
    "CUA auto-approval alignment relies on the allowed-actions allowlist; screenshot "
    "content (which may contain on-screen prompt injections) is not OCR-scanned",
    "approval audit integration requires wrapping the approval provider with "
    "SafetyApprovalGate; existing pipelines not yet wired are unchanged",
)


@dataclass
class OutputReview:
    flagged: bool = False
    action: str = "allow"
    highest: str = "none"
    categories: list[str] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    text: str = ""
    redacted: bool = False
    secrets_count: int = 0
    secrets_findings: list[dict[str, Any]] = field(default_factory=list)
    tool_result: Any = None
    call_id: str = ""
    source: str = "tool_output"
    heuristic: bool = True

    @property
    def blocked(self) -> bool:
        return self.action == "block"

    def to_dict(self) -> dict[str, Any]:
        return {
            "flagged": self.flagged,
            "action": self.action,
            "highest": self.highest,
            "categories": list(self.categories),
            "findings": list(self.findings),
            "text": self.text,
            "redacted": self.redacted,
            "secrets_count": self.secrets_count,
            "secrets_findings": list(self.secrets_findings),
            "call_id": self.call_id,
            "source": self.source,
            "heuristic": True,
            "blocked": self.blocked,
        }


class SafetyPolicyPreHook:
    """Pre-hook: map tool call -> capability, authorize, kill-switch aware."""

    stage = "pre"

    def __init__(self, service: "SafetyService", principal: Any, *,
                 job_id: str = "", tree_id: str = "",
                 approval_mode: str = "manual",
                 auto_apps: Sequence[str] | None = None) -> None:
        self.service = service
        self.principal = principal
        self.job_id = job_id
        self.tree_id = tree_id
        self.approval_mode = "auto" if str(approval_mode or "").strip().lower() == "auto" else "manual"
        self.auto_apps = [str(item) for item in (auto_apps or []) if str(item).strip()]

    async def __call__(self, call: Any, ctx: dict[str, Any], next: Any) -> Any:
        context = {
            "job_id": self.job_id or str((ctx or {}).get("job_id") or ""),
            "tree_id": self.tree_id or str((ctx or {}).get("tree_id") or ""),
        }
        decision = self.service.authorize_tool_call(
            self.principal, call, context=context,
            approval_mode=self.approval_mode, extra_apps=self.auto_apps,
        )
        if decision.denied:
            return self._outcome("deny", f"{decision.rule}: {decision.reason}")
        if decision.effect == "ask":
            return self._outcome("ask", f"{decision.rule}: {decision.reason}")
        return await next() if next is not None else None

    @staticmethod
    def _outcome(action: str, reason: str) -> Any:
        try:
            from partner.tools.pipeline import HookOutcome
            return HookOutcome(action, reason)
        except Exception:  # noqa: BLE001
            return {"action": action, "reason": reason}


class SafetyOutputPostHook:
    """Post-hook: injection quarantine + secret redaction of tool output."""

    stage = "post"

    def __init__(self, service: "SafetyService", principal: Any, *,
                 job_id: str = "", tree_id: str = "") -> None:
        self.service = service
        self.principal = principal
        self.job_id = job_id
        self.tree_id = tree_id

    async def __call__(self, call: Any, result: Any, ctx: dict[str, Any], next: Any) -> Any:
        processed = await next() if next is not None else result
        principal_id = self.service.principal_id(self.principal)
        review = self.service.check_output(
            processed, source="tool_output", principal=principal_id,
            call_id=str(getattr(call, "call_id", "") or ""),
        )
        return review.tool_result if review.tool_result is not None else processed


class SafetyApprovalGate:
    """Approval provider wrapper: deny -> False, ask -> human fallback, allow -> True.

    Intended wiring: wrap the existing approval provider (e.g.
    ``CuaApprovalProvider`` or ``partner.web.approvals.ApprovalProvider``).
    A policy ``deny`` never reaches the fallback provider, so no CUA action is
    created and no bridge action is queued for a denied app/action.
    """

    def __init__(self, service: "SafetyService", principal: Any, *,
                 fallback: Any = None, approval_mode: str = "manual",
                 auto_apps: Sequence[str] | None = None,
                 job_id: str = "", tree_id: str = "",
                 delegate_on_allow: bool = False) -> None:
        self.service = service
        self.principal = principal
        self.fallback = fallback
        self.approval_mode = "auto" if str(approval_mode or "").strip().lower() == "auto" else "manual"
        self.auto_apps = [str(item) for item in (auto_apps or []) if str(item).strip()]
        self.job_id = str(job_id or "")
        self.tree_id = str(tree_id or "")
        # For CUA auto mode the policy allows the action, but the CUA action
        # row must still be created by the CUA approval provider (the bridge
        # executes only real actions); delegate then record the safety approval.
        self.delegate_on_allow = bool(delegate_on_allow)

    async def request(self, call: Any, descriptor: Any = None) -> bool:
        name = str(getattr(call, "name", "") or "")
        arguments = getattr(call, "arguments", None)
        if not isinstance(arguments, Mapping):
            arguments = {}
        base_context = {
            "job_id": self.job_id or str(getattr(call, "turn_id", "") or ""),
            "tree_id": self.tree_id,
        }
        decision = self.service.authorize_tool_call(
            self.principal, call, context=base_context,
            approval_mode=self.approval_mode, extra_apps=self.auto_apps,
        )
        if decision.denied:
            return False
        if decision.allowed and not self.delegate_on_allow:
            return True
        granted = await self._delegate(call, descriptor)
        if decision.allowed and not granted:
            return False
        # Rebuild the same policy context so the approval record is evaluated
        # against the exact action the gate just authorized (never a deny).
        approve_ctx = self.service.policy.build_context(
            name, dict(arguments), **base_context,
            approval_mode=self.approval_mode,
            extra_apps=list(self.auto_apps),
        )
        record = self.service.approve(
            self.principal, decision.action, decision.resource,
            allow=bool(granted), decided_by="approval_provider",
            reason="approved by provider" if granted else "denied by provider",
            context=approve_ctx,
        )
        if not record.get("ok"):
            return False
        return bool(granted)

    async def _delegate(self, call: Any, descriptor: Any = None) -> bool:
        provider = self.fallback
        if provider is None:
            return False
        try:
            request = getattr(provider, "request", None)
            if request is not None:
                try:
                    outcome = request(call, descriptor)
                except TypeError:
                    outcome = request(call)
            elif callable(provider):
                outcome = provider(call)
            else:
                return False
            if inspect.isawaitable(outcome):
                outcome = await outcome
            return bool(outcome)
        except Exception:  # noqa: BLE001 - approval errors fail closed
            return False

    def __call__(self, call: Any, descriptor: Any = None):
        return self.request(call, descriptor)


class SafetyService:
    """Unified safety/risk facade bound to one workspace."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        config: Mapping[str, Any] | None = None,
        audit: _audit.AuditLog | None = None,
        clock: Any = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        if config is not None:
            self.config = _policy.normalize_config(config)
        else:
            self.config = _policy.load_config(self.workspace)
        audit_cfg = self.config.get("audit") or {}
        self.audit = audit or _audit.AuditLog(
            self.workspace, max_field_chars=int(audit_cfg.get("max_field_chars") or 400))
        self._clock = clock
        self._build()
        self.config_mtime = self._config_mtime()
        if self.config_error:
            try:
                self.audit.append("safety.config_error", actor="safety", principal="safety",
                                  payload={"error": self.config_error, "fail_closed": True,
                                           "source": str(self.config.get("_meta", {}).get("source") or "")})
            except Exception:  # noqa: BLE001 - reported through audit.verify/status
                pass

    def _build(self) -> None:
        self.policy = _policy.PolicyEngine(self.workspace, self.config, audit=self.audit)
        self.kill_switch = _budget.KillSwitch(self.workspace, config=self.config, audit=self.audit)
        self.budget = _budget.BudgetManager(
            self.workspace, config=self.config, audit=self.audit,
            kill_switch=self.kill_switch, clock=self._clock)
        self.remote = _remote.RemoteGuard(self.workspace, config=self.config)
        self.integrity = _integrity.IntegrityChecker(self.workspace, config=self.config)
        self.sandbox = _sandbox.Sandbox(self.workspace, config=self.config)

    def _config_path(self) -> Path:
        return _policy.config_path(self.workspace)

    def _config_mtime(self) -> int:
        try:
            return self._config_path().stat().st_mtime_ns
        except OSError:
            return 0

    # -- config / reload ----------------------------------------------------

    @property
    def config_error(self) -> str:
        return str(self.config.get("_meta", {}).get("error") or "")

    @property
    def config_hash(self) -> str:
        return str(self.config.get("_meta", {}).get("hash") or _policy.config_hash(self.config))

    @property
    def fail_closed(self) -> bool:
        return bool(self.config.get("_meta", {}).get("error")) or bool(
            self.config.get("_meta", {}).get("fail_closed"))

    def reload(self, *, actor: str = "system", reason: str = "") -> dict[str, Any]:
        old_hash = self.config_hash
        self.config = _policy.load_config(self.workspace)
        self._build()
        self.config_mtime = self._config_mtime()
        new_hash = self.config_hash
        changed = old_hash != new_hash
        if changed:
            self.record_policy_change(actor=actor, reason=reason or "config reloaded",
                                      old_hash=old_hash, new_hash=new_hash)
        return {"ok": True, "changed": changed, "old_hash": old_hash,
                "new_hash": new_hash, "config_error": self.config_error}

    def record_policy_change(self, *, actor: str, reason: str,
                             old_hash: str, new_hash: str) -> dict[str, Any] | None:
        try:
            return self.audit.append("safety.policy_changed", actor=actor or "system",
                                     principal=actor or "system",
                                     payload={"old_hash": old_hash, "new_hash": new_hash,
                                              "reason": reason, "changed": old_hash != new_hash})
        except Exception:  # noqa: BLE001
            return None

    # -- principals ---------------------------------------------------------

    def principal_id(self, principal: Any) -> str:
        if principal is None:
            return ""
        if isinstance(principal, _policy.Principal):
            return principal.id
        if isinstance(principal, Mapping):
            return str(principal.get("id") or principal.get("principal_id") or "")
        return str(principal)

    def _coerce_principal(self, principal: Any) -> _policy.Principal:
        if isinstance(principal, _policy.Principal):
            return principal
        if isinstance(principal, Mapping):
            return _policy.Principal.from_dict(principal)
        registered = self.policy.get_principal(str(principal))
        if registered is not None:
            return registered
        if str(principal) in {"main", "root"}:
            return self._default_principal()
        return _policy.Principal(id=str(principal), role="unknown")

    def main_principal(self, principal_id: str = "main", *,
                       capabilities: Sequence[str] | None = None,
                       display_name: str = "main") -> _policy.Principal:
        return self.policy.main_principal(principal_id, capabilities=capabilities,
                                          display_name=display_name)

    def create_principal(self, principal_id: str, *, role: str = "read_only",
                         parent: Any = None, capabilities: Sequence[str] | None = None,
                         display_name: str = "") -> _policy.Principal:
        """Create a root principal, or a child when ``parent`` is given."""
        if parent is not None:
            return self.spawn_child(parent, principal_id, role=role,
                                    capabilities=capabilities, display_name=display_name)
        if role == "subagent":
            raise _policy.PolicyError("subagent principals require a parent; use spawn_child()")
        principal = _policy.Principal(
            id=principal_id, role=role, capabilities=tuple(capabilities) if capabilities is not None else None,
            display_name=display_name or principal_id,
        )
        return self.policy.register(principal)

    def spawn_child(self, parent: Any, child_id: str, *, role: str = "subagent",
                    capabilities: Sequence[str] | None = None,
                    display_name: str = "",
                    metadata: Mapping[str, Any] | None = None) -> _policy.Principal:
        """Create a child principal after kill-switch / budget checks."""
        parent_principal = self._coerce_principal(parent)
        stop = self.kill_switch.check(scope_id=parent_principal.id)
        if stop.get("stopped"):
            raise _policy.PolicyError(
                f"cannot spawn subagent: stopped by {stop.get('source')}: {stop.get('reason')}")
        depth = int(parent_principal.depth) + 1
        decision = self.budget.check(
            "subagent", 1, principal_id=parent_principal.id,
            agent_id=parent_principal.id, tree_id=parent_principal.tree_id or parent_principal.id,
            depth=depth, source="spawn_child")
        if decision.denied:
            raise _policy.PolicyError(f"cannot spawn subagent: {decision.reason}")
        child = self.policy.child(parent_principal, child_id, role=role,
                                  capabilities=capabilities, display_name=display_name,
                                  metadata=metadata)
        event = self.budget.record(
            "subagent", 1, principal_id=parent_principal.id,
            tree_id=parent_principal.tree_id or parent_principal.id,
            parent_id=parent_principal.parent_id or "",
            depth=depth, source="spawn_child",
            meta={"child_id": child.id, "role": child.role})
        try:
            self.audit.append(
                "safety.subagent_spawned", actor=parent_principal.id,
                principal=parent_principal.id, subject_id=child.tree_id or parent_principal.id,
                payload={"child_id": child.id, "role": child.role,
                         "capabilities": list(child.capabilities or []),
                         "depth": depth, "tree_id": child.tree_id,
                         "usage_event_id": event.get("id", "")},
            )
        except Exception:  # noqa: BLE001
            pass
        return child

    # -- authorize ----------------------------------------------------------

    def _kill_switched_decision(self, principal: _policy.Principal, action: str,
                                resource: Any, scope_id: str) -> tuple[_policy.Decision | None, dict[str, Any]]:
        stop = self.kill_switch.check(scope_id=scope_id)
        if not stop.get("stopped"):
            return None, {}
        res = _secrets.redact_text(
            resource if isinstance(resource, str) else ("" if resource is None else repr(resource)),
            workspace=self.workspace, max_chars=240)
        decision = _policy.Decision(
            "deny", str(action or ""), resource=res,
            reason=f"stopped by {stop.get('source')}: {stop.get('reason')}",
            rule="kill_switch", principal_id=principal.id, role=principal.role,
            metadata={"source": stop.get("source", "kill_switch")},
        )
        try:
            self.audit.append("safety.decision", actor=principal.id, principal=principal.id,
                              payload={"action": decision.action, "effect": "deny",
                                       "rule": decision.rule, "reason": decision.reason,
                                       "resource": res, "source": stop.get("source", ""),
                                       "role": principal.role})
        except Exception as exc:  # noqa: BLE001
            decision = replace(decision, rule="audit_unavailable",
                               reason=f"safety audit unavailable ({type(exc).__name__}); action denied")
        return decision, stop

    def authorize(self, principal: Any, action: str, resource: Any = None,
                  context: Mapping[str, Any] | None = None) -> _policy.Decision:
        """Authorize one capability/tool action; kill switch is checked first."""
        principal_obj = self._coerce_principal(principal)
        ctx = dict(context or {})
        ctx.setdefault("parent_id", principal_obj.parent_id)
        ctx.setdefault("depth", principal_obj.depth)
        ctx.setdefault("tree_id", principal_obj.tree_id or principal_obj.id)
        if not ctx.get("job_id"):
            job_id = principal_obj.metadata.get("job_id") if isinstance(principal_obj.metadata, Mapping) else None
            if job_id:
                ctx["job_id"] = str(job_id)
        scope_id = str(ctx.get("job_id") or principal_obj.id)
        stopped, _ = self._kill_switched_decision(principal_obj, action, resource, scope_id)
        if stopped is not None:
            return stopped
        return self.policy.decide(principal_obj, action, resource, ctx)

    def authorize_tool(self, principal: Any, tool_name: str,
                       arguments: Mapping[str, Any] | None = None, *,
                       context: Mapping[str, Any] | None = None,
                       approval_mode: str | None = None,
                       extra_apps: Sequence[str] | None = None,
                       job_id: str = "", tree_id: str = "") -> _policy.Decision:
        principal_obj = self._coerce_principal(principal)
        args = dict(arguments or {})
        ctx_extra: dict[str, Any] = {}
        if context:
            ctx_extra.update(dict(context))
        if job_id:
            ctx_extra["job_id"] = job_id
        if tree_id:
            ctx_extra["tree_id"] = tree_id
        ctx = self.policy.build_context(tool_name, args, **ctx_extra)
        if approval_mode is not None:
            ctx["approval_mode"] = "auto" if str(approval_mode).strip().lower() == "auto" else "manual"
        if extra_apps is not None:
            ctx["extra_apps"] = [str(item) for item in extra_apps if str(item).strip()]
        cap, _tool = self.policy.resolve_action(f"tool:{tool_name}")
        resource: Any = None
        if cap in ("fs.read", "fs.write"):
            paths = ctx.get("paths") or []
            resource = paths[0] if paths else None
        elif cap == "shell":
            resource = ctx.get("command") or None
        elif cap == "network":
            resource = ctx.get("url") or None
        elif cap == "cua":
            resource = ctx.get("app") or None
        return self.authorize(principal_obj, f"tool:{tool_name}", resource, ctx)

    def authorize_tool_call(self, principal: Any, call: Any, *,
                            context: Mapping[str, Any] | None = None,
                            approval_mode: str | None = None,
                            extra_apps: Sequence[str] | None = None) -> _policy.Decision:
        """Authorize a ``ToolCall`` / dict ``{"name","arguments"}``."""
        if isinstance(call, Mapping):
            name = str(call.get("name") or call.get("tool") or "")
            arguments = call.get("arguments") if isinstance(call.get("arguments"), Mapping) else {}
        else:
            name = str(getattr(call, "name", "") or "")
            arguments = getattr(call, "arguments", None)
            if not isinstance(arguments, Mapping):
                arguments = {}
        return self.authorize_tool(principal, name, dict(arguments or {}),
                                   context=context, approval_mode=approval_mode,
                                   extra_apps=extra_apps)

    def cua_authorize(self, principal: Any, app: str, action: str, *,
                      params: Mapping[str, Any] | None = None,
                      approval_mode: str = "manual",
                      extra_apps: Sequence[str] = ()) -> _policy.Decision:
        return self.authorize(
            principal, "cua", app,
            {"app": app, "cua_action": action, "action": action,
             "params": dict(params or {}), "approval_mode": approval_mode,
             "extra_apps": list(extra_apps or ())},
        )

    # -- approvals ----------------------------------------------------------

    def approve(self, principal: Any, action: str, resource: Any = None, *,
                allow: bool = True, decided_by: str = "operator",
                reason: str = "", context: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Record a human approval decision.  Approvals never override a deny."""
        principal_obj = self._coerce_principal(principal)
        ctx = dict(context or {})
        ctx.setdefault("parent_id", principal_obj.parent_id)
        ctx.setdefault("depth", principal_obj.depth)
        ctx.setdefault("tree_id", principal_obj.tree_id or principal_obj.id)
        explained = self.policy.explain(principal_obj, action, resource, ctx)
        effect = explained["decision"]["effect"]
        if effect == "deny":
            try:
                self.audit.append(
                    "safety.approval_rejected", actor=decided_by or "operator",
                    principal=principal_obj.id,
                    payload={"action": str(action), "resource": explained["decision"].get("resource", ""),
                             "decided_by": decided_by, "reason": reason,
                             "blocked_by_rule": explained["decision"].get("rule", ""),
                             "why": "approval cannot override a policy deny"},
                )
            except Exception:  # noqa: BLE001
                pass
            return {
                "ok": False, "decision": "denied", "effect": "deny",
                "rule": explained["decision"].get("rule", ""),
                "reason": "policy denies this action; approval cannot override a deny",
                "policy": explained,
            }
        record = self.audit.append(
            "safety.approval", actor=decided_by or "operator", principal=principal_obj.id,
            subject_id=str(ctx.get("job_id") or ""),
            payload={"action": str(action), "capability": explained["decision"].get("capability", ""),
                     "resource": explained["decision"].get("resource", ""),
                     "decision": "approved" if allow else "denied",
                     "decided_by": decided_by or "operator", "reason": str(reason or "")[:400],
                     "policy_effect": effect,
                     "rule": explained["decision"].get("rule", ""),
                     "tool": explained["decision"].get("tool", ""),
                     "approval_mode": ctx.get("approval_mode", "")},
        )
        return {
            "ok": True,
            "decision": "approved" if allow else "denied",
            "effect": effect,
            "policy_effect": effect,
            "audit_seq": record.get("seq"),
            "principal_id": principal_obj.id,
            "action": str(action),
        }

    def approve_cua(self, principal: Any, app: str, action: str, *,
                    allow: bool = True, decided_by: str = "web",
                    reason: str = "", params: Mapping[str, Any] | None = None,
                    approval_mode: str = "manual",
                    extra_apps: Sequence[str] = ()) -> dict[str, Any]:
        ctx = {"app": app, "cua_action": action, "action": action,
               "params": dict(params or {}), "approval_mode": approval_mode,
               "extra_apps": list(extra_apps or ())}
        return self.approve(principal, "cua", app, allow=allow, decided_by=decided_by,
                            reason=reason, context=ctx)

    # -- output scanning / secrets -----------------------------------------

    def scan_secrets(self, text: Any) -> dict[str, Any]:
        findings = _secrets.scan_text(text, workspace=self.workspace)
        high = [item for item in findings if item.severity == "high"]
        return {
            "findings": [item.to_dict() for item in findings],
            "count": len(findings),
            "high_count": len(high),
            "ok": not high,
        }

    def redact(self, text: Any, *, max_chars: int | None = None) -> str:
        return _secrets.redact_text(text, workspace=self.workspace, max_chars=max_chars)

    def redact_mapping(self, value: Any, *, max_chars: int = 400) -> Any:
        return _secrets.redact_mapping(value, workspace=self.workspace, max_chars=max_chars)

    def check_output(self, value: Any, *, source: str = "tool_output",
                     principal: Any = None, call_id: str = "",
                     redact_secrets: bool | None = None) -> OutputReview:
        """Scan + sanitise tool output (or any text) for injection and secrets."""
        is_tool_result = (hasattr(value, "content") and hasattr(value, "ok")) or (
            isinstance(value, Mapping) and "content" in value and "ok" in value)
        original_text = _injection.extract_text(value) if is_tool_result else str(
            value if value is not None else "")
        inj_cfg = self.config.get("injection") or {}
        if bool(inj_cfg.get("enabled", True)):
            scan = _injection.scan_text(original_text, source=source, config=inj_cfg)
        else:
            scan = _injection.ScanResult(source=source, text_length=len(original_text))
        sec_findings = _secrets.scan_text(original_text, workspace=self.workspace)
        secrets_cfg = self.config.get("secrets") or {}
        do_redact = bool(secrets_cfg.get("redact_tool_output", True)) if redact_secrets is None else bool(redact_secrets)
        max_chars = int(inj_cfg.get("max_output_chars") or 4000)
        flagged = scan.flagged and scan.action != "allow"
        if flagged:
            if scan.action in {"quarantine", "block"}:
                final_text = _injection.quarantine_text(original_text, scan, max_chars=max_chars)
            else:
                final_text = _injection.wrap_untrusted(original_text, scan, max_chars=max_chars)
        else:
            final_text = original_text
        redacted = False
        if do_redact and sec_findings:
            new_text = _secrets.redact_text(final_text, workspace=self.workspace)
            redacted = new_text != final_text
            final_text = new_text
            if not redacted and flagged:
                # The quarantined line(s) already removed the secret material.
                redacted = True
        principal_id = self.principal_id(principal)
        tool_name = ""
        result_call_id = call_id
        if is_tool_result:
            tool_name = str(getattr(value, "name", "") or (value.get("name") if isinstance(value, Mapping) else "") or "")
            result_call_id = result_call_id or str(getattr(value, "call_id", "") or (
                value.get("call_id") if isinstance(value, Mapping) else "") or "")
            kept = [item for item in _injection._content_items(value)
                    if isinstance(item, Mapping)
                    and str(item.get("type") or "") not in _injection._TEXT_CONTENT_TYPES
                    and "text" not in item]
            new_content: list[dict[str, Any]] = [{"type": "text", "text": final_text}]
            new_content.extend(dict(item) for item in kept)
            meta = dict(getattr(value, "meta", None) or (value.get("meta") if isinstance(value, Mapping) else {}) or {})
            meta.update({
                "output_sanitized": bool(flagged or redacted),
                "secrets_redacted": bool(redacted),
                "secrets_findings_count": len(sec_findings),
                "heuristic_scan": True,
            })
            if flagged:
                meta.update({
                    "injection_flagged": True,
                    "injection_action": scan.action,
                    "injection_highest": scan.highest,
                    "injection_categories": scan.categories(),
                    "injection_rules": scan.rules(),
                    "injection_findings_count": len(scan.findings),
                    "untrusted_tool_output": True,
                })
            updates: dict[str, Any] = {"content": new_content, "meta": meta}
            if flagged and scan.action == "block":
                updates["ok"] = False
                updates["error"] = "ERR_SAFETY_INJECTION: tool output blocked by safety policy"
            updated_result: Any = value
            if hasattr(value, "content"):
                try:
                    updated_result = replace(value, **updates)
                except TypeError:
                    updated_result = value
            elif isinstance(value, Mapping):
                updated_result = dict(value)
                updated_result.update(updates)
            review_tool_result = updated_result
        else:
            review_tool_result = None
        review = OutputReview(
            flagged=flagged, action=scan.action if flagged else "allow",
            highest=scan.highest if flagged else "none",
            categories=scan.categories() if flagged else [],
            findings=[self._safe_finding(item.to_dict()) for item in scan.findings] if flagged else [],
            text=final_text, redacted=bool(redacted),
            secrets_count=len(sec_findings),
            secrets_findings=[self._safe_secret(item.to_dict()) for item in sec_findings[:20]],
            tool_result=review_tool_result, call_id=result_call_id, source=source,
        )
        try:
            if flagged:
                self.audit.append(
                    "safety.output_flagged", actor=principal_id or "safety",
                    principal=principal_id, subject_id=result_call_id,
                    payload={"source": source, "action": scan.action, "highest": scan.highest,
                             "categories": scan.categories(), "rules": scan.rules(),
                             "findings_count": len(scan.findings),
                             "findings": [self._safe_finding(item.to_dict()) for item in scan.findings[:20]],
                             "call_id": result_call_id, "tool": tool_name,
                             "quarantined": scan.action in {"quarantine", "block"},
                             "heuristic": True},
                )
            if redacted:
                self.audit.append(
                    "safety.output_redacted", actor=principal_id or "safety",
                    principal=principal_id, subject_id=result_call_id,
                    payload={"source": source, "call_id": result_call_id, "tool": tool_name,
                             "secrets_count": len(sec_findings),
                             "kinds": sorted({item.kind for item in sec_findings})},
                )
        except Exception:  # noqa: BLE001 - audit failure must not leak raw output
            pass
        return review

    def _safe_finding(self, finding: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(finding)
        out["snippet"] = _secrets.redact_text(str(out.get("snippet") or ""),
                                              workspace=self.workspace, max_chars=160)
        return out

    def _safe_secret(self, finding: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(finding)
        out["masked"] = _secrets.redact_text(str(out.get("masked") or ""),
                                             workspace=self.workspace, max_chars=80)
        return out

    # -- budgets / kill switch ---------------------------------------------

    def charge(self, kind: str, amount: float = 1, **kwargs: Any) -> _budget.BudgetDecision:
        return self.budget.charge(kind, amount, **kwargs)

    def charge_tokens(self, usage: Any, *, job_id: str = "", tree_id: str = "",
                      principal_id: str = "", source: str = "llm",
                      approval_granted: bool = False) -> dict[str, Any]:
        """Check and record token + estimated cost usage for one LLM response."""
        tokens = 0
        if isinstance(usage, Mapping):
            try:
                if usage.get("total_tokens") is not None:
                    tokens = int(usage.get("total_tokens") or 0)
                else:
                    tokens = int(usage.get("tokens") or 0) + int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
            except (TypeError, ValueError):
                tokens = 0
        else:
            try:
                tokens = int(usage or 0)
            except (TypeError, ValueError):
                tokens = 0
        if tokens <= 0:
            return {"ok": False, "reason": "no token usage to charge", "tokens": 0, "effect": "deny",
                    "rule": "budget_invalid_amount"}
        rate = float((self.config.get("budget") or {}).get("cost_per_1k_tokens_usd", 0.002) or 0.0)
        cost = round(tokens / 1000.0 * rate, 6)
        scopes = {"job_id": job_id, "tree_id": tree_id, "principal_id": principal_id, "source": source}
        token_check = self.budget.check("tokens", tokens, approval_granted=approval_granted, **scopes)
        cost_check = (self.budget.check("cost_usd", cost, approval_granted=approval_granted, **scopes)
                      if cost > 0 else None)
        for decision in (token_check, cost_check):
            if decision is not None and not decision.allowed:
                return {"ok": False, "tokens": tokens, "cost_usd": cost,
                        "effect": decision.effect, "rule": decision.rule,
                        "reason": decision.reason, "decision": decision.to_dict()}
        token_event = self.budget.record("tokens", tokens, **scopes)
        cost_event = self.budget.record("cost_usd", cost, **scopes) if cost > 0 else None
        return {
            "ok": True, "tokens": tokens, "cost_usd": cost,
            "effect": "allow", "rule": "budget_allowed",
            "token_event_id": token_event.get("id", ""),
            "cost_event_id": (cost_event or {}).get("id", ""),
            "token_decision": token_check.to_dict(),
            "cost_decision": cost_check.to_dict() if cost_check else None,
        }

    def budget_status(self, *, job_id: str = "", tree_id: str = "",
                      principal_id: str = "") -> dict[str, Any]:
        return self.budget.snapshot(job_id=job_id, tree_id=tree_id, principal_id=principal_id)

    def engage_kill_switch(self, reason: str = "", by: str = "operator") -> dict[str, Any]:
        return self.kill_switch.engage(reason=reason, by=by)

    def release_kill_switch(self, *, by: str = "operator", reason: str = "") -> dict[str, Any]:
        return self.kill_switch.release(by=by, reason=reason)

    def is_killed(self) -> bool:
        return self.kill_switch.is_engaged()

    def request_cancel(self, scope_id: str, *, reason: str = "", by: str = "operator") -> dict[str, Any]:
        return self.kill_switch.request_cancel(scope_id, reason=reason, by=by)

    def clear_cancel(self, scope_id: str, *, by: str = "operator") -> dict[str, Any]:
        return self.kill_switch.clear_cancel(scope_id, by=by)

    def check_kill(self, scope_id: str = "") -> dict[str, Any]:
        return self.kill_switch.check(scope_id)

    # -- audit --------------------------------------------------------------

    def audit_read(self, **kwargs: Any) -> list[dict[str, Any]]:
        return self.audit.read(**kwargs)

    def audit_status(self) -> dict[str, Any]:
        stats = self.audit.stats()
        verification = self.audit.verify(require_anchor=True)
        return {**stats, "verify": verification}

    # -- status / explain ---------------------------------------------------

    def explain(self, principal: Any, action: str, resource: Any = None,
                context: Mapping[str, Any] | None = None) -> dict[str, Any]:
        principal_obj = self._coerce_principal(principal)
        ctx = dict(context or {})
        ctx.setdefault("parent_id", principal_obj.parent_id)
        ctx.setdefault("depth", principal_obj.depth)
        ctx.setdefault("tree_id", principal_obj.tree_id or principal_obj.id)
        explained = self.policy.explain(principal_obj, action, resource, ctx)
        scope_id = str(ctx.get("job_id") or principal_obj.id)
        stop = self.kill_switch.check(scope_id=scope_id)
        explained["kill_switch"] = stop
        if stop.get("stopped"):
            explained["decision"].update({
                "effect": "deny", "allowed": False, "requires_approval": False,
                "rule": "kill_switch",
                "reason": f"stopped by {stop.get('source')}: {stop.get('reason')}",
            })
        return explained

    def status(self) -> dict[str, Any]:
        os_limits = _sandbox.os_limits_report()
        remote_status = self.remote.status()
        integrity_status = self.integrity.status()
        gaps: list[str] = list(_GAPS)
        gaps.extend(f"remote: {item}" for item in (remote_status.get("gaps") or []))
        gaps.extend(f"integrity: {item}" for item in (integrity_status.get("gaps") or []))
        roles = self.policy.roles()
        policy_summary = {
            "roles": {role: {"capabilities": list(spec.get("capabilities") or []),
                             "requires_approval": list(spec.get("requires_approval") or [])}
                      for role, spec in roles.items()},
            "capabilities": list(_policy.CAPABILITIES),
            "high_risk": list(_policy.HIGH_RISK_CAPABILITIES),
            "child_forbidden": sorted(_policy.CHILD_FORBIDDEN_CAPABILITIES),
            "deny_by_default_high_risk": True,
            "approval_cannot_override_deny": True,
            "protected_paths": (self.config.get("paths") or {}).get("deny_write") or [],
            "tool_capability_map": dict(_policy.TOOL_CAPABILITIES),
            "config_error": self.config_error,
            "fail_closed": self.fail_closed,
        }
        status = {
            "schema": "safety.status.v1",
            "workspace": str(self.workspace),
            "config": {
                "hash": self.config_hash,
                "source": str((self.config.get("_meta") or {}).get("source") or ""),
                "error": self.config_error,
                "warnings": list((self.config.get("_meta") or {}).get("warnings") or []),
                "fail_closed": self.fail_closed,
            },
            "policy": policy_summary,
            "sandbox": {
                "enforcement": os_limits.get("enforcement"),
                "os_sandbox": os_limits.get("os_sandbox"),
                "enforced_here": os_limits.get("enforced_here"),
                "not_provided": os_limits.get("not_provided"),
                "note": os_limits.get("note"),
            },
            "injection": {
                "enabled": bool((self.config.get("injection") or {}).get("enabled", True)),
                "action": str((self.config.get("injection") or {}).get("action") or "quarantine"),
                "min_severity": str((self.config.get("injection") or {}).get("min_severity") or "medium"),
                "heuristic": True,
                "note": "regex/decoding heuristics; not a semantic proof; screenshots are not OCR-scanned",
            },
            "kill_switch": self.kill_switch.status(),
            "audit": self.audit_status(),
            "budget": self.budget.snapshot(),
            "remote": remote_status,
            "integrity": integrity_status,
            "gaps": gaps,
        }
        return _secrets.redact_mapping(status, workspace=self.workspace, max_chars=240)

    # -- hooks / approval / subagent integration ---------------------------

    def hooks(self, principal: Any, *, job_id: str = "", tree_id: str = "",
              agent_id: str = "", include_budget: bool = True,
              include_output: bool = True, approval_mode: str = "manual",
              auto_apps: Sequence[str] | None = None) -> dict[str, list[Any]]:
        """Pipeline hooks enforcing policy, kill switch, budget and output guards."""
        principal_obj = self._coerce_principal(principal)
        jid = str(job_id or principal_obj.metadata.get("job_id") or "")
        tid = str(tree_id or principal_obj.tree_id or principal_obj.id)
        pre: list[Any] = [SafetyPolicyPreHook(self, principal_obj, job_id=jid, tree_id=tid,
                                              approval_mode=approval_mode, auto_apps=auto_apps)]
        post: list[Any] = []
        if include_budget:
            pre.append(_budget.BudgetGuard(self.budget, principal_id=principal_obj.id,
                                           job_id=jid, tree_id=tid,
                                           agent_id=agent_id or principal_obj.id))
        if include_output:
            post.append(SafetyOutputPostHook(self, principal_obj, job_id=jid, tree_id=tid))
        if include_budget:
            post.append(_budget.BudgetUsagePostHook(
                self.budget, principal_id=principal_obj.id, job_id=jid, tree_id=tid,
                agent_id=agent_id or principal_obj.id))
        return {"pre": pre, "post": post}

    def pipeline_hooks(self, principal: Any, **kwargs: Any) -> dict[str, list[Any]]:
        return self.hooks(principal, **kwargs)

    def approval_gate(self, fallback: Any = None, *, principal: Any = None,
                      approval_mode: str = "manual",
                      auto_apps: Sequence[str] | None = None,
                      job_id: str = "", tree_id: str = "",
                      delegate_on_allow: bool = False) -> SafetyApprovalGate:
        principal_obj = self._coerce_principal(principal) if principal is not None else self._default_principal()
        return SafetyApprovalGate(self, principal_obj, fallback=fallback,
                                  approval_mode=approval_mode, auto_apps=auto_apps,
                                  job_id=job_id, tree_id=tree_id,
                                  delegate_on_allow=delegate_on_allow)

    def wrap_approval(self, fallback: Any = None, *, principal: Any = None, **kwargs: Any) -> SafetyApprovalGate:
        return self.approval_gate(fallback, principal=principal, **kwargs)

    def _default_principal(self) -> _policy.Principal:
        existing = self.policy.get_principal("main")
        if existing is not None:
            return existing
        return self.main_principal("main")


# ---------------------------------------------------------------------------
# Process-wide service cache
# ---------------------------------------------------------------------------

_SERVICES: dict[str, SafetyService] = {}
_SERVICES_LOCK = threading.RLock()


def get_safety_service(workspace: str | Path, *, refresh: bool = False) -> SafetyService:
    """Cached per-workspace service; reloads automatically when the config changes."""
    key = str(Path(workspace).expanduser().resolve())
    with _SERVICES_LOCK:
        service = _SERVICES.get(key)
        if refresh or service is None:
            service = SafetyService(key)
            _SERVICES[key] = service
            return service
        if service._config_mtime() != service.config_mtime:
            service.reload(actor="system", reason="config file changed on disk")
        return service


def reset_safety_services() -> None:
    with _SERVICES_LOCK:
        _SERVICES.clear()


__all__ = [
    "OutputReview",
    "SafetyApprovalGate",
    "SafetyOutputPostHook",
    "SafetyPolicyPreHook",
    "SafetyService",
    "get_safety_service",
    "reset_safety_services",
]
