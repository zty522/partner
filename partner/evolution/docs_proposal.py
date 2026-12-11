"""Generate a docs patch from a user signal / change proposal.

The model writes a short section, never a raw diff: the module appends it to an
allowed docs file, constructs a unified diff with difflib, validates it through
`docs_candidate.validate_docs_patch` (isolated build/link/privacy), and only then
may apply it.  Public docs require explicit approval; local docs may auto-apply.
"""
from __future__ import annotations

import difflib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from partner.evolution.docs_candidate import (LOCAL_PREFIX, PUBLIC_PREFIX,
                                              validate_docs_patch)

DOCS_STATE_REL = Path("state") / "evolution" / "docs_proposals"
MAX_BODY_CHARS = 4000


def _default_model(workspace: str | Path, prompt: str) -> str:
    from partner.kernel.ports import direct_api

    return str(direct_api().chat(prompt, max_tokens=3000, temperature=0.0,
                                 purpose="docs_proposal", workspace=str(workspace)) or "")


def build_prompt(signal: Dict[str, Any], proposal: Dict[str, Any], target: str,
                 existing_excerpt: str) -> str:
    return f"""你是 Partner 的文档编辑。根据用户需求写一小段文档更新，只输出 JSON。

用户信号：{json.dumps({k: signal.get(k) for k in ('kind','summary','user_scope','metadata')}, ensure_ascii=False)}
变更提案理由：{proposal.get('rationale')}
目标文档：{target}
现有内容节选：
{existing_excerpt[:2500]}

要求：
- 只写公共安全内容：不写用户隐私、绝对路径、令牌、内部主机名；
- 内容必须准确对应现有能力，不要承诺尚未实现的功能；
- 简短（<= {MAX_BODY_CHARS} 字），可作为新的一节追加；
- 输出 JSON：{{"title":"节标题","body":"markdown 正文"}}
只输出 JSON。"""


def parse_body(raw: str) -> Dict[str, str]:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    data: Dict[str, Any] = {}
    if start >= 0 and end > start:
        try:
            loaded = json.loads(text[start:end + 1])
            data = loaded if isinstance(loaded, dict) else {}
        except (TypeError, ValueError):
            data = {}
    title = str(data.get("title") or "补充说明").strip()[:120]
    body = str(data.get("body") or "").strip()[:MAX_BODY_CHARS]
    body = re.sub(r"^#{1,6}\s+[^\n]*\n+", "", body, count=1).strip()
    return {"title": title, "body": body}


def build_unified_diff(path: str, old: str, new: str) -> str:
    diff = difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                fromfile=f"a/{path}", tofile=f"b/{path}", n=3)
    return "".join(diff)


def propose_docs_patch(workspace: str | Path, repo_root: str | Path, *,
                       signal: Dict[str, Any], proposal: Dict[str, Any],
                       target: str = "", model_call: Optional[Callable[[str | Path, str], str]] = None,
                       validate: bool = True) -> Dict[str, Any]:
    root = Path(repo_root).expanduser().resolve()
    target = str(target or "").strip()
    if not target:
        target = "docs/rsi/evolution/flow-canary.md"
    if not (target.startswith(PUBLIC_PREFIX) or target.startswith(LOCAL_PREFIX)):
        return {"ok": False, "reason": f"docs target must be public/local docs: {target}"}
    path = root / target
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    if path.is_file():
        existing = old[-2500:]
    else:
        existing = "（新文档）"
    caller = model_call or _default_model
    raw = ""
    try:
        raw = caller(workspace, build_prompt(signal, proposal, target, existing))
    except Exception:  # noqa: BLE001 - retried below; no template fallback
        raw = ""
    section = parse_body(raw)
    if not section.get("body"):
        # One strict retry; a docs candidate with no usable body must never be
        # applied just because the model emitted an empty/JSON-less answer.
        strict = build_prompt(signal, proposal, target, existing) + \
            "\n\n注意：上一次没有可用正文。只输出 JSON，body 必须是具体、可发布的 markdown 内容。"
        try:
            raw = caller(workspace, strict)
        except Exception:  # noqa: BLE001
            raw = ""
        section = parse_body(raw)
    if not section.get("body"):
        receipt = {"docs_id": f"docs_{uuid.uuid4().hex[:12]}",
                   "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "signal_id": signal.get("id"), "proposal_id": proposal.get("proposal_id"),
                   "target": target, "ok": False,
                   "reason": "model produced no usable docs body",
                   "raw_preview": str(raw)[:1200], "source": "model", "applied": False}
        out = Path(workspace).expanduser() / DOCS_STATE_REL
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{receipt['docs_id']}.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return receipt
    section_markdown = f"## {section['title']}\n\n{section['body'].strip()}"
    new = old.rstrip() + "\n\n" + section_markdown + "\n"
    unified = build_unified_diff(target, old, new)
    validation = validate_docs_patch(root, unified, target_files=[target],
                                     run_checks=validate)
    receipt = {
        "docs_id": f"docs_{uuid.uuid4().hex[:12]}",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "signal_id": signal.get("id"),
        "proposal_id": proposal.get("proposal_id"),
        "target": target,
        "title": section["title"],
        "body": section["body"],
        "section_markdown": section_markdown,
        "unified_diff": unified,
        "validation": validation,
        "ok": bool(validation.get("ok")),
        "source": "model" if raw else "fallback",
        "applied": False,
    }
    out = Path(workspace).expanduser() / DOCS_STATE_REL
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{receipt['docs_id']}.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return receipt


def apply_docs_patch(workspace: str | Path, repo_root: str | Path,
                     receipt: Dict[str, Any], *, approved: bool = False,
                     commit: bool = False) -> Dict[str, Any]:
    """Apply a validated receipt; public docs need explicit approval."""

    root = Path(repo_root).expanduser().resolve()
    target = str(receipt.get("target") or "")
    if not receipt.get("ok"):
        return {"ok": False, "applied": False, "reason": "docs candidate not validated"}
    from partner.evolution.docs_candidate import apply_policy

    policy = apply_policy(target)
    public = policy == "approval"
    if policy == "reject":
        return {"ok": False, "applied": False, "reason": "unsupported docs target"}
    if public and not approved:
        return {"ok": True, "applied": False, "pending_approval": True,
                "reason": "public docs require explicit approval"}
    path = root / target
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    section_markdown = str(receipt.get("section_markdown") or (
        "## " + str(receipt.get("title")) + "\n\n" + str(receipt.get("body")).strip()))
    new = old.rstrip() + "\n\n" + section_markdown + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new, encoding="utf-8")
    result = {"ok": True, "applied": True, "public": public, "target": target,
              "pending_approval": False}
    if commit:
        import subprocess
        import sys

        subprocess.run(["git", "add", target], cwd=str(root), check=False)
        message = f"docs(user-need): {receipt.get('title')} [{receipt.get('docs_id')}]"
        done = subprocess.run(["git", "commit", "-q", "-m", message], cwd=str(root),
                               capture_output=True, text=True)
        result["commit"] = {"ok": done.returncode == 0,
                            "output": (done.stdout + done.stderr)[-500:]}
    return result


__all__ = ["DOCS_STATE_REL", "apply_docs_patch", "build_prompt", "build_unified_diff",
           "parse_body", "propose_docs_patch"]
