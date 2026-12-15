"""Single-call entry decision for one user turn.

A turn becomes a Job first (``intent_contract["entry"] == "turn"``); the executor
calls :func:`decide_turn` exactly once before the flow starts.  The decision
returns either a direct answer (the job completes with the answer in
``metadata.turn_reply``) or a bounded plan (the plan is written back into the
intent contract as ``precomputed_plan`` so the project flow's ``plan`` event does
not call the model again).

The deterministic part of the decision (mode / execution profile / whether this
is an external-research task) belongs to :mod:`partner.routing`; this module only
asks the model for the reply text (chat) or the step list (work).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Iterable

from partner.routing import (
    DEEP,
    DIRECT_ANSWER,
    PROJECT_ITERATION,
    QUICK,
    TurnDecision,
    build_plan,
    classify_request,
    local_evidence_research,
)

try:  # user-approved protocol rules (T1); loaders are stdlib-only
    from partner.protocol.rules import protocol_version as _protocol_version
    from partner.protocol.rules import render_rules_block as _render_rules_block
    from partner.protocol.rules import rules_dir as _rules_dir
except Exception:  # noqa: BLE001 - rules are optional; never break the entry decision
    _protocol_version = _render_rules_block = _rules_dir = None

logger = logging.getLogger("partner.runtime.entry_decision")

DECISION_MODES = (DIRECT_ANSWER, PROJECT_ITERATION)

DECISION_PROMPT = """你是 Partner 研究助手的对话入口。读下面的最近对话和用户最新消息，决定这一次怎么处理，只输出一个 JSON 对象。

两种处理方式：
- "direct_answer"：普通对话。问候、概念解释、问答、闲聊、澄清、给建议、追问细节等——凡是能直接说清楚的，都用这种方式，并在 reply 里给出中文回答（简洁、直接、诚实；不知道就说不知道，不要编造）。reply 是直接给用户看的话，必须像正常聊天一样直接回答；绝对不要描述你自己是"分诊器"、不要提 JSON / mode / 决策 / 流程 / 路由等内部机制，也不要把判断过程说出来。用户问"你是谁"时，直接以 Partner 研究助手身份回答（能查证工作区、跑任务、给结论的研究助手）。
- "project_iteration"：需要动手执行的任务。要查证、读写工作区文件、跑命令、检查系统状态、产出报告/文件、做实验等。给出 plan：1-8 条中文步骤，每条一句话，按执行顺序。

执行档位 profile（只在 project_iteration 时有意义）：
- "quick"：一次有界的本地操作（读文件、列目录、跑一条命令、改一个文件、看状态），1-2 步即可。
- "deep"：需要外部检索、多步实验、写报告、改代码、跨多个文件的操作。

flow 选择（每条消息都会落成一个真实 flow；按任务需要的能力/质量选择，不按速度）：
- "direct_answer"：普通对话（mode=direct_answer 时必须是这个 flow；回答复用本次 reply，不再调第二次模型）。
- "computer_use"：明确的桌面/应用操作请求（点击、输入、截图、打开应用等），或用户电脑上的本地文件读写/本机命令执行（app=local 的 local_list/local_read/local_write/local_run）；由 computer_use flow 在审批下执行。
- "quick_action"：有界本地操作，且不需要外部证据/多步实验/深度分析；必须本地就能完成。
- "research_brief"：研究工作，证据已经在工作区（如 papers/、external/、用户点名的本地文件），需要读/综合/比较并交付。
- "project_iteration"：外部检索、多步实验、写代码/改项目、需要完整验证/结算/进化链路的任务。
不确定时选 "project_iteration"；research/质量要求高的任务不得选 quick_action。

只输出 JSON，格式：
{"mode": "direct_answer" 或 "project_iteration", "profile": "quick" 或 "deep", "flow": "direct_answer 或 computer_use 或 quick_action 或 research_brief 或 project_iteration", "reply": "direct_answer 时填回答", "plan": ["步骤1", "步骤2"]}

reply 的内容契约（direct_answer 时）：
- 用户要示例、解释、模板、翻译或代码片段时，把内容直接写在 reply 里；不要声称已经运行、创建文件或生成附件；
- 代码使用带语言名的 Markdown 围栏，开头直接给答案，省略寒暄；
- 代码示例默认用一句话说明它的原理、终止条件或用法；用户明确说“只给代码/不要解释/only code”时 reply 只放代码围栏；
- 用户只是问“这段代码什么意思/解释一下/怎么理解”时属于解释，不得当成执行任务。
只有用户明确要求真实读写工作区、运行命令、检索证据或交付下载文件时，才选 project_iteration。
不要输出 JSON 以外的任何内容。"""

MAX_RECENT_MESSAGES = 12
MAX_MESSAGE_CHARS = 1200
MAX_PROMPT_CHARS = 14000
FLOW_CHOICES = ("direct_answer", "computer_use", "quick_action", "research_brief", "project_iteration")


def _workspace_overview(workspace: Any, limit: int = 30) -> str:
    try:
        from pathlib import Path as _Path

        root = _Path(str(workspace)).expanduser()
        if not root.is_dir():
            return "（不可读）"
        entries = []
        for path in sorted(root.iterdir(), key=lambda item: item.name.lower())[:limit]:
            if path.name.startswith(".") or path.name in {"state", "sessions", "conversations",
                                                          "share", "partner_data", "config"}:
                continue
            entries.append(path.name + ("/" if path.is_dir() else ""))
        return "、".join(entries) if entries else "（空）"
    except Exception:  # noqa: BLE001 - prompt enrichment must never fail the turn
        return "（不可读）"


def _recent_block(messages: Iterable[Any]) -> str:
    rows: list[str] = []
    for message in list(messages or [])[-MAX_RECENT_MESSAGES:]:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        if role not in {"user", "assistant"}:
            continue
        text = str(message.get("text") or "").strip()
        if not text:
            continue
        speaker = "用户" if role == "user" else "助手"
        rows.append(f"{speaker}：{text[:MAX_MESSAGE_CHARS]}")
    return "\n".join(rows)


def build_prompt(text: str, messages: Iterable[Any], rule: TurnDecision | None = None,
                 *, workspace: Any = None) -> str:
    history = _recent_block(messages) or "（无）"
    body = str(text or "").strip()[:4000]
    hint = ""
    if rule is not None and rule.confident:
        profile = rule.profile or QUICK
        hint = (f"\n\n【规则初判（仅作参考）】mode={rule.mode} profile={profile}"
                f" reason={rule.reason}")
    overview = f"\n\n【工作区可见条目】\n{_workspace_overview(workspace)}" if workspace else ""
    prompt = (f"{DECISION_PROMPT}\n\n【最近对话】\n{history}\n\n【用户最新消息】\n{body}"
              f"{overview}{hint}")
    prompt = prompt[:MAX_PROMPT_CHARS]
    # T1 protocol roll: append user-approved rules last so they are never cut
    # off by the history/message budget.  Empty when no rule is approved.
    if _render_rules_block is not None:
        try:
            directory = _rules_dir(workspace) if workspace else None
            block = _render_rules_block(directory=directory)
            if block:
                prompt = (prompt[:max(0, MAX_PROMPT_CHARS - len(block) - 2)]
                          + "\n\n" + block)
        except Exception:  # noqa: BLE001 - rule injection must fail open
            logger.debug("protocol rules injection skipped", exc_info=True)
    return prompt


def _strip_fence(raw: str) -> str:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    return text.strip()


def parse_decision(raw: str) -> dict:
    """Parse one model answer into ``{"mode", "profile", "reply", "plan"}``."""
    text = _strip_fence(raw)
    data: dict = {}
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            data = loaded
    except (TypeError, ValueError):
        data = {}
    mode = str(data.get("mode") or "").strip().lower()
    profile = str(data.get("profile") or "").strip().lower()
    reply = str(data.get("reply") or "").strip()
    raw_plan = data.get("plan")
    plan: list[str] = []
    if isinstance(raw_plan, (list, tuple)):
        for step in raw_plan:
            value = str(step or "").strip()
            if value:
                plan.append(value)
    elif isinstance(raw_plan, str) and raw_plan.strip():
        plan = [raw_plan.strip()]
    if mode not in DECISION_MODES:
        # Unparseable output still has to produce an answer: prefer the raw text
        # (it is usually the model talking) over an empty bubble.
        mode = DIRECT_ANSWER
        if not reply:
            reply = str(raw or "").strip()
    if mode == DIRECT_ANSWER and not reply:
        reply = str(data.get("answer") or "").strip() or str(raw or "").strip()
    if mode == DIRECT_ANSWER and not reply:
        reply = "抱歉，这一轮没有生成可用的回答，请重试或换个说法。"
    if profile not in (QUICK, DEEP):
        profile = QUICK if mode == DIRECT_ANSWER else ""
    flow = str(data.get("flow") or "").strip().lower()
    if flow not in FLOW_CHOICES:
        flow = ""
    if mode == DIRECT_ANSWER:
        flow = DIRECT_ANSWER
    return {"mode": mode, "profile": profile, "reply": reply, "plan": plan, "flow": flow}


def _valid_model_decision(raw: str) -> bool:
    """True when the model returned a complete decision, not a broken object."""

    try:
        loaded = json.loads(_strip_fence(raw))
    except (TypeError, ValueError):
        return False
    if not isinstance(loaded, dict):
        return False
    mode = str(loaded.get("mode") or "").strip().lower()
    if mode not in DECISION_MODES:
        return False
    if mode == DIRECT_ANSWER:
        return bool(str(loaded.get("reply") or loaded.get("answer") or "").strip())
    return True


def _default_chat(workspace: Any, provider: str, prompt: str) -> str:
    from partner.kernel.ports import direct_api

    api = direct_api()
    return str(api.chat(
        prompt,
        max_tokens=900,
        temperature=0.0,
        purpose="entry_decision",
        provider=str(provider or ""),
        workspace=str(workspace),
    ) or "")


def normalize_entry_flow(flow: str, decision: dict, rule: TurnDecision, text: str,
                         workspace: Any) -> str:
    """Guard a model-recommended flow; return "" when the default flow should stay."""

    mode = str(decision.get("mode") or "")
    if mode == DIRECT_ANSWER:
        return DIRECT_ANSWER
    if mode != PROJECT_ITERATION:
        return ""
    candidate = str(flow or "").strip().lower()
    if candidate not in FLOW_CHOICES or candidate == DIRECT_ANSWER:
        return ""
    if candidate == "computer_use":
        from partner.routing.cua_intent import detect_cua_request

        if detect_cua_request(text):
            return "computer_use"
        return "project_iteration"
    if candidate == "quick_action":
        # research/quality-heavy work must never take the fast lane
        if rule.research_intent or (rule.mode == PROJECT_ITERATION and rule.profile != QUICK):
            return "project_iteration"
    if candidate == "research_brief":
        if not local_evidence_research(text, workspace):
            return "project_iteration"
    return candidate


def decide_turn(*, workspace: Any, text: str, messages: Iterable[Any] = (),
                provider: str = "", chat: Callable[[Any, str, str], str] | None = None,
                has_attachments: bool = False) -> dict:
    """One model call: answer directly, or return the plan for a work flow."""
    # Deterministic CUA routing: an explicit desktop/app action always takes the
    # computer_use flow; no second entry-decision model call is needed.
    from partner.routing.cua_intent import detect_cua_request

    if detect_cua_request(text) and not has_attachments:
        rule = classify_request(text, recent_messages=messages)
        return {
            "mode": PROJECT_ITERATION, "profile": QUICK, "research_intent": False,
            "flow": "computer_use", "reply": "", "plan": ["解析电脑操作请求（默认关闭则确定性拒绝）"],
            "rule": "deterministic:computer_use", "deterministic": True,
            "error": "",
        }
    rule = classify_request(text, recent_messages=messages)
    prompt = build_prompt(text, messages, rule, workspace=workspace)
    caller = chat or _default_chat
    try:
        raw = caller(workspace, str(provider or ""), prompt)
    except Exception as exc:  # noqa: BLE001 - a broken gateway must not lose the turn
        logger.warning("entry decision model call failed: %s", exc)
        return {"mode": DIRECT_ANSWER, "profile": QUICK, "research_intent": False,
                "flow": "", "reply": "模型服务暂时不可用，请稍后再试一次。",
                "plan": [], "error": f"{type(exc).__name__}: {exc}"}
    decision = parse_decision(raw)
    # A valid model decision is authoritative.  The deterministic rules are only
    # a fallback for malformed output or a physical attachment constraint.
    if has_attachments and decision["mode"] != PROJECT_ITERATION:
        logger.info("entry decision overridden by routing rules: %s", rule.reason)
        decision = {"mode": PROJECT_ITERATION, "profile": rule.profile,
                    "reply": "", "plan": build_plan(text, rule.profile,
                                                   research_intent=rule.research_intent)}
    elif not _valid_model_decision(raw) and rule.mode == PROJECT_ITERATION:
        decision = {"mode": PROJECT_ITERATION, "profile": rule.profile,
                    "reply": "", "plan": build_plan(text, rule.profile,
                                                   research_intent=rule.research_intent)}
    profile = decision.get("profile") or rule.profile or (QUICK if decision["mode"] == DIRECT_ANSWER else DEEP)
    if decision["mode"] == PROJECT_ITERATION and not decision["plan"]:
        decision["plan"] = build_plan(text, profile, research_intent=rule.research_intent)
    decision["profile"] = profile
    decision["research_intent"] = bool(rule.research_intent)
    decision["rule"] = rule.reason
    if decision["mode"] == DIRECT_ANSWER:
        decision["flow"] = DIRECT_ANSWER
    else:
        decision["flow"] = normalize_entry_flow(str(decision.get("flow") or ""), decision,
                                                rule, text, workspace)
    if decision["mode"] == PROJECT_ITERATION and not decision["plan"]:
        decision["plan"] = [str(text or "").strip()[:800] or "执行用户请求"]
    return decision


__all__ = [
    "DECISION_MODES", "DIRECT_ANSWER", "FLOW_CHOICES", "PROJECT_ITERATION",
    "DECISION_PROMPT", "build_prompt", "normalize_entry_flow", "parse_decision",
    "decide_turn",
]
