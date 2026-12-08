"""LLM send/no-send gate for user-visible lifecycle messages.

The rule-based ``should_publish`` filter decides *when a candidate may
exist*; this gate decides *whether to actually send it*, grounded in the
real chat history (duplicate / too-frequent / too-long-silent).

It never rewrites the message: the composed text is the authoritative
wording (a second generative pass replaced real results with generic prose
on 2026-12-08).  The gate fails open (send) so a broken model call never
silently drops a message.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_GATE_PROMPT = """你负责决定一条发给项目负责人的进度消息该不该发。你**不改写**消息文本——文本由上游 compose 节点负责，你只回答“发/不发”。

【当前任务】（用户要求，判断消息是否围绕它）
{goal}

【聊天记录】（最近对话，含时间戳）
{chat}

【近期任务】
{recent_jobs}

【运行状态】
{status}

【候选消息】（由内部事件生成）
{candidate}

【判断规则】
1. 相关性：候选消息必须服务于【当前任务】；与用户要求无关（如旧项目话术）→ send=false。
2. 重复检测：聊天记录里已经发过同类信息（同一件事/同一个结果）→ send=false，除非候选里有用户还不知道的新事实。
3. 空确认：聊天记录已发过"已收到/收到/正在处理/还在进行"类确认，而候选仍只是同样的空确认（没有具体新事实）→ send=false。
4. 太久没回复：距上次发送超过 25 分钟且候选里有具体新事实 → send=true；若只是空话 → send=false。
5. 太频繁：10 分钟内已发过 2 条以上 → send=false。

【输出格式】严格 JSON，不要多余文字：
{{"send": true 或 false, "reason": "一句话判断理由"}}"""


def _call_gate_llm(ctx: Any, prompt: str) -> dict:
    from partner.kernel.ports import event_llm_call_model as call_model
    raw, _ = call_model(ctx, purpose="lifecycle_publish_gate", prompt=prompt)
    text = str(raw or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("gate llm returned no JSON")
    parsed = json.loads(text[start:end + 1])
    return parsed


def publish_gate(
    *,
    workspace,
    ctx,
    candidate: str,
    facts: dict[str, Any],
) -> dict[str, Any]:
    """Decide whether to send the candidate message (never rewrites it).

    The candidate text is authoritative.  Fails open: any model/parse failure
    returns send=True with the original candidate so a lifecycle update is
    never silently dropped.
    """
    try:
        from partner.messaging.chat_context import chat_context, recent_jobs
        persona = str(getattr(ctx, "instance_id", "") or "")
        sender = str(getattr(ctx, "sender_id", "") or "")
        chat_workspace = getattr(ctx, "workspace", None) or workspace
        cc = chat_context(
            workspace, chat_workspace=chat_workspace,
            persona_hint=persona, sender_id=sender,
            request=str(facts.get("request") or "")[:2000],
        )
        chat = str(cc.get("recent_chat") or "(暂无聊天记录)")[-2500:]
        jobs = str(cc.get("recent_jobs") or "")[:1200]
        # (2026-10-21 问题50) status 对"发不发"判断用处最小，裁剪到 800 字，
        # 配合 LLM Gatekeeper 让 27b 推理的每次 gate 调用更轻（实测一次占模型 760s）。
        status = json.dumps(cc.get("runtime_status") or {}, ensure_ascii=False)[:800]
        # Bind the publication to the task the user actually asked for: the
        # gate must never let stale project-cycle prose leak into the reply.
        contract = facts.get("intent_contract")
        goal = ""
        if isinstance(contract, dict):
            goal = str(contract.get("original_request") or "")[:600]
        if not goal:
            goal = str(facts.get("request") or getattr(ctx, "request", "") or "")[:600]
        prompt = _GATE_PROMPT.format(
            goal=goal or "(未提供任务原文，按候选消息内容判断)",
            chat=chat, recent_jobs=jobs, status=status, candidate=str(candidate or "")[:1500])
        decision = _call_gate_llm(ctx, prompt)
        send = bool(decision.get("send", True))
        reason = str(decision.get("reason") or "")[:200]
        return {
            "ok": True, "send": send, "message": candidate,
            "reason": reason, "gate": "llm",
        }
    except Exception as exc:  # noqa: BLE001 - fail open
        return {
            "ok": True, "send": True, "message": candidate,
            "reason": f"gate_fallback: {type(exc).__name__}",
            "gate": "fallback",
        }


def last_push_ts(workspace) -> float:
    """Seconds since the newest delivered outbound message for the persona.

    Bounded scan of the outbound tree only (no full-workspace walk), so it
    stays outside the maintenance-only index discipline.
    """
    try:
        root = os.path.join(str(workspace), "state", "application", "outbound")
        newest = 0.0
        for sent in Path(root).rglob("*.sent"):
            mtime = sent.stat().st_mtime
            if mtime > newest:
                newest = mtime
        return newest
    except OSError:
        return 0.0


__all__ = ["publish_gate", "last_push_ts"]
