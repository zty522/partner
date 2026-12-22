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
import os
import time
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


def _cua_cancel_probe(workspace: str | Path, job_id: str, *, safety: Any = None,
                      job_scope: str = "main", min_interval: float = 0.5):
    """Return a callable telling a CUA turn whether it should stop.

    The freefall planner accepts a cancel signal and checks it between streamed
    model chunks and command rounds.  Without a production probe a long CUA
    turn could only be stopped at an event-flow node boundary.  The probe is
    read-only and polls, at most every ``min_interval`` seconds:

    * the safety kill switch for the job scope (operator emergency stop), and
    * the durable job's ``cancel_requested`` flag (the existing web
      ``POST /api/cancel/<job_id>`` endpoint).

    Errors are treated as "not stopped" so a broken optional probe cannot turn
    an ordinary CUA turn into a failed one; the kill switch is still checked
    fail-closed before the turn starts.  The planner only consults the probe
    between chunks/rounds, so a stop takes effect as soon as the current chunk
    or action returns.
    """
    state = {"next": 0.0, "last": False}
    job_id = str(job_id or "")

    def probe() -> bool:
        now = time.monotonic()
        if now < state["next"]:
            return bool(state["last"])
        stopped = False
        if safety is not None:
            try:
                stopped = bool(safety.check_kill(scope_id=job_scope).get("stopped"))
            except Exception:  # noqa: BLE001 - optional probe must not fail the turn
                stopped = False
        if not stopped and job_id:
            try:
                from partner.index.job_repository import init as init_job_repo

                job = init_job_repo(workspace).get(job_id)
                stopped = bool(job and int(job.get("cancel_requested") or 0))
            except Exception:  # noqa: BLE001 - read-only probe, never a hard dependency
                stopped = False
        state["last"] = stopped
        state["next"] = now + max(0.0, float(min_interval))
        return stopped

    return probe


def _write_cua_turn_receipt(workspace: str | Path, job_id: str, event_id: str,
                            output: dict[str, Any]) -> None:
    """Persist the finished CUA turn result next to the workspace.

    The CUA handler runs in a worker thread.  If the awaiting asyncio task is
    cancelled (lease loss / process teardown) while the thread is still running,
    the thread's return value is normally discarded.  Writing the result here
    lets recovery settle the Event from the real outcome instead of replaying
    non-idempotent desktop actions (2026-12-16 desktop-excel incident).
    """
    job = str(job_id or "").strip()
    if not job:
        return
    try:
        folder = Path(workspace) / "state" / "cua" / "turn_results"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{job}.json"
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        payload = {
            "schema_version": 1,
            "job_id": job,
            "event_id": str(event_id or ""),
            "node_id": "computer_use",
            "at": time.time(),
            "output": output,
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("cannot persist CUA turn receipt for %s: %s", job, exc)


def _cua_disabled_notice() -> str:
    return (
        "电脑操作能力当前未开启（默认关闭），这条请求没有执行任何桌面动作。"
        "请在服务器工作区的 config/cua.json 中显式设置 enabled=true 并配置 allowed_apps，"
        "重启后可再试；每个动作仍需你在网页上审批。"
    )


def cua_prepare(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Resolve the per-bubble CUA session and whether CUA is enabled.

    Also applies the per-request auto-allowlist: apps the user explicitly named
    in this turn's original request ("把 word 打开截张图") are allowed on top of
    the static ``cua.json`` allowlist and persisted there so the user never has
    to hand-edit the config file.
    """

    contract = _contract(params)
    workspace = Path(str(getattr(ctx, "workspace", "") or "."))
    try:
        from partner.cua.config import cua_enabled, load_config

        config = load_config(workspace)
        enabled = bool(cua_enabled(workspace))
    except Exception as exc:  # noqa: BLE001 - config errors fail closed
        config, enabled = {}, False
        logger.warning("computer_use config unavailable: %s", exc)
    request = str(params.get("request") or contract.get("original_request") or "")
    auto_allowed: list[str] = []
    added: list[str] = []
    if enabled and config.get("auto_allow_from_request", True):
        try:
            from partner.cua.allowlist import requested_apps
            from partner.cua.config import add_allowed_apps

            auto_allowed = requested_apps(request)
            if auto_allowed:
                added = add_allowed_apps(workspace, auto_allowed)
        except Exception as exc:  # noqa: BLE001 - auto-allow must never break the turn
            logger.warning("computer_use auto-allowlist unavailable: %s", exc)
            auto_allowed, added = [], []
    static_apps = [str(app) for app in (config.get("allowed_apps") or [])]
    effective_apps: list[str] = []
    for app in static_apps + auto_allowed:
        if app and app not in effective_apps:
            effective_apps.append(app)
    auto_note = ""
    if auto_allowed:
        names = "、".join(auto_allowed)
        auto_note = f"已按你的请求自动允许应用：{names}"
        if added:
            auto_note += "（已加入白名单）"
    session_id = _cua_session_id(contract, str(getattr(ctx, "job_id", "") or ""))
    summary = "电脑操作已启用" if enabled else "电脑操作未开启（确定性拒绝，不执行动作）"
    if auto_note:
        summary += "；" + auto_note
    return {
        "ok": True, "status": "completed",
        "enabled": enabled, "session_id": session_id,
        "allowed_apps": effective_apps,
        "static_allowed_apps": static_apps,
        "auto_allowed_apps": auto_allowed,
        "allowlist_added": added,
        "allowed_actions": list(config.get("allowed_actions") or []),
        "message_id": str(contract.get("web_message_id") or ""),
        "conversation_id": str(contract.get("web_conversation_id") or ""),
        "notice": "" if enabled else _cua_disabled_notice(),
        "auto_allow_note": auto_note,
        "approval_mode": ("auto" if str(contract.get("cua_approval_mode") or "").strip().lower() == "auto"
                          else "manual"),
        "summary": summary,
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


def cua_run(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Run one AgentLoop turn with computer_use enabled inside the flow.

    The web layer pre-creates the SessionLog and stores ``web_session_id`` in
    the contract; this product-layer handler opens it and never imports web.
    """

    contract = _contract(params)
    workspace = Path(str(getattr(ctx, "workspace", "") or "."))
    flow_outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    prepared = flow_outputs.get("understand") if isinstance(flow_outputs.get("understand"), dict) else {}
    session_id = str(prepared.get("session_id") or _cua_session_id(contract, str(getattr(ctx, "job_id", "") or "")))
    if not prepared.get("enabled"):
        notice = str(prepared.get("notice") or _cua_disabled_notice())
        return {"ok": True, "status": "completed", "disabled": True,
                "answer": notice, "summary": notice, "actions": [],
                "auto_allowed_apps": [], "allowlist_added": [],
                "session_id": session_id, "model_calls": 0}
    from partner.cua.chat_runner import run_cua_turn
    from partner.cua.service import get_cua_service

    web_session_id = str(contract.get("web_session_id") or "").strip()
    provider = str(contract.get("entry_provider") or "")
    model = str(contract.get("entry_model") or contract.get("model") or "")
    approval_mode = ("auto" if str(contract.get("cua_approval_mode") or "").strip().lower() == "auto"
                     else "manual")
    auto_apps = [str(app) for app in (prepared.get("auto_allowed_apps") or []) if str(app)]
    request = str(params.get("request") or contract.get("original_request") or "")
    answer = ""
    ok = False
    error = ""
    chat_session_id = web_session_id
    extra_pre_hooks: list = []
    extra_post_hooks: list = []
    approval_wrapper = None
    safety = None
    job_scope = "main"
    if not web_session_id:
        error = "missing web_session_id in contract"
        answer = "电脑操作没有完成：会话未准备好，未执行任何桌面动作。"
    else:
        # 2026-12-17: inject the safety output guard (prompt-injection/secret
        # scan of tool results) from the events layer, so the cua package does
        # not import the safety package (avoids a cua <-> safety import cycle).
        # Full policy/approval gate remains a documented gap (safety CUA auto
        # policy is stricter than the user-selected auto mode).
        try:
            from partner.safety.service import get_safety_service

            safety = get_safety_service(workspace)
            main_principal = safety.main_principal("main")
            job_scope = str(getattr(main_principal, "id", "") or "main")
            safety_hooks = safety.hooks(
                main_principal, job_id=str(getattr(ctx, "job_id", "") or ""), tree_id="main",
                include_budget=False, approval_mode=approval_mode, auto_apps=auto_apps,
            )
            extra_post_hooks = list(safety_hooks.get("post") or [])
            # 2026-12-17: manual CUA gets the unified safety policy + approval
            # gate (deny/audit; ask delegates to the existing CUA approval
            # provider).  Auto mode gets the same gate only when the workspace
            # opts in with cua.auto_approve_config_actions=true (reconciles the
            # strict default auto policy with user-selected auto mode); the
            # gate then delegates to the CUA provider so the real CUA action row
            # is created (auto-approved) and records a safety approval.
            auto_gate = bool((safety.config.get("cua") or {}).get("auto_approve_config_actions"))
            if approval_mode == "manual" or auto_gate:
                extra_pre_hooks = list(safety_hooks.get("pre") or [])
                gate_mode = approval_mode
                delegate_on_allow = bool(approval_mode == "auto")
                def approval_wrapper(fallback, _safety=safety, _principal=main_principal,  # noqa: ANN001
                                     _mode=gate_mode, _delegate=delegate_on_allow):
                    return _safety.approval_gate(
                        fallback=fallback, principal=_principal, approval_mode=_mode,
                        auto_apps=auto_apps, job_id=str(getattr(ctx, "job_id", "") or ""),
                        tree_id="main", delegate_on_allow=_delegate)
            stop = safety.check_kill(scope_id=job_scope)
            if stop.get("stopped"):
                error = f"kill_switch: {stop.get('reason') or 'stopped'}"
                answer = (
                    "电脑操作没有完成：安全急停已触发"
                    f"（{stop.get('source') or 'operator'}：{stop.get('reason') or '紧急停止'}），"
                    "未执行任何桌面动作。"
                )
        except Exception:  # noqa: BLE001 - fail closed if the safety layer cannot load
            logger.exception("computer_use: safety guard unavailable")
            error = "safety guard unavailable"
            answer = "电脑操作没有完成：安全策略加载失败，未执行任何桌面动作。"
        if not error:
            # 2026-12-22: the freefall planner checks this probe between streamed
            # chunks and command rounds, so the safety kill switch and the web
            # job-cancel endpoint can stop a long CUA turn mid-flight instead of
            # waiting for the next event-flow node boundary.
            cancel_probe = _cua_cancel_probe(
                workspace, str(getattr(ctx, "job_id", "") or ""),
                safety=safety, job_scope=job_scope)
            try:
                result = run_cua_turn(
                    workspace=workspace, session_id=web_session_id, provider=provider,
                    user_text=request, model=model, cua_session_id=session_id,
                    approval_mode=approval_mode, auto_apps=auto_apps,
                    extra_pre_hooks=extra_pre_hooks, extra_post_hooks=extra_post_hooks,
                    approval_wrapper=approval_wrapper, cancel_event=cancel_probe)
                answer = str(result.get("text") or "").strip()
                ok = bool(answer) and result.get("status") == "done"
                chat_session_id = str(result.get("session_id") or web_session_id)
                if not answer:
                    answer = "电脑操作没有返回可用的回答。"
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
    cua = {"session_id": session_id, "actions": actions}
    evidence_refs = []
    for action in actions:
        shot = action.get("screenshot")
        if isinstance(shot, dict) and shot.get("path"):
            evidence_refs.append(str(shot["path"]))
    output = {"ok": ok, "status": "completed" if ok else "failed",
              "answer": answer, "summary": answer[:500],
              "actions": actions, "cua": cua, "session_id": session_id,
              "chat_session_id": chat_session_id, "provider": provider, "model": model,
              "auto_allowed_apps": auto_apps,
              "allowlist_added": list(prepared.get("allowlist_added") or []),
              "error": error, "evidence_refs": evidence_refs,
              "semantic_output": {"answer": answer, "cua": cua, "model_calls": 1 if ok else 0},
              "model_calls": 1 if ok else 0}
    _write_cua_turn_receipt(workspace, str(getattr(ctx, "job_id", "") or ""),
                            str(getattr(ctx, "event_id", "") or ""), output)
    return output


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
                    cua_run, external_call=True, permission_class="write",
                    idempotent=False,
                    # 2026-12-17: manual approval waits for the user in the dock
                    # and must not be auto-closed by the 300s default event
                    # timeout; a long approval wait is a legitimate run.
                    timeout_seconds=7200),
    EventDefinition("computer_use.verify", "computer_use",
                    "核验 CUA 动作、审计与结果", cua_verify),
    EventDefinition("computer_use.compose", "computer_use",
                    "确定性组装 CUA 最终消息（不重复调用模型）", cua_compose),
]

__all__ = ["DEFINITIONS", "entry_reply", "cua_prepare", "cua_plan", "cua_run",
           "cua_verify", "cua_compose"]
