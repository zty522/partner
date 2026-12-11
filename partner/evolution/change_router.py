"""Change router: map a user signal to the smallest correct artifact layer.

The router is deliberately conservative: it chooses an artifact type and risk
level, then the downstream candidate machinery validates/applies it.  A model may
refine the choice, but the output is schema-checked and risk-tiered; docs/public
feature levels require approval.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from partner.evolution.user_signals import list_signals

PROPOSAL_REL = Path("state") / "evolution" / "change_proposals.jsonl"
ARTIFACTS = ("knowledge", "docs", "skill", "prompt", "flow", "code_patch",
             "feature", "config", "ui")
LAYERS = {
    "knowledge": "capability",
    "docs": "docs",
    "skill": "product",
    "prompt": "product",
    "flow": "flows",
    "code_patch": "capability",
    "feature": "product",
    "config": "kernel",
    "ui": "web",
}
RISK = {
    "knowledge": "low", "docs": "medium", "skill": "low", "prompt": "low",
    "flow": "medium", "code_patch": "medium", "feature": "high",
    "config": "medium", "ui": "high",
}
APPROVAL_REQUIRED = {"docs", "feature", "ui", "flow"}
_MAX_SIGNALS = 20

_PROMPT = """你是 Partner 的变更路由器。只输出 JSON，不要解释。

用户信号（受治理、可能已脱敏）：
__SIGNAL__

允许的 artifact_type：knowledge, docs, skill, prompt, flow, code_patch, feature, config, ui
原则：选择能解决问题的最小正确工件；能用知识/文档/提示解决，不要升级为代码/功能。
- knowledge：事实、经验、方法
- docs：接口/使用说明/文档更新
- skill：可复用步骤/技能文本
- prompt：回复风格/默认措辞
- flow：执行顺序/节点编排
- code_patch：现有行为错误/缺陷修复
- feature：新能力/集成/入口/UI 等需要多工件的功能
- config：阈值/开关/默认设置
- ui：界面/交互变化

输出：
{"artifact_type":"...","layer":"...","scope":"user|workspace|global",
 "rationale":"...","quality_criteria":["..."],"risk_notes":"...",
 "requires_approval":true|false}
"""


def _hash(payload: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _last_hash(path: Path) -> str:
    if not path.is_file():
        return ""
    for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        try:
            return str(json.loads(line).get("hash") or "")
        except ValueError:
            continue
    return ""


def _text(signal: Dict[str, Any]) -> str:
    return str(signal.get("summary") or "").lower()


def heuristic_artifact(signal: Dict[str, Any]) -> str:
    kind = str(signal.get("kind") or "")
    text = _text(signal)
    if any(word in text for word in ("文档", "说明", "readme", "接口文档", "documentation")):
        return "docs"
    if any(word in text for word in ("风格", "语气", "格式", "措辞", "回复方式", "语言")):
        return "prompt"
    if any(word in text for word in ("界面", "页面", "按钮", "ui", "交互")):
        return "ui"
    if any(word in text for word in ("阈值", "开关", "默认", "配置", "设置")):
        return "config"
    if any(word in text for word in ("经验", "知识", "记住", "教训", "方法论")):
        return "knowledge"
    if kind == "outcome_feedback" and any(word in text for word in ("错误", "失败", "bug", "崩溃", "不能", "异常")):
        return "code_patch"
    if kind == "outcome_feedback" and any(word in text for word in ("慢", "超时", "延迟")):
        return "flow"
    if any(word in text for word in ("自动化", "流程", "步骤", "编排", "每次都要")):
        return "flow"
    if kind == "capability_gap" or any(word in text for word in ("支持", "新增", "集成", "功能", "入口")):
        return "feature"
    if kind == "preference":
        return "prompt"
    return "feature" if kind in {"need", "capability_gap"} else "knowledge"


def build_router_prompt(signal: Dict[str, Any]) -> str:
    payload = {key: signal.get(key) for key in (
        "kind", "summary", "user_scope", "privacy", "source", "evidence_refs",
        "metadata")}
    return _PROMPT.replace("__SIGNAL__", json.dumps(payload, ensure_ascii=False)[:4000])


def parse_route(raw: str) -> Dict[str, Any]:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(text[start:end + 1])
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _default_model(workspace: str | Path, prompt: str) -> str:
    from partner.kernel.ports import direct_api

    return str(direct_api().chat(prompt, max_tokens=900, temperature=0.0,
                                 purpose="change_router", workspace=str(workspace)) or "")


def record_proposal(workspace: str | Path, proposal: Dict[str, Any]) -> Dict[str, Any]:
    path = Path(workspace).expanduser() / PROPOSAL_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    record = dict(proposal)
    record["prev_hash"] = _last_hash(path)
    record["hash"] = _hash({key: value for key, value in record.items() if key != "hash"})
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def route_signal(workspace: str | Path, signal: Dict[str, Any], *,
                 model_call: Optional[Callable[[str | Path, str], str]] = None,
                 model_assist: bool = True) -> Dict[str, Any]:
    """Choose artifact/layer/risk for one signal and persist a proposal."""

    if not isinstance(signal, dict) or not signal.get("id"):
        return {"ok": False, "reason": "signal record is required"}
    if not signal.get("consent_improve"):
        return {"ok": False, "reason": "signal has no improvement consent"}
    artifact = ""
    source = "heuristic"
    rationale = ""
    quality: List[str] = []
    risk_notes = ""
    model_choice: Dict[str, Any] = {}
    if model_assist and model_call is not None:
        try:
            raw = model_call(workspace, build_router_prompt(signal))
            model_choice = parse_route(raw)
        except Exception as exc:  # noqa: BLE001 - model failure falls back
            risk_notes = f"model router failed: {type(exc).__name__}"
    if model_choice.get("artifact_type") in ARTIFACTS:
        artifact = str(model_choice["artifact_type"])
        source = "model"
        rationale = str(model_choice.get("rationale") or "")
        quality = [str(value) for value in model_choice.get("quality_criteria") or []][:8]
        risk_notes = str(model_choice.get("risk_notes") or risk_notes)
    if not artifact:
        artifact = heuristic_artifact(signal)
        rationale = rationale or f"heuristic route for {signal.get('kind')}"
    risk_level = RISK[artifact]
    scope = str(model_choice.get("scope") or "global")
    if scope not in {"user", "workspace", "global"}:
        scope = "global"
    if signal.get("kind") == "preference":
        scope = "user"
    proposal = {
        "proposal_id": f"chg_{uuid.uuid4().hex[:12]}",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "signal_id": signal.get("id"),
        "signal_kind": signal.get("kind"),
        "artifact_type": artifact,
        "layer": LAYERS[artifact],
        "scope": scope,
        "risk_level": risk_level,
        "requires_approval": artifact in APPROVAL_REQUIRED or risk_level == "high"
                             or bool(model_choice.get("requires_approval")),
        "rationale": rationale[:1000],
        "quality_criteria": quality or ["quality checks for artifact type"],
        "risk_notes": risk_notes[:500],
        "evidence_refs": list(signal.get("evidence_refs") or [])[:10],
        "rollback": "revert the applied artifact commit/candidate; keep prior version",
        "source": source,
        "status": "proposed",
    }
    stored = record_proposal(workspace, proposal)
    return {"ok": True, "proposal": stored}


def route_pending(workspace: str | Path, *, min_count: int = 2, limit: int = 5,
                  model_call: Optional[Callable[[str | Path, str], str]] = None,
                  model_assist: bool = True) -> Dict[str, Any]:
    """Route the most recent consented signals (aggregated needs first)."""

    from partner.evolution.user_signals import aggregate_needs

    proposals: List[Dict[str, Any]] = []
    for group in aggregate_needs(workspace, min_count=min_count)[:limit]:
        synthetic = {
            "id": "agg_" + str(group["need_key"])[:40],
            "kind": "capability_gap",
            "summary": "；".join(str(value) for value in group.get("examples") or []),
            "user_scope": "workspace",
            "consent_improve": True,
            "evidence_refs": group.get("evidence_refs") or [],
            "metadata": {"need_key": group.get("need_key"), "count": group.get("count")},
        }
        result = route_signal(workspace, synthetic, model_call=model_call,
                              model_assist=model_assist)
        if result.get("ok"):
            proposals.append(result["proposal"])
    if not proposals:
        for signal in list_signals(workspace, limit=_MAX_SIGNALS):
            if not signal.get("consent_improve"):
                continue
            result = route_signal(workspace, signal, model_call=model_call,
                                  model_assist=model_assist)
            if result.get("ok"):
                proposals.append(result["proposal"])
            if len(proposals) >= limit:
                break
    return {"ok": bool(proposals), "proposals": proposals}


__all__ = ["APPROVAL_REQUIRED", "ARTIFACTS", "LAYERS", "PROPOSAL_REL", "RISK",
           "build_router_prompt", "heuristic_artifact", "parse_route",
           "record_proposal", "route_pending", "route_signal"]
