"""Unified capability policy engine shared by the main agent and subagents.

Model
-----
A **principal** is the main agent, a subagent, a read-only worker or a future
service identity.  A **capability** is one coarse permission
(``fs.read``/``fs.write``/``shell``/``cua``/``network``/``memory``/``judge``/
``ledger``/``config``/``subagent``).  ``decide(principal, action, resource,
context)`` returns a :class:`Decision` with ``effect`` in
``{"allow", "deny", "ask"}``.

Invariants (config can tighten, never bypass):

* unknown roles, unknown actions and unknown tools are denied (fail closed);
* a high-risk capability that is not granted to the role is denied;
* a child principal's effective capabilities are ``role ∩ parent``; children
  never get ``judge`` / ``ledger`` / ``config`` and cannot be created without
  the parent's ``subagent`` capability or past the configured depth/width;
* filesystem actions are confined to the workspace root (symlink escapes are
  rejected) and deny-listed protected paths (approval policy, safety config,
  audit, ledger, CUA state, host token) cannot be written;
* CUA actions must pass the workspace ``config/cua.json`` allowlist; ``auto``
  approval mode is only honoured for explicitly safe actions, every mutating
  action requires manual approval;
* approval can never turn a policy ``deny`` into an allow.

Config: ``<workspace>/config/safety.json`` (or ``PARTNER_SAFETY_CONFIG``).
Missing file -> safe defaults; malformed/invalid config -> fail-closed profile
(main keeps only ``fs.read`` + ``memory``) and the error is reported in
``config["_meta"]``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import audit as _audit
from . import sandbox as _sandbox
from . import secrets as _secrets

# ---------------------------------------------------------------------------
# Capabilities / roles / tool map
# ---------------------------------------------------------------------------

CORE_CAPABILITIES: tuple[str, ...] = (
    "fs.read", "fs.write", "shell", "cua", "network", "memory", "judge", "ledger", "config",
)
#: Extension for native subagent spawning (governed by the same tree/depth rules).
CAPABILITIES: tuple[str, ...] = CORE_CAPABILITIES + ("subagent",)
HIGH_RISK_CAPABILITIES: tuple[str, ...] = (
    "fs.write", "shell", "cua", "network", "judge", "ledger", "config", "subagent",
)
#: Hard floor: a non-root principal can never hold these, whatever the config says.
CHILD_FORBIDDEN_CAPABILITIES: frozenset[str] = frozenset({"judge", "ledger", "config"})

TOOL_CAPABILITIES: dict[str, str] = {
    # filesystem
    "fs_read": "fs.read", "fs_list": "fs.read", "fs_glob": "fs.read",
    "fs_search": "fs.read", "fs_stat": "fs.read", "fs_tree": "fs.read",
    "fs_write": "fs.write", "fs_edit": "fs.write", "fs_append": "fs.write",
    "fs_delete": "fs.write", "fs_move": "fs.write", "fs_mkdir": "fs.write",
    "fs_copy": "fs.write",
    # shell
    "shell_exec": "shell", "shell": "shell", "bash": "shell", "run_command": "shell",
    # CUA
    "computer_use": "cua", "cua": "cua",
    # network
    "http_get": "network", "http_post": "network", "http_request": "network",
    "http_fetch": "network", "fetch_url": "network", "web_fetch": "network",
    "web_search": "network",
    # memory
    "memory_get": "memory", "memory_set": "memory", "memory_search": "memory",
    "memory_list": "memory", "memory_read": "memory", "memory_write": "memory",
    # judge / ledger / config
    "judge": "judge", "judge_submission": "judge", "evaluate_submission": "judge",
    "ledger_append": "ledger", "ledger_read": "ledger", "ledger_verify": "ledger",
    "config_read": "config", "config_write": "config", "config_update": "config",
    # subagents
    "spawn_subagent": "subagent", "subagent_spawn": "subagent",
    "run_subagent": "subagent", "task": "subagent",
}

DEFAULT_ROLES: dict[str, dict[str, list[str]]] = {
    "main": {
        "capabilities": list(CAPABILITIES),
        "requires_approval": list(HIGH_RISK_CAPABILITIES),
    },
    "subagent": {
        "capabilities": ["fs.read", "fs.write", "shell", "network", "memory"],
        "requires_approval": ["fs.write", "shell", "network"],
    },
    "read_only": {
        "capabilities": ["fs.read", "memory"],
        "requires_approval": [],
    },
}

DEFAULT_DENY_READ: tuple[str, ...] = (
    ".env", ".env.*", "**/.env", "**/.env.*",
    "**/.ssh/**", "**/id_rsa*", "**/id_ed25519*", "**/*.pem", "**/*.key",
    "state/host/token", "state/cua/**", "**/.aws/credentials", "**/.netrc",
)
DEFAULT_DENY_WRITE: tuple[str, ...] = (
    "config/safety.json", "config/cua.json", "config/approval*.json",
    "state/safety/**", "state/web/approvals.json", "share/mind/governance/**",
    "state/cua/**", "state/host/**",
)

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "fail_closed": True,
    "roles": copy.deepcopy(DEFAULT_ROLES),
    "paths": {
        "extra_read_roots": [],
        "extra_write_roots": [],
        "deny_read": list(DEFAULT_DENY_READ),
        "deny_write": list(DEFAULT_DENY_WRITE),
    },
    "commands": {
        "max_length": 4000,
        "allow": [],
        "deny": [],
        "patterns": [],
        "allow_any": True,
    },
    "network": {
        "allow_schemes": ["https", "http"],
        "allow_hosts": [],
        "deny_hosts": [],
        "allow_any_host": True,
        "allow_loopback": False,
        "allow_private": False,
        "allow_metadata": False,
        "max_url_length": 2048,
    },
    "cua": {
        "enabled": True,
        "allowed_apps": [],          # additional restriction (empty = follow cua.json)
        "allowed_actions": [],       # additional restriction (empty = follow cua.json)
        "manual_required_actions": [
            "click", "type", "key", "scroll", "drag", "open",
            "local_write", "local_run", "local_delete",
        ],
        "auto_approve_actions": ["screenshot", "wait", "local_list", "local_read"],
        # Opt-in (default false = strict read-only auto): when true, CUA auto
        # mode may auto-approve any action already allowed by the CUA allowlist
        # (config/cua.json + safety cua.allowed_actions).  Needed to reconcile
        # safety auto policy with the product's explicit user-selected
        # 「自动审批」 mode (open/click/key/local_run); deny still wins.
        "auto_approve_config_actions": False,
        "allow_auto_mode": True,
    },
    "approval": {
        "protected_actions": list(HIGH_RISK_CAPABILITIES),
        "record_approvals": True,
    },
    "tools": {"map": {}},
    "injection": {
        "enabled": True,
        "action": "quarantine",   # quarantine | warn | block
        "min_severity": "medium",  # medium | high
        "max_scan_chars": 200000,
        "max_output_chars": 4000,
    },
    "secrets": {"redact_logs": True, "redact_tool_output": True},
    "audit": {"enabled": True, "record_allows": True, "max_field_chars": 400},
    "budget": {
        "enabled": True,
        "max_tool_calls_per_job": 200,
        "max_tool_calls_per_agent": 80,
        "max_tool_calls_per_tree": 400,
        "max_turns_per_job": 40,
        "max_tokens_per_job": 400000,
        "max_tokens_per_tree": 800000,
        "max_cost_usd_per_job": 5.0,
        "max_cost_usd_per_tree": 10.0,
        "max_children_per_agent": 4,
        "max_children_per_tree": 8,
        "max_depth": 2,
        "approval_threshold_ratio": 0.9,
        "cost_per_1k_tokens_usd": 0.002,
    },
    "remote": {
        "bind_hosts": ["127.0.0.1", "::1", "localhost"],
        "allow_non_loopback": False,
        "require_token": True,
        "allowed_hosts": [],
        "allow_any_host": True,
        "upload_allow_hosts": [],
        "allow_workspace_upload": False,
        "allow_remote_base_url": False,
        "max_egress_bytes": 262144,
    },
    "integrity": {
        "manifest": "config/release_manifest.json",
        "allowed_sources": list(_secrets.DEFAULT_ALLOWED_SOURCES),
        "deny_packages": list(_secrets.DEFAULT_DENY_PACKAGES),
        "require_hashes": False,
        "require_manifest": False,
        "update_source_hosts": [],
        "allow_unsigned_manifest": True,
    },
    "kill_switch": {"path": "state/safety/kill_switch.json"},
}

_ROLE_KEYS = ("capabilities", "requires_approval")
_SECTION_KEYS = ("paths", "commands", "network", "cua", "approval", "tools", "injection",
                 "secrets", "audit", "budget", "remote", "integrity", "kill_switch")
_TOP_KEYS = {"version", "fail_closed", "roles", "notes", "kill_switch"} | set(_SECTION_KEYS)


class PolicyError(RuntimeError):
    """Raised for invalid policy operations (bad config, illegal child)."""


# ---------------------------------------------------------------------------
# Decision / principal records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    effect: str  # "allow" | "deny" | "ask"
    action: str
    capability: str = ""
    resource: str = ""
    reason: str = ""
    rule: str = ""
    principal_id: str = ""
    role: str = ""
    tool: str = ""
    requires_approval: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return self.effect == "allow"

    @property
    def denied(self) -> bool:
        return self.effect == "deny"

    def to_dict(self) -> dict[str, Any]:
        return {
            "effect": self.effect,
            "allowed": self.allowed,
            "requires_approval": bool(self.requires_approval or self.effect == "ask"),
            "action": self.action,
            "capability": self.capability,
            "resource": self.resource,
            "reason": self.reason,
            "rule": self.rule,
            "principal_id": self.principal_id,
            "role": self.role,
            "tool": self.tool,
            "metadata": _secrets.redact_mapping(dict(self.metadata), max_chars=240),
        }


@dataclass(frozen=True)
class Principal:
    id: str
    role: str = "main"
    parent_id: str = ""
    tree_id: str = ""
    depth: int = 0
    capabilities: tuple[str, ...] | None = None
    display_name: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        pid = str(self.id or "").strip()
        if not pid:
            raise PolicyError("principal id is required")
        object.__setattr__(self, "id", pid)
        object.__setattr__(self, "role", str(self.role or "main"))
        object.__setattr__(self, "parent_id", str(self.parent_id or ""))
        object.__setattr__(self, "tree_id", str(self.tree_id or pid))
        object.__setattr__(self, "depth", int(self.depth or 0))
        if self.capabilities is not None:
            object.__setattr__(self, "capabilities",
                               tuple(str(item) for item in self.capabilities))
        object.__setattr__(self, "metadata", dict(self.metadata or {}))

    @property
    def is_child(self) -> bool:
        return bool(self.parent_id) or int(self.depth) > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role,
            "parent_id": self.parent_id,
            "tree_id": self.tree_id,
            "depth": self.depth,
            "capabilities": list(self.capabilities) if self.capabilities is not None else None,
            "display_name": self.display_name,
            "is_child": self.is_child,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Principal":
        raw_caps = data.get("capabilities")
        caps = None
        if raw_caps is not None:
            if isinstance(raw_caps, str):
                caps = [part.strip() for part in raw_caps.split(",") if part.strip()]
            elif isinstance(raw_caps, (list, tuple)):
                caps = [str(item) for item in raw_caps]
            else:
                caps = []
        return cls(
            id=str(data.get("id") or data.get("principal_id") or ""),
            role=str(data.get("role") or "main"),
            parent_id=str(data.get("parent_id") or ""),
            tree_id=str(data.get("tree_id") or ""),
            depth=int(data.get("depth") or 0),
            capabilities=tuple(caps) if caps is not None else None,
            display_name=str(data.get("display_name") or ""),
            metadata=dict(data.get("metadata") or {}),
        )


# ---------------------------------------------------------------------------
# Config loading (fail closed)
# ---------------------------------------------------------------------------


def config_path(workspace: str | Path) -> Path:
    override = os.environ.get("PARTNER_SAFETY_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(workspace).expanduser().resolve() / "config" / "safety.json"


def _fail_closed_profile() -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["fail_closed"] = True
    cfg["roles"] = {
        "main": {"capabilities": ["fs.read", "memory"], "requires_approval": []},
        "subagent": {"capabilities": ["fs.read", "memory"], "requires_approval": []},
        "read_only": {"capabilities": ["fs.read", "memory"], "requires_approval": []},
    }
    return cfg


def _as_list(value: Any) -> list[str] | None:
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return None


def _validate_role(name: str, raw: Any, *, base: Mapping[str, Any] | None) -> dict[str, list[str]]:
    if not isinstance(raw, Mapping):
        raise PolicyError(f"role {name!r} must be an object")
    unknown_keys = set(raw) - set(_ROLE_KEYS)
    if unknown_keys:
        raise PolicyError(f"role {name!r} has unknown keys: {sorted(unknown_keys)}")
    base_caps = list(base.get("capabilities", [])) if base else []
    base_approvals = list(base.get("requires_approval", [])) if base else []
    caps = _as_list(raw["capabilities"]) if "capabilities" in raw else base_caps
    approvals = _as_list(raw["requires_approval"]) if "requires_approval" in raw else base_approvals
    if caps is None:
        raise PolicyError(f"role {name!r}.capabilities must be a list of strings")
    if approvals is None:
        raise PolicyError(f"role {name!r}.requires_approval must be a list of strings")
    unknown_caps = [cap for cap in caps if cap not in CAPABILITIES]
    if unknown_caps:
        raise PolicyError(f"role {name!r} has unknown capabilities: {unknown_caps}")
    unknown_approvals = [cap for cap in approvals if cap not in CAPABILITIES]
    if unknown_approvals:
        raise PolicyError(f"role {name!r} has unknown requires_approval entries: {unknown_approvals}")
    return {
        "capabilities": list(dict.fromkeys(caps)),
        "requires_approval": list(dict.fromkeys(approvals)),
    }


def _normalize(raw: Mapping[str, Any] | None, *, source: str = "", error: str = "",
               warnings: Sequence[str] = ()) -> dict[str, Any]:
    base = copy.deepcopy(DEFAULT_CONFIG)
    warnings_list = list(warnings)
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise PolicyError("safety config must be a JSON object")
    unknown_top = set(raw) - _TOP_KEYS
    if unknown_top:
        warnings_list.append(f"unknown top-level keys ignored: {sorted(unknown_top)}")
    cfg = base
    if "version" in raw and not isinstance(raw["version"], int):
        raise PolicyError("version must be an integer")
    if "fail_closed" in raw:
        cfg["fail_closed"] = bool(raw["fail_closed"])
    # Roles: merge per role; config may add roles or override defaults.
    if "roles" in raw:
        raw_roles = raw["roles"]
        if not isinstance(raw_roles, Mapping) or not raw_roles:
            raise PolicyError("roles must be a non-empty object")
        roles: dict[str, dict[str, list[str]]] = {}
        for role_name, raw_role in raw_roles.items():
            role_key = str(role_name)
            base_role = DEFAULT_ROLES.get(role_key)
            try:
                roles[role_key] = _validate_role(role_key, raw_role, base=base_role)
            except PolicyError:
                raise
        for default_role in DEFAULT_ROLES:
            roles.setdefault(default_role, copy.deepcopy(DEFAULT_ROLES[default_role]))
        if "main" not in roles:
            roles["main"] = copy.deepcopy(DEFAULT_ROLES["main"])
        cfg["roles"] = roles
    for section in _SECTION_KEYS:
        if section not in raw:
            continue
        raw_section = raw[section]
        if not isinstance(raw_section, Mapping):
            raise PolicyError(f"section {section!r} must be an object")
        unknown = set(raw_section) - set(cfg.get(section, {}))
        if unknown:
            warnings_list.append(f"unknown keys in {section} ignored: {sorted(unknown)}")
        merged = copy.deepcopy(cfg.get(section, {}))
        for key, value in raw_section.items():
            if key not in merged:
                continue
            merged[key] = copy.deepcopy(value)
        cfg[section] = merged
    # Invariant floors: deny-lists are unioned with defaults, never removed.
    for deny_key, default_values in (("deny_read", DEFAULT_DENY_READ),
                                     ("deny_write", DEFAULT_DENY_WRITE)):
        configured = _as_list(cfg["paths"].get(deny_key))
        if configured is None:
            raise PolicyError(f"paths.{deny_key} must be a list")
        cfg["paths"][deny_key] = list(dict.fromkeys(list(default_values) + configured))
    # Approval floor: high-risk capabilities cannot be made approval-free by config
    # (a role can only lose the capability itself).  Unknown entries are rejected.
    configured_protected = _as_list((cfg.get("approval") or {}).get("protected_actions"))
    if configured_protected is None:
        raise PolicyError("approval.protected_actions must be a list")
    unknown_protected = [item for item in configured_protected if item not in CAPABILITIES]
    if unknown_protected:
        raise PolicyError(f"approval.protected_actions has unknown capabilities: {unknown_protected}")
    cfg["approval"]["protected_actions"] = list(dict.fromkeys(
        list(HIGH_RISK_CAPABILITIES) + configured_protected))
    for key in ("extra_read_roots", "extra_write_roots"):
        roots = _as_list(cfg["paths"].get(key))
        if roots is None:
            raise PolicyError(f"paths.{key} must be a list")
        if key.endswith("write_roots"):
            # Extra write roots are honoured for root principals only; children
            # always stay confined to the workspace.
            cfg["paths"][key] = roots
        else:
            cfg["paths"][key] = roots
    # Validate numeric / list types of budget, network, commands, cua, audit.
    for section in ("commands", "network", "cua", "approval", "injection", "secrets",
                    "audit", "budget", "remote", "integrity", "kill_switch"):
        for key, value in list(cfg[section].items()):
            if isinstance(value, list):
                cfg[section][key] = [str(item) for item in value]
    for key in ("max_length",):
        _require_positive_int(cfg["commands"].get(key), f"commands.{key}")
    for key in ("max_url_length",):
        _require_positive_int(cfg["network"].get(key), f"network.{key}")
    for key in ("max_scan_chars", "max_output_chars"):
        _require_positive_int(cfg["injection"].get(key), f"injection.{key}")
    for key in ("max_field_chars",):
        _require_positive_int(cfg["audit"].get(key), f"audit.{key}")
    for key in ("max_tool_calls_per_job", "max_tool_calls_per_agent", "max_tool_calls_per_tree",
                "max_turns_per_job", "max_tokens_per_job", "max_tokens_per_tree",
                "max_children_per_agent", "max_children_per_tree", "max_depth"):
        _require_non_negative_int(cfg["budget"].get(key), f"budget.{key}")
    for key in ("max_cost_usd_per_job", "max_cost_usd_per_tree",
                "approval_threshold_ratio", "cost_per_1k_tokens_usd"):
        _require_non_negative_number(cfg["budget"].get(key), f"budget.{key}")
    ratio = float(cfg["budget"].get("approval_threshold_ratio", 0.9))
    if not (0.0 <= ratio <= 1.0):
        raise PolicyError("budget.approval_threshold_ratio must be within [0, 1]")
    for key in ("allow_hosts", "deny_hosts", "bind_hosts", "allowed_hosts",
                "upload_allow_hosts", "allow_schemes"):
        raw_list = cfg["network"].get(key) if key in cfg["network"] else cfg["remote"].get(key)
        if raw_list is not None and not isinstance(raw_list, list):
            raise PolicyError(f"list expected for {key}")
    if not isinstance(cfg["tools"].get("map", {}), Mapping):
        raise PolicyError("tools.map must be an object")
    tool_map: dict[str, str] = {}
    for tool, cap in (cfg["tools"].get("map") or {}).items():
        if str(cap) not in CAPABILITIES:
            raise PolicyError(f"tools.map[{tool!r}] references unknown capability {cap!r}")
        tool_map[str(tool)] = str(cap)
    cfg["tools"]["map"] = tool_map
    cfg["_meta"] = {
        "source": source,
        "error": error,
        "warnings": warnings_list,
        "fail_closed": bool(error),
        "hash": "",
    }
    cfg["_meta"]["hash"] = config_hash(cfg)
    return cfg


def _require_positive_int(value: Any, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise PolicyError(f"{name} must be a positive integer")


def _require_non_negative_int(value: Any, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PolicyError(f"{name} must be a non-negative integer")


def _require_non_negative_number(value: Any, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise PolicyError(f"{name} must be a non-negative number")


def config_hash(config: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in config.items() if key != "_meta"}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_config(workspace: str | Path, *, path: str | Path | None = None) -> dict[str, Any]:
    """Load ``config/safety.json``; never raises, fails closed on bad config."""
    target = Path(path) if path is not None else config_path(workspace)
    exists = target.is_file()
    raw: Any = None
    error = ""
    warnings: list[str] = []
    if not exists:
        warnings.append(f"config file not found ({target}); using safe defaults")
    else:
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            error = f"cannot load safety config: {type(exc).__name__}: {exc}"
    if not error:
        try:
            cfg = _normalize(raw, source=str(target), warnings=warnings)
            cfg["_meta"]["exists"] = exists
            return cfg
        except PolicyError as exc:
            error = f"invalid safety config: {exc}"
    fail = _fail_closed_profile()
    fail["_meta"] = {
        "source": str(target),
        "exists": exists,
        "error": error,
        "warnings": warnings,
        "fail_closed": True,
        "hash": config_hash(fail),
    }
    return fail


def normalize_config(config: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize an in-memory config (already loaded or hand-built)."""
    if isinstance(config, Mapping) and isinstance(config.get("_meta"), Mapping) and "_meta" in config:
        return copy.deepcopy(dict(config))
    try:
        return _normalize(config or {}, source="<memory>")
    except PolicyError as exc:
        fail = _fail_closed_profile()
        fail["_meta"] = {"source": "<memory>", "exists": False,
                         "error": f"invalid safety config: {exc}", "warnings": [],
                         "fail_closed": True, "hash": config_hash(fail)}
        return fail


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class PolicyEngine:
    """Capability policy engine with principal registry and audit hook."""

    def __init__(
        self,
        workspace: str | Path,
        config: Mapping[str, Any] | None = None,
        *,
        audit: _audit.AuditLog | None = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.config = normalize_config(config) if config is not None else load_config(self.workspace)
        self.audit = audit
        self._principals: dict[str, Principal] = {}
        self._lock = threading.RLock()
        self.sandbox = _sandbox.Sandbox(self.workspace, config=self.config)

    # -- properties ---------------------------------------------------------

    @property
    def fail_closed(self) -> bool:
        return bool(self.config.get("_meta", {}).get("error")) or bool(
            self.config.get("_meta", {}).get("fail_closed"))

    @property
    def config_error(self) -> str:
        return str(self.config.get("_meta", {}).get("error") or "")

    @property
    def config_hash(self) -> str:
        return str(self.config.get("_meta", {}).get("hash") or config_hash(self.config))

    def roles(self) -> dict[str, dict[str, list[str]]]:
        return copy.deepcopy(self.config.get("roles") or {})

    def _role_spec(self, role: str) -> tuple[set[str], set[str]]:
        spec = (self.config.get("roles") or {}).get(str(role))
        if not isinstance(spec, Mapping):
            return set(), set()
        caps = {str(item) for item in (spec.get("capabilities") or [])}
        approvals = {str(item) for item in (spec.get("requires_approval") or [])}
        return caps, approvals

    # -- principal registry -------------------------------------------------

    def register(self, principal: Principal) -> Principal:
        with self._lock:
            self._principals[principal.id] = principal
        return principal

    def get_principal(self, principal_id: str) -> Principal | None:
        with self._lock:
            return self._principals.get(str(principal_id))

    def main_principal(self, principal_id: str = "main", *,
                       capabilities: Sequence[str] | None = None,
                       display_name: str = "main") -> Principal:
        principal = Principal(
            id=principal_id, role="main", tree_id=principal_id, depth=0,
            capabilities=tuple(capabilities) if capabilities is not None else None,
            display_name=display_name,
        )
        self.register(principal)
        return principal

    def child(
        self,
        parent: Principal | str,
        child_id: str,
        *,
        role: str = "subagent",
        capabilities: Sequence[str] | None = None,
        display_name: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> Principal:
        """Create a child principal whose capabilities are ``≤ parent``."""
        parent_principal = parent if isinstance(parent, Principal) else self.get_principal(str(parent))
        if parent_principal is None:
            raise PolicyError("parent principal is not registered")
        parent_caps, _ = self.effective(parent_principal)
        if "subagent" not in parent_caps:
            raise PolicyError(f"parent {parent_principal.id!r} lacks the 'subagent' capability")
        budget = self.config.get("budget") or {}
        max_depth = int(budget.get("max_depth", 2))
        depth = int(parent_principal.depth) + 1
        if depth > max_depth:
            raise PolicyError(f"subagent depth {depth} exceeds max_depth {max_depth}")
        with self._lock:
            siblings = [item for item in self._principals.values()
                        if item.parent_id == parent_principal.id]
        max_children = int(budget.get("max_children_per_agent", 4))
        if len(siblings) >= max_children:
            raise PolicyError(f"parent {parent_principal.id!r} reached max_children_per_agent={max_children}")
        role_caps, _ = self._role_spec(role)
        if role not in (self.config.get("roles") or {}):
            raise PolicyError(f"unknown role: {role}")
        wanted = set(capabilities) if capabilities is not None else set(role_caps)
        effective = (wanted & role_caps & parent_caps) - CHILD_FORBIDDEN_CAPABILITIES
        child = Principal(
            id=child_id,
            role=role,
            parent_id=parent_principal.id,
            tree_id=parent_principal.tree_id or parent_principal.id,
            depth=depth,
            capabilities=tuple(sorted(effective)),
            display_name=display_name or child_id,
            metadata=dict(metadata or {}),
        )
        self.register(child)
        return child

    def _coerce_principal(self, principal: Principal | Mapping[str, Any] | str) -> Principal:
        if isinstance(principal, Principal):
            return principal
        if isinstance(principal, Mapping):
            return Principal.from_dict(principal)
        registered = self.get_principal(str(principal))
        if registered is not None:
            return registered
        return Principal(id=str(principal), role="unknown")

    def effective(self, principal: Principal | Mapping[str, Any] | str) -> tuple[set[str], set[str]]:
        """Return ``(capabilities, requires_approval)`` for a principal.

        Children are intersected with the parent's effective set; if the
        parent is unknown or the chain cycles, the child falls back to the
        conservative ``{fs.read, memory}`` floor (fail closed).
        """
        principal = self._coerce_principal(principal)
        return self._effective(principal, set())

    def _effective(self, principal: Principal, seen: set[str]) -> tuple[set[str], set[str]]:
        if principal.id in seen:
            return set(), set()
        seen = seen | {principal.id}
        role_caps, role_approvals = self._role_spec(principal.role)
        if principal.role not in (self.config.get("roles") or {}):
            return set(), set()
        declared = set(principal.capabilities) if principal.capabilities is not None else set(role_caps)
        base = declared & role_caps
        protected = {str(item) for item in (self.config.get("approval", {}).get("protected_actions") or [])}
        approvals = (role_approvals | protected) & base
        if not principal.is_child:
            return base, approvals
        parent_id = principal.parent_id
        if not parent_id:
            return set(), set()
        parent = self.get_principal(parent_id)
        if parent is None:
            safe = base & {"fs.read", "memory"} - CHILD_FORBIDDEN_CAPABILITIES
            return safe, approvals & safe
        parent_caps, parent_approvals = self._effective(parent, seen)
        caps = (base & parent_caps) - CHILD_FORBIDDEN_CAPABILITIES
        merged_approvals = ((approvals | parent_approvals) & caps)
        return caps, merged_approvals

    # -- action mapping -----------------------------------------------------

    def capability_for_tool(self, tool_name: str) -> str | None:
        name = str(tool_name or "").strip()
        if not name:
            return None
        extra = (self.config.get("tools") or {}).get("map") or {}
        if name in extra:
            return str(extra[name])
        return TOOL_CAPABILITIES.get(name)

    def resolve_action(self, action: str) -> tuple[str, str]:
        """Return ``(capability, tool_name)``; capability ``""`` if unknown."""
        text = str(action or "").strip()
        if not text:
            return "", ""
        if text in CAPABILITIES:
            return text, ""
        if text.startswith("tool:"):
            tool = text[5:]
            return self.capability_for_tool(tool) or "", tool
        cap = self.capability_for_tool(text)
        if cap:
            return cap, text
        return "", text

    @staticmethod
    def _first_path_argument(arguments: Mapping[str, Any]) -> str:
        for key in ("path", "file_path", "file", "filename", "target", "destination",
                    "dst", "source", "src", "cwd", "dir", "directory"):
            value = arguments.get(key)
            if isinstance(value, str) and value.strip():
                return value
        for value in arguments.values():
            if isinstance(value, Mapping):
                nested = PolicyEngine._first_path_argument(value)
                if nested:
                    return nested
        return ""

    @staticmethod
    def _all_path_arguments(arguments: Mapping[str, Any]) -> list[tuple[str, str]]:
        keys = {"path", "file_path", "file", "filename", "target", "destination",
                "dst", "source", "src"}
        out: list[tuple[str, str]] = []

        def walk(node: Any, depth: int) -> None:
            if depth > 6 or not isinstance(node, Mapping):
                return
            for key, value in node.items():
                if isinstance(value, str) and str(key).lower() in keys and value.strip():
                    out.append((str(key), value))
                elif isinstance(value, Mapping):
                    walk(value, depth + 1)

        walk(arguments, 0)
        return out

    def build_context(self, tool_name: str, arguments: Mapping[str, Any] | None = None,
                      **extra: Any) -> dict[str, Any]:
        """Extract policy-relevant fields from a tool call's arguments."""
        args = dict(arguments or {})
        band = {key: value for key, value in args.items()
                if key in ("approval_mode", "app", "action", "params", "extra_apps",
                           "session_id", "timeout_seconds", "redact_regions")}
        context: dict[str, Any] = {
            "tool": tool_name,
            "arguments": args,
            "approval_mode": str(band.get("approval_mode") or "manual"),
            "app": str(band.get("app") or ""),
            "cua_action": str(band.get("action") or ""),
            "params": band.get("params") if isinstance(band.get("params"), dict) else {},
            "extra_apps": list(band.get("extra_apps") or []),
        }
        if "command" in args:
            context["command"] = str(args.get("command") or "")
        if "cwd" in args:
            context["cwd"] = args.get("cwd")
        if "url" in args:
            context["url"] = str(args.get("url") or "")
        if "resolved_ips" in args and isinstance(args.get("resolved_ips"), (list, tuple)):
            context["resolved_ips"] = [str(item) for item in args.get("resolved_ips") or []]
        context["paths"] = [value for _key, value in self._all_path_arguments(args)]
        context.update(extra)
        return context

    # -- public decide / explain -------------------------------------------

    def decide(
        self,
        principal: Principal | Mapping[str, Any] | str,
        action: str,
        resource: Any = None,
        context: Mapping[str, Any] | None = None,
    ) -> Decision:
        principal_obj = self._coerce_principal(principal)
        decision = self._evaluate(principal_obj, str(action or ""), resource, dict(context or {}))
        try:
            self._audit_decision(decision, context or {})
        except Exception as exc:  # noqa: BLE001 - audit failure is a fail-closed condition
            return Decision(
                "deny", decision.action, capability=decision.capability,
                resource=decision.resource,
                reason=f"safety audit unavailable ({type(exc).__name__}); action denied",
                rule="audit_unavailable", principal_id=principal_obj.id,
                role=principal_obj.role, tool=decision.tool,
            )
        return decision

    def explain(
        self,
        principal: Principal | Mapping[str, Any] | str,
        action: str,
        resource: Any = None,
        context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        principal_obj = self._coerce_principal(principal)
        decision = self._evaluate(principal_obj, str(action or ""), resource, dict(context or {}))
        caps, approvals = self.effective(principal_obj)
        cap, tool = self.resolve_action(str(action or ""))
        return {
            "decision": decision.to_dict(),
            "principal": principal_obj.to_dict(),
            "effective_capabilities": sorted(caps),
            "effective_requires_approval": sorted(approvals),
            "resolved_capability": cap,
            "resolved_tool": tool,
            "config_hash": self.config_hash,
            "config_error": self.config_error,
            "fail_closed": self.fail_closed,
            "roles": sorted((self.config.get("roles") or {}).keys()),
        }

    def _audit_decision(self, decision: Decision, context: Mapping[str, Any]) -> None:
        if self.audit is None:
            return
        audit_cfg = self.config.get("audit") or {}
        if not audit_cfg.get("enabled", True):
            return
        if decision.effect == "allow" and not audit_cfg.get("record_allows", True):
            return
        payload = {
            "action": decision.action,
            "capability": decision.capability,
            "resource": decision.resource,
            "effect": decision.effect,
            "rule": decision.rule,
            "reason": decision.reason,
            "tool": decision.tool,
            "role": decision.role,
            "parent_id": context.get("parent_id", ""),
            "depth": context.get("depth", 0),
            "job_id": context.get("job_id", ""),
            "tree_id": context.get("tree_id", ""),
            "approval_mode": context.get("approval_mode", ""),
            "metadata": dict(decision.metadata),
        }
        try:
            self.audit.append(
                "safety.decision",
                actor=decision.principal_id or "unknown",
                principal=decision.principal_id,
                subject_id=str(context.get("job_id") or context.get("tree_id") or ""),
                payload=payload,
            )
        except Exception:  # noqa: BLE001 - audit failure must not silently open policy
            raise

    # -- evaluation ---------------------------------------------------------

    def _evaluate(self, principal: Principal, action: str, resource: Any,
                  context: dict[str, Any]) -> Decision:
        def deny(rule: str, reason: str, **meta: Any) -> Decision:
            return Decision("deny", action, capability=cap, resource=res_repr,
                            reason=reason, rule=rule, principal_id=principal.id,
                            role=principal.role, tool=tool, metadata=meta)

        def allow(rule: str, reason: str = "", **meta: Any) -> Decision:
            return Decision("allow", action, capability=cap, resource=res_repr,
                            reason=reason, rule=rule, principal_id=principal.id,
                            role=principal.role, tool=tool, metadata=meta)

        def ask(rule: str, reason: str, **meta: Any) -> Decision:
            return Decision("ask", action, capability=cap, resource=res_repr,
                            reason=reason, rule=rule, principal_id=principal.id,
                            role=principal.role, tool=tool, requires_approval=True,
                            metadata=meta)

        cap, tool = self.resolve_action(action)
        raw_resource = resource
        res_repr = _secrets.redact_text(
            raw_resource if isinstance(raw_resource, str) else ("" if raw_resource is None else repr(raw_resource)),
            workspace=self.workspace, max_chars=240,
        )
        if not cap:
            action_text = str(action or "").strip()
            known_tool = (action_text.startswith("tool:")
                          or action_text in TOOL_CAPABILITIES
                          or action_text in ((self.config.get("tools") or {}).get("map") or {}))
            if known_tool:
                return deny("unknown_tool", f"tool is not mapped to any capability: {tool!r}")
            return deny("unknown_capability", f"unknown capability/action: {action!r}")

        roles = self.config.get("roles") or {}
        if principal.role not in roles:
            return deny("unknown_role", f"principal role is not configured: {principal.role!r}")
        caps, approvals = self.effective(principal)
        requested = cap

        # Subagent spawning has tree/depth/width rules independent of role caps.
        if cap == "subagent":
            budget = self.config.get("budget") or {}
            max_depth = int(budget.get("max_depth", 2))
            depth = int(context.get("depth", principal.depth + 1) or (principal.depth + 1))
            if cap not in caps:
                return deny("capability_denied",
                            f"role {principal.role!r} lacks capability {cap!r}")
            if depth > max_depth:
                return deny("subagent_depth_exceeded",
                            f"spawn depth {depth} exceeds max_depth {max_depth}", depth=depth)
            max_children = int(budget.get("max_children_per_agent", 4))
            child_count = context.get("child_count")
            if child_count is None:
                with self._lock:
                    child_count = sum(1 for item in self._principals.values()
                                      if item.parent_id == principal.id)
            if int(child_count) >= max_children:
                return deny("subagent_width_exceeded",
                            f"parent already has {child_count} children (max {max_children})",
                            child_count=int(child_count))
            if cap in approvals:
                return ask("approval_required",
                           f"spawning a subagent requires approval (capability {cap})")
            return allow("subagent_allowed")

        if cap not in caps:
            if principal.is_child and cap in CHILD_FORBIDDEN_CAPABILITIES:
                return deny("child_forbidden_capability",
                            f"subagent may not use capability {cap!r}", capability=cap)
            return deny("capability_denied",
                        f"role {principal.role!r} lacks capability {cap!r}", capability=cap)

        if cap == "fs.read" or cap == "fs.write":
            mode = "read" if cap == "fs.read" else "write"
            paths: list[str] = []
            if isinstance(context.get("paths"), (list, tuple)) and context["paths"]:
                paths = [str(item) for item in context["paths"] if str(item).strip()]
            elif isinstance(raw_resource, str) and raw_resource.strip():
                paths = [raw_resource]
            if not paths:
                return deny("path_missing", f"{mode} action has no path resource")
            path_cfg = self.config.get("paths") or {}
            deny_patterns = list(path_cfg.get("deny_read" if mode == "read" else "deny_write") or [])
            extra_roots = [] if principal.is_child else list(path_cfg.get(f"extra_{mode}_roots") or [])
            for raw_path in paths:
                result = _sandbox.validate_path(
                    self.workspace, raw_path, mode=mode, deny=deny_patterns,
                    extra_roots=extra_roots,
                )
                if not result.ok:
                    return deny(result.rule or "path_denied", result.reason,
                                path=result.details.get("relative", ""))
                rel = str(result.details.get("relative") or "")
                if principal.is_child and mode == "write" and (
                    rel == "config" or rel.startswith("config/")
                    or rel == "share/mind" or rel.startswith("share/mind/")
                    or rel.startswith("state/safety/")
                ):
                    return deny("child_protected_path",
                                f"subagent may not write protected path: {rel}",
                                path=rel)
                if mode == "write" and rel in {"config/safety.json", "config/cua.json"}:
                    # Root may change policy only with the config capability.
                    if "config" not in caps:
                        return deny("protected_path_denied",
                                    f"writing {rel} requires the config capability", path=rel)
            if cap in approvals:
                return ask("approval_required",
                           f"{cap} requires approval for role {principal.role!r}")
            return allow("allowed")
        if cap == "shell":
            command = context.get("command") if context.get("command") is not None else raw_resource
            if command is None or not str(command).strip():
                return deny("command_missing", "shell action has no command")
            cmd_check = _sandbox.validate_command(command, config=self.config.get("commands") or {},
                                                  workspace=self.workspace)
            if not cmd_check.ok:
                return deny(cmd_check.rule or "command_denied", cmd_check.reason,
                            command=str(command)[:160])
            if context.get("cwd") is not None:
                cwd_check = _sandbox.validate_path(
                    self.workspace, context.get("cwd"), mode="write",
                    deny=[],
                    extra_roots=[] if principal.is_child else list(
                        (self.config.get("paths") or {}).get("extra_write_roots") or []),
                )
                if not cwd_check.ok:
                    return deny(cwd_check.rule or "cwd_outside_workspace",
                                f"cwd rejected: {cwd_check.reason}")
            if cap in approvals:
                return ask("approval_required",
                           f"shell command requires approval for role {principal.role!r}")
            return allow("allowed")
        if cap == "network":
            url = context.get("url") if context.get("url") is not None else raw_resource
            if url is None or not str(url).strip():
                return deny("network_url_missing", "network action has no URL to validate")
            url_check = _sandbox.validate_url(
                url, config=self.config.get("network") or {},
                resolved_ips=context.get("resolved_ips") or [],
                workspace=self.workspace,
            )
            if not url_check.ok:
                return deny(url_check.rule or "network_denied", url_check.reason,
                            host=url_check.details.get("host", ""))
            if cap in approvals:
                return ask("approval_required",
                           f"network access requires approval for role {principal.role!r}",
                           host=url_check.details.get("host", ""))
            return allow("allowed", host=url_check.details.get("host", ""))
        if cap == "cua":
            return self._evaluate_cua(principal, raw_resource, context, caps, approvals,
                                      deny=deny, allow=allow, ask=ask, action=action, tool=tool)
        # memory / judge / ledger / config
        if cap in ("judge", "ledger", "config") and principal.is_child:
            return deny("child_forbidden_capability",
                        f"subagent may not use capability {cap!r}")
        if cap in approvals:
            return ask("approval_required",
                       f"{cap} requires approval for role {principal.role!r}")
        return allow("allowed")

    # -- CUA alignment ------------------------------------------------------

    def _cua_config(self) -> dict[str, Any]:
        try:
            from partner.cua.config import load_config as load_cua_config
            value = load_cua_config(self.workspace)
            return value if isinstance(value, dict) else {}
        except Exception:  # noqa: BLE001 - CUA config must fail closed
            return {}

    def _evaluate_cua(self, principal: Principal, raw_resource: Any, context: dict[str, Any],
                      caps: set[str], approvals: set[str], *, deny: Any, allow: Any, ask: Any,
                      action: str, tool: str) -> Decision:
        cua_policy = self.config.get("cua") or {}
        if cua_policy.get("enabled") is False:
            return deny("cua_policy_disabled", "CUA is disabled by safety policy")
        cua_cfg = self._cua_config()
        if not cua_cfg.get("enabled") or not cua_cfg.get("allowed_apps"):
            return deny("cua_disabled",
                        "computer use is disabled or has no allowed apps in config/cua.json")
        app = str(context.get("app") or (raw_resource if isinstance(raw_resource, str) else "") or "").strip()
        cua_action = str(context.get("cua_action") or context.get("action") or "").strip()
        if not app:
            return deny("cua_app_missing", "CUA action has no app")
        if not cua_action:
            return deny("cua_action_missing", "CUA action has no action name")
        static_apps = {str(item) for item in (cua_cfg.get("allowed_apps") or [])}
        extra_apps = {str(item).strip() for item in (context.get("extra_apps") or []) if str(item).strip()}
        allowed_apps = static_apps | extra_apps
        if app not in allowed_apps:
            return deny("cua_app_not_allowed", f"CUA app is not in the allowlist: {app!r}")
        policy_apps = {str(item) for item in (cua_policy.get("allowed_apps") or [])}
        if policy_apps and app not in policy_apps:
            return deny("cua_app_not_allowed",
                        f"CUA app is not in the safety policy allowlist: {app!r}")
        static_actions = {str(item) for item in (cua_cfg.get("allowed_actions") or [])}
        if cua_action not in static_actions:
            return deny("cua_action_not_allowed",
                        f"CUA action is not in the allowlist: {cua_action!r}")
        policy_actions = {str(item) for item in (cua_policy.get("allowed_actions") or [])}
        if policy_actions and cua_action not in policy_actions:
            return deny("cua_action_not_allowed",
                        f"CUA action is not in the safety policy allowlist: {cua_action!r}")
        params = context.get("params")
        if params is not None and not isinstance(params, Mapping):
            return deny("cua_invalid_params", "CUA params must be an object")
        if cua_action == "open" and isinstance(params, Mapping):
            path = params.get("path")
            if path is not None and not isinstance(path, str):
                return deny("cua_invalid_params", "CUA open params.path must be a string")
        mode = str(context.get("approval_mode") or "manual").strip().lower()
        manual_required = {str(item) for item in (cua_policy.get("manual_required_actions") or [])}
        auto_ok = {str(item) for item in (cua_policy.get("auto_approve_actions") or [])}
        if mode == "auto":
            if not bool(cua_policy.get("allow_auto_mode", True)):
                return deny("cua_auto_mode_disabled",
                            "safety policy disables auto approval for CUA")
            if cua_action in auto_ok and cua_action not in manual_required:
                return allow("cua_auto_allowed",
                             f"read-only CUA action {cua_action!r} may be auto-approved",
                             app=app, cua_action=cua_action)
            if bool(cua_policy.get("auto_approve_config_actions", False)):
                # Explicit user-selected auto mode + action already in CUA/safety
                # allowlists (checked above): allow auto approval, audited.
                return allow("cua_auto_config_allowed",
                             f"auto mode allows configured CUA action {cua_action!r} (CUA allowlist)",
                             app=app, cua_action=cua_action)
            return deny("cua_auto_approval_denied",
                        f"auto approval is not allowed for CUA action {cua_action!r}; "
                        "manual approval is required",
                        app=app, cua_action=cua_action)
        # manual (default) and any unknown mode: web approval is always required.
        return ask("cua_manual_approval",
                   f"CUA action {app}/{cua_action} requires manual approval",
                   app=app, cua_action=cua_action)


__all__ = [
    "CAPABILITIES",
    "CHILD_FORBIDDEN_CAPABILITIES",
    "CORE_CAPABILITIES",
    "DEFAULT_CONFIG",
    "DEFAULT_DENY_READ",
    "DEFAULT_DENY_WRITE",
    "DEFAULT_ROLES",
    "HIGH_RISK_CAPABILITIES",
    "PolicyEngine",
    "PolicyError",
    "Principal",
    "Decision",
    "TOOL_CAPABILITIES",
    "config_hash",
    "config_path",
    "load_config",
    "normalize_config",
]
