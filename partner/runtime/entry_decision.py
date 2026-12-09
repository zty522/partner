"""Single-call entry decision for one user turn.

A turn becomes a Job first (``intent_contract["entry"] == "turn"``); the executor
calls :func:`decide_turn` exactly once before the flow starts.  The decision
returns either a direct answer (the job completes with the answer in
``metadata.turn_reply``) or a bounded plan (the plan is written back into the
intent contract as ``precomputed_plan`` so the project flow's ``plan`` event does
not call the model again).

This replaces the old three-call intent pipeline (observe -> counter -> synth).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Iterable

logger = logging.getLogger("partner.runtime.entry_decision")

DIRECT_ANSWER = "direct_answer"
PROJECT_ITERATION = "project_iteration"
DECISION_MODES = (DIRECT_ANSWER, PROJECT_ITERATION)

DECISION_PROMPT = """你是 Partner 研究助手的入口分诊器。读下面的最近对话和用户最新消息，决定这一次怎么处理，只输出一个 JSON 对象。

两种处理方式：
- "direct_answer"：普通对话。问候、概念解释、问答、闲聊、澄清、给建议、追问细节等——凡是能直接说清楚的，都用这种方式，并在 reply 里给出中文回答（简洁、直接、诚实；不知道就说不知道，不要编造）。reply 是直接给用户看的话，必须像正常聊天一样直接回答；绝对不要描述你自己是"分诊器"、不要提 JSON / mode / 决策 / 流程 / 路由等内部机制，也不要把判断过程说出来。用户问"你是谁"时，直接以 Partner 研究助手身份回答（能查证工作区、跑任务、给结论的研究助手）。
- "project_iteration"：需要多步骤执行的任务。要查证、读写工作区文件、跑命令、检查系统状态、产出报告/文件、做实验等。给出 plan：3-8 条中文步骤，每条一句话，按执行顺序。

只输出 JSON，格式：
{"mode": "direct_answer" 或 "project_iteration", "reply": "direct_answer 时填回答", "plan": ["步骤1", "步骤2"]}

不要输出 JSON 以外的任何内容。"""

MAX_RECENT_MESSAGES = 12
MAX_MESSAGE_CHARS = 1200
MAX_PROMPT_CHARS = 12000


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


def build_prompt(text: str, messages: Iterable[Any]) -> str:
    history = _recent_block(messages) or "（无）"
    body = str(text or "").strip()[:4000]
    prompt = f"{DECISION_PROMPT}\n\n【最近对话】\n{history}\n\n【用户最新消息】\n{body}"
    return prompt[:MAX_PROMPT_CHARS]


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
    """Parse one model answer into ``{"mode", "reply", "plan"}``."""
    text = _strip_fence(raw)
    data: dict = {}
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            data = loaded
    except (TypeError, ValueError):
        data = {}
    mode = str(data.get("mode") or "").strip().lower()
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
    return {"mode": mode, "reply": reply, "plan": plan}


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


def decide_turn(*, workspace: Any, text: str, messages: Iterable[Any] = (),
                provider: str = "", chat: Callable[[Any, str, str], str] | None = None) -> dict:
    """One model call: answer directly, or return the plan for a work flow."""
    prompt = build_prompt(text, messages)
    caller = chat or _default_chat
    try:
        raw = caller(workspace, str(provider or ""), prompt)
    except Exception as exc:  # noqa: BLE001 - a broken gateway must not lose the turn
        logger.warning("entry decision model call failed: %s", exc)
        return {"mode": DIRECT_ANSWER,
                "reply": "模型服务暂时不可用，请稍后再试一次。",
                "plan": [], "error": f"{type(exc).__name__}: {exc}"}
    decision = parse_decision(raw)
    if decision["mode"] == PROJECT_ITERATION and not decision["plan"]:
        decision["plan"] = [str(text or "").strip()[:800] or "执行用户请求"]
    return decision


__all__ = [
    "DECISION_MODES", "DIRECT_ANSWER", "PROJECT_ITERATION",
    "DECISION_PROMPT", "build_prompt", "parse_decision", "decide_turn",
]
