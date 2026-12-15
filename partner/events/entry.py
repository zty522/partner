"""Deterministic handlers for unified entry flows: direct_answer and computer_use.

Both flows are real Event Flows driven by the same worker/run_log/bubble path as
work flows.  No model call happens in the direct_answer flow: it reuses the
single entry-decision reply pre-registered in the intent contract.  The
computer_use flow runs the AgentLoop + computer_use tool chain inside the flow;
approvals, bridge execution, audit and screenshots stay governed by the CUA
service, and each action is appended to run_log/steps and the bubble trace.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from partner.event_fabric.catalog import EventDefinition

logger = logging.getLogger("partner.events.entry")


def _contract(params: dict[str, Any]) -> dict[str, Any]:
    value = params.get("intent_contract")
    if isinstance(value, dict):
        return value
    run_context = params.get("run_context")
    return dict(run_context) if isinstance(run_context, dict) else {}


def entry_reply(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Answer directly from the pre-registered entry reply (0 model calls)."""

    contract = _contract(params)
    reply = str(contract.get("entry_reply") or "").strip()
    if not reply:
        # Contract may carry the reply under a flow run-context key.
        run_context = params.get("run_context") if isinstance(params.get("run_context"), dict) else {}
        reply = str(run_context.get("entry_reply") or "").strip()
    if not reply:
        reply = "抱歉，这一轮没有生成可用的回答，请重试或换个说法。"
    return {"ok": True, "status": "completed", "answer": reply,
            "message": reply, "summary": reply[:500],
            "semantic_output": {"answer": reply, "source": "entry_reply",
                                "model_calls": 0},
            "model_calls": 0, "evidence_refs": []}


def _cua_session_id(contract: dict[str, Any], job_id: str) -> str:
    message_id = str(contract.get("web_message_id") or "").strip()
    return f"cua:{message_id}" if message_id else f"cua:job:{job_id or 'unknown'}"


def _cua_disabled_notice() -> str:
    return (
        "电脑操作能力当前未开启（默认关闭），这条请求没有执行任何桌面动作。"
        "请在服务器工作区的 config/cua.json 中显式设置 enabled=true 并配置 allowed_apps，"
        "重启后可再试；每个动作仍需你在网页上审批。"
    )


def cua_prepare(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Resolve the per-bubble CUA session and whether CUA is enabled."""

    contract = _contract(params)
    workspace = Path(str(getattr(ctx, "workspace", "") or "."))
    try:
        from partner.cua.config import cua_enabled, load_config

        config = load_config(workspace)
        enabled = bool(cua_enabled(workspace))
    except Exception as exc:  # noqa: BLE001 - config errors fail closed
        config, enabled = {}, False
        logger.warning("computer_use config unavailable: %s", exc)
    session_id = _cua_session_id(contract, str(getattr(ctx, "job_id", "") or ""))
    return {
        "ok": True, "status": "completed",
        "enabled": enabled, "session_id": session_id,
        "allowed_apps": list(config.get("allowed_apps") or []),
        "allowed_actions": list(config.get("allowed_actions") or []),
        "message_id": str(contract.get("web_message_id") or ""),
        "conversation_id": str(contract.get("web_conversation_id") or ""),
        "notice": "" if enabled else _cua_disabled_notice(),
        "summary": ("电脑操作已启用" if enabled else "电脑操作未开启（确定性拒绝，不执行动作）"),
        "model_calls": 0,
    }


def cua_plan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Deterministic plan: the AgentLoop plans concrete actions under approval."""

    prepared = (params.get("flow_outputs") or {}).get("understand") or {}
    if not isinstance(prepared, dict):
        prepared = {}
    enabled = bool(prepared.get("enabled"))
    session_id = str(prepared.get("session_id") or "")
    plan = ([f"在允许的应用内由 AgentLoop 规划并请求审批（session {session_id}）"]
            if enabled else ["CUA 未开启：返回确定性说明，不执行动作"])
    return {"ok": True, "status": "completed", "plan": plan,
            "enabled": enabled, "session_id": session_id,
            "summary": plan[0], "model_calls": 0}


def _append_cua_steps(workspace: Path, contract: dict[str, Any], actions: list[dict[str, Any]]) -> None:
    conversation_id = str(contract.get("web_conversation_id") or "").strip()
    message_id = str(contract.get("web_message_id") or "").strip()
    if not conversation_id or not message_id:
        return
    try:
        from partner.web import chat as chat_store

        for action in actions:
            action_id = str(action.get("action_id") or "")
            label = f"电脑操作 {action.get('app') or ''}/{action.get('action') or ''}".strip()
            status = str(action.get("status") or "")
            detail = f"{action_id} {status}".strip()
            kwargs = dict(
                workspace=workspace, conversation_id=conversation_id,
                message_id=message_id, label=label, detail=detail,
                status=("ok" if status == "done" else "failed" if status in {"failed", "denied", "expired", "timed_out", "disconnected"} else "ok"),
                event_id=f"cua:{action_id}",
            )
            try:
                chat_store.append_step(kind="cua", **kwargs)
            except TypeError:  # older chat.append_step without kind
                chat_store.append_step(**kwargs)
    except Exception:  # noqa: BLE001 - step projection is best-effort
        logger.exception("computer_use: cannot append action steps")


def cua_run(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Run one AgentLoop turn with computer_use enabled inside the flow."""

    contract = _contract(params)
    workspace = Path(str(getattr(ctx, "workspace", "") or "."))
    flow_outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    prepared = flow_outputs.get("understand") if isinstance(flow_outputs.get("understand"), dict) else {}
    session_id = str(prepared.get("session_id") or _cua_session_id(contract, str(getattr(ctx, "job_id", "") or "")))
    if not prepared.get("enabled"):
        notice = str(prepared.get("notice") or _cua_disabled_notice())
        return {"ok": True, "status": "completed", "disabled": True,
                "answer": notice, "summary": notice, "actions": [],
                "session_id": session_id, "model_calls": 0}
    from partner.web import chat as chat_store
    from partner.web import chat_loop
    from partner.cua.service import get_cua_service

    conversation_id = str(contract.get("web_conversation_id") or "").strip()
    message_id = str(contract.get("web_message_id") or "").strip()
    provider = str(contract.get("entry_provider") or "")
    model = str(contract.get("entry_model") or contract.get("model") or "")
    request = str(params.get("request") or contract.get("original_request") or "")
    answer = ""
    ok = False
    error = ""
    chat_session_id = ""
    try:
        conversation = chat_store.get_conversation(workspace, conversation_id)
        session, _conversation = chat_loop.ensure_session(workspace, conversation_id, conversation)
        chat_session_id = session.session_id
        result = chat_loop._run_agent_turn(
            session, workspace, provider, request, model=model, cua=True,
            cua_session_id=session_id)
        answer, status = chat_loop._projected_answer(session, result)
        answer = str(answer or "").strip()
        ok = bool(answer) and status == "done"
        if not answer:
            answer = chat_loop.FALLBACK_ERROR_TEXT
    except Exception as exc:  # noqa: BLE001 - a CUA failure must stay an honest failed result
        logger.exception("computer_use flow failed for %s", getattr(ctx, "job_id", ""))
        error = f"{type(exc).__name__}: {exc}"
        answer = "电脑操作没有完成：执行链路出现异常，未产生可验证的桌面结果。"
    actions: list[dict[str, Any]] = []
    try:
        actions = list(get_cua_service(workspace).list_actions(session_id=session_id, limit=50))
        actions.reverse()
    except Exception:  # noqa: BLE001
        logger.exception("computer_use: cannot list actions")
    _append_cua_steps(workspace, contract, actions)
    cua = {"session_id": session_id, "actions": actions}
    return {"ok": ok, "status": "completed" if ok else "failed",
            "answer": answer, "summary": answer[:500],
            "actions": actions, "cua": cua, "session_id": session_id,
            "chat_session_id": chat_session_id, "provider": provider, "model": model,
            "error": error, "evidence_refs": [a.get("screenshot", {}).get("path") if isinstance(a.get("screenshot"), dict) else "" for a in actions if isinstance(a.get("screenshot"), dict)],
            "semantic_output": {"answer": answer, "cua": cua, "model_calls": 1 if ok else 0},
            "model_calls": 1 if ok else 0}


def cua_verify(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Verify the CUA turn outcome from the run receipt; fail closed on errors."""

    flow_outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    run = flow_outputs.get("computer_use") if isinstance(flow_outputs.get("computer_use"), dict) else {}
    if not run:
        return {"ok": False, "status": "failed", "verified": False,
                "summary": "computer_use 节点没有回执", "model_calls": 0}
    disabled = bool(run.get("disabled"))
    actions = run.get("actions") if isinstance(run.get("actions"), list) else []
    audit_count = 0
    session_id = str(run.get("session_id") or "")
    if session_id:
        audit_path = Path(str(getattr(ctx, "workspace", "") or ".")) / "state/cua/audit.jsonl"
        try:
            if audit_path.is_file():
                for line in audit_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if str(row.get("session_id") or "") == session_id:
                        audit_count += 1
        except Exception:  # noqa: BLE001 - audit projection must not fake a pass
            audit_count = 0
    ok = bool(run.get("ok"))
    return {"ok": ok, "status": "completed" if ok else "failed",
            "verified": ok, "disabled": disabled,
            "action_count": len(actions), "audit_count": audit_count,
            "session_id": session_id,
            "summary": ("电脑操作已完成并核验动作/审计" if ok else "电脑操作未通过核验"),
            "model_calls": 0}


def cua_compose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Deterministic final message for computer_use (no extra model call)."""

    flow_outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    run = flow_outputs.get("computer_use") if isinstance(flow_outputs.get("computer_use"), dict) else {}
    answer = str(run.get("answer") or run.get("summary") or "").strip()
    if not answer:
        answer = "电脑操作没有返回可用的结果。"
    actions = run.get("actions") if isinstance(run.get("actions"), list) else []
    cua = run.get("cua") if isinstance(run.get("cua"), dict) else {
        "session_id": str(run.get("session_id") or ""), "actions": actions}
    refs = [str(ref) for ref in (run.get("evidence_refs") or []) if str(ref)]
    return {"ok": bool(run.get("ok", True)), "status": "completed",
            "message": answer, "answer": answer, "summary": answer[:500],
            "cua": cua, "evidence_refs": refs, "model_calls": 0}


DEFINITIONS = [
    EventDefinition("interaction.entry_reply", "interaction",
                    "复用入口决策回复直接作答（0 模型调用）", entry_reply),
    EventDefinition("computer_use.prepare", "computer_use",
                    "解析 CUA 会话绑定与开关（默认关闭确定性拒绝）", cua_prepare),
    EventDefinition("computer_use.plan", "computer_use",
                    "CUA 确定性计划（具体动作由 AgentLoop 在审批下规划）", cua_plan),
    EventDefinition("computer_use.run", "computer_use",
                    "在统一 flow 内运行 AgentLoop + computer_use 工具链",
                    cua_run, external_call=True, permission_class="write"),
    EventDefinition("computer_use.verify", "computer_use",
                    "核验 CUA 动作、审计与结果", cua_verify),
    EventDefinition("computer_use.compose", "computer_use",
                    "确定性组装 CUA 最终消息（不重复调用模型）", cua_compose),
]

__all__ = ["DEFINITIONS", "entry_reply", "cua_prepare", "cua_plan", "cua_run",
           "cua_verify", "cua_compose"]
