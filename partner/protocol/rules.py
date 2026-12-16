"""Load user-owned protocol rules and inject them into prompts.

Rules are Markdown files with YAML front matter under ``rules/``.  Only
``status: approved`` rules listed in ``rules/protocol.json`` are injected; an
agent can never self-approve a rule (approval writes the ledger and bumps the
protocol version through the user-facing review path).
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


@dataclass(frozen=True)
class ProtocolRule:
    id: str
    title: str
    version: int
    status: str
    body: str
    path: str
    sha256: str
    approved_by: str = ""
    approved_at: str = ""
    scope: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "title": self.title, "version": self.version,
            "status": self.status, "approved_by": self.approved_by,
            "approved_at": self.approved_at, "scope": list(self.scope),
            "path": self.path, "sha256": self.sha256,
        }


def rules_dir(workspace: str | Path | None = None) -> Path:
    override = os.environ.get("PARTNER_RULES_DIR")
    if override:
        return Path(override).expanduser()
    if workspace is not None:
        ws = Path(workspace).expanduser()
        candidate = ws / "rules"
        if candidate.is_dir():
            return candidate
        # Only the real Partner workspace (or an explicit identity marker) may
        # use the repository rules; temp/test workspaces must be isolated so
        # they can never read/write production protocol state.
        if ws.name == "partner_workspace" or (ws / ".partner_workspace_identity").exists():
            repo_rules = Path(__file__).resolve().parents[2] / "rules"
            # Seed the workspace's own rules directory from the repository on
            # first use.  User approvals (checks/rubric/protocol) then write to
            # <workspace>/rules and never dirty the git checkout; the repository
            # rules remain the distribution baseline / fallback.  (2026-12-16)
            try:
                if repo_rules.is_dir() and not candidate.exists():
                    import shutil

                    candidate.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(repo_rules, candidate)
                if candidate.is_dir():
                    return candidate
            except OSError:
                pass
            return repo_rules
        return candidate
    return Path(__file__).resolve().parents[2] / "rules"


def _front_matter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        return {}, text
    meta: dict[str, Any] = {}
    for line in lines[1:end]:
        if ":" not in line:
            continue
        key, _, raw = line.partition(":")
        value = raw.strip()
        if value.startswith("[") and value.endswith("]"):
            inner = value[1:-1].strip()
            meta[key.strip()] = [part.strip().strip("'\"") for part in inner.split(",") if part.strip()] if inner else []
        elif value.startswith(("'", '"')) and value.endswith(("'", '"')) and len(value) >= 2:
            meta[key.strip()] = value[1:-1]
        elif value.lower() in {"null", "~", ""}:
            meta[key.strip()] = None
        elif value.isdigit():
            meta[key.strip()] = int(value)
        else:
            meta[key.strip()] = value
    return meta, "\n".join(lines[end + 1:]).strip()


def rule_hash(body: str) -> str:
    return hashlib.sha256(str(body or "").encode("utf-8")).hexdigest()


def load_rules(directory: str | Path | None = None) -> list[ProtocolRule]:
    root = Path(directory) if directory else rules_dir()
    out: list[ProtocolRule] = []
    if not root.is_dir():
        return out
    for path in sorted(root.glob("*.md")):
        if path.name.lower() == "readme.md":
            continue
        text = path.read_text(encoding="utf-8")
        meta, body = _front_matter(text)
        rule_id = str(meta.get("id") or path.stem).strip()
        if not rule_id:
            continue
        try:
            version = int(meta.get("version") or 1)
        except (TypeError, ValueError):
            version = 1
        scope = meta.get("scope") or []
        if isinstance(scope, str):
            scope = [scope]
        out.append(ProtocolRule(
            id=rule_id,
            title=str(meta.get("title") or rule_id),
            version=version,
            status=str(meta.get("status") or "proposed"),
            body=body,
            path=str(path),
            sha256=rule_hash(body),
            approved_by=str(meta.get("approved_by") or ""),
            approved_at=str(meta.get("approved_at") or ""),
            scope=tuple(str(item) for item in scope),
        ))
    return out


def protocol_state(directory: str | Path | None = None) -> dict[str, Any]:
    root = Path(directory) if directory else rules_dir()
    path = root / "protocol.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    version = data.get("protocol_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        version = 0
    approved = data.get("approved_rules")
    if not isinstance(approved, list):
        approved = []
    return {"protocol_version": version, "approved_rules": list(approved),
            "path": str(path), "raw": data}


def protocol_version(directory: str | Path | None = None) -> int:
    return int(protocol_state(directory)["protocol_version"])


def active_rules(directory: str | Path | None = None) -> list[ProtocolRule]:
    """Approved rules only (status approved AND listed in protocol.json)."""

    state = protocol_state(directory)
    approved_ids = set(state["approved_rules"])
    if not approved_ids:
        return []
    return [rule for rule in load_rules(directory)
            if rule.id in approved_ids and rule.status == "approved"]


def render_rules_block(rules: Iterable[ProtocolRule] | None = None, *,
                       directory: str | Path | None = None) -> str:
    selected = list(rules) if rules is not None else active_rules(directory)
    if not selected:
        return ""
    lines = [f"【用户已批准交互协议 v{protocol_version(directory)}（必须遵守；优先级高于默认风格）】"]
    for rule in selected:
        lines.append(f"\n## {rule.title}（{rule.id} v{rule.version}）\n{rule.body}")
    return "\n".join(lines)


__all__ = ["ProtocolRule", "active_rules", "load_rules", "protocol_state",
           "protocol_version", "render_rules_block", "rule_hash", "rules_dir"]
