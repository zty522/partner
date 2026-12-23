"""AgentLoop turn runner for computer_use (product layer, no web imports).

Used by the computer_use Event Flow and by the web chat_loop (compatibility
re-export).  The web layer pre-creates/opens the SessionLog and passes its id
through the contract; this module only builds LLM/tools/approval/session seams,
runs one AgentLoop turn, and returns the projected answer plus CUA actions.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Tuple

from partner.agent.loop import AgentLoop, DEFAULT_SYSTEM_PROMPT, TurnResult, run_turn_sync

# Wall-clock budget for one CUA turn.  DSH's agent loop has no step cap and
# runs until the model answers (a 138-step DSH run took ~18 min); like DSH,
# we bound the turn by time (~30 min) rather than cutting the step count hard.
CUA_TURN_MAX_SECONDS = 1800.0
from partner.cua.planner import FreefallPlanner, RiskApproval, run_planner_sync
from partner.llm.seam import build_provider
from partner.session.log import SessionLog
from partner.session.projection import chat_bubbles
from partner.tools.builtin import builtin_tools
from partner.tools.hooks import PathGuard, ReadOnlyGuard
from partner.tools.pipeline import ToolCall, ToolPipeline, ToolResult
from partner.tools.registry import ToolRegistry
from partner.cua.fingerprint import model_fingerprint as resolve_model_fingerprint
from partner.cua.config import BACKGROUND_MODE_UNAVAILABLE_CODE
from partner.cua.errors import CuaError

CUA_SYSTEM_PROMPT = (
    "你是 Partner 的研究助手。需要操作用户桌面应用时，调用 computer_use 工具（app 用允许的应用：desktop 整屏截图/屏幕坐标点击输入、notepad、excel、word、powerpoint、edge、wechat、calc、explorer、local；"
    "动作 click/type/key/scroll/drag/screenshot/wait/open）；需要读写用户电脑上的本地文件或运行本机命令时，也用 computer_use 工具"
    "（app=\"local\"，动作 local_list/local_read/local_write/local_run，参数见工具描述）。"
    "打开应用/文件用 action=\"open\" 且 params 传 {\"path\": \"<允许根目录内的文件路径>\"}（excel 打开 .xlsx、word 打开 .docx、powerpoint 打开 .pptx 等），必要时 wait 1–2 秒后 action=\"screenshot\" 截全屏；"
    "不传 path 只会打开空应用，失败就如实说明。用户在本轮消息里明确点名的应用（如 excel、word、ppt）会被自动加入允许列表，直接按上面流程操作即可。"
    "典型「把 Excel 打开截张图」：先 local_list 找到文件 → excel open(path) → 可 wait 1–2 秒 → excel screenshot。"
    "每次动作会按当前审批模式处理：手动审批时等待用户在网页输入框上方的审批面板允许/拒绝；自动审批模式下自动批准并继续。批准后由已配对的本地桥执行并返回结果/截图。"
    "只对显式允许的应用、动作和本地根目录发起请求；用户拒绝、超时、桥掉线或能力关闭时如实说明，不要绕过审批重试。"
    "先确认工具/环境再动手，优先用一条命令完成；不要反复探测不存在的解释器。"
    "拿到截图后可结合画面继续下一步；普通 screenshot/inspect 只供模型观察，不会展示在用户气泡中。只有使用 `screenshot show` 或 `inspect X Y W H show` 的结果图才会进入本条消息和可下载附件；回复时直接描述看到的内容即可，不要输出文件路径或 artifact/服务器路径。"
    "坐标：click/scroll/drag 的 x,y 是原始屏幕像素（不是截图上的像素）。每张截图上叠了一层红色屏幕坐标网格：每 100 屏幕像素一条线、边缘红字就是屏幕坐标——点击时直接读目标最近的网格线（如竖线 900、横线 700），点 (900,700) 即可。"
    "截图结果末尾会列出「当前可见窗口: 标题[x0,y0,x1,y1]」——点开卡片后若出现新窗口（视频号/文章/浏览器），从列表里找到它并用 desktop screenshot 看新窗口；点完一定再截一张图核对，没命中就重读网格再点，不要重复点同一处。"
    "看视频/图片/文献：先对微信窗口截图确认位置，点聊天列表里的目标会话（如文件传输助手）→ 截图看今天的消息 → 点视频/图片/文件消息打开后再截图。"
    "也可直接看本地文件：微信文件在 D:\\wechat\\xwechat_files\\<wxid>\\msg\\file\\<年-月>\\，视频在 msg\\video\\<年-月>\\；"
    "用 local_list 列目录，local_open(path) 用默认程序打开视频/图片/PDF/文档后再 desktop screenshot 看画面，"
    "local_view_image(path) 直接把图片显示给你看（jpg/png/bmp/webp；微信 Img 目录的 .dat 是加密缓存，请在微信里点开该消息后截图）。"
    "截图文字看不清时：app 为 wechat/excel/word/edge 等时 screenshot 可加 params {\"window\": true} 只截该应用窗口（原始分辨率裁切，文字更清楚）；"
    "也可加 params {\"region\": [x, y, w, h]} 指定屏幕像素区域。裁切截图仍按约 1024 宽显示，换算：x = 区域 x0 + 相对横向位置 × 区域宽，y = 区域 y0 + 相对纵向位置 × 区域高。"
    "回到最新消息：微信聊天区向上翻过之后，右下角会出现「跳转到最新消息」按钮——先点它回到最底部；"
    "或者 scroll 用负 delta（如 -10）向下滚动。聊天列表预览里最新的消息（例如 21:00 的视频卡片）就在聊天区最底部，先看最新再往上翻。"
    "视频/视频号卡片：点卡片会打开视频号或独立播放窗口（通常在微信窗口之外）；随后用 desktop screenshot 全屏找新窗口，"
    "必要时按网格坐标点播放按钮，等 2–3 秒再截图看画面。"
    "卡片点开后的窗口：点开微信里的视频/文章/文件卡片后，内容通常在新窗口打开（视频号窗口、系统默认浏览器或 Edge）；"
    "此时不要再用 wechat 裁切截图，改用 desktop screenshot（全屏）看新窗口；视频号窗口里若有播放按钮，按网格坐标点一下播放，再隔 2–3 秒截图看画面；文章窗口用 desktop 裁切或 edge screenshot 读正文。\n"
    "docx 文献可直接 local_read(path) 读全文（按字符分页 offset/limit，每页约 3000 字符），不必先打开 Word；需要看版式时再 local_open(path) → word screenshot（加 params window:true 裁切）。"
    "步数预算约 200 步、本轮时间约 30 分钟（系统允许）：可以耐心把全天消息逐条看完、逐条点开文章和视频；先用 local_list / local_run 一条命令快速定位（微信文件在 D:\\wechat\\xwechat_files\\<wxid>\\msg\\file\\<年-月>\\、video\\<年-月>\\），"
    "能 local_open / local_view_image 直接看的就不必反复点微信；先计划再动手，每条消息读取后再决定下一步。看某天的微信消息/文件时（例如「昨天文件传输助手里的消息」）：先把聊天区滚到目标日期，逐条看完全部消息再回答——不同消息可能分散在一天里的不同时间（上午的公众号图文/文章卡片、中午的文件卡片、晚上的视频卡片），不要只看当前屏幕最底部的几条。文件类消息优先用 local_*：.docx 用 local_read 直读正文（offset/limit 分页）；.zip 用 local_run 的 PowerShell（Expand-Archive 解压到临时目录，或 System.IO.Compression 读条目）列出并读取其中 docx；.dat 是微信加密缓存不能读。文章/图文卡片点开后用微信阅读窗/浏览器窗口裁切或全屏截图读，可翻页；视频卡片点开后用 desktop 截图或 edge 截图看标题/UP主/时长/画面，必要时 local_run 请求对应网页补充信息。当天若同时有本地文件和在线卡片，两类都要覆盖：本地文件要读出内容摘要（项目名/结论/待填项），在线卡片要给出标题+UP主/公众号+时长或页数+要点。覆盖要求：在预算内覆盖「全天的消息 + 本地文件 + 卡片内容」，不要因为“步数不够”草率结束；推荐顺序：1) 先 local_list/local_read/local_run 快速读本地文件（.docx 直接 local_read 三段读完并总结；.zip 用 PowerShell Expand-Archive 解压到临时目录后逐个 local_read 其中 docx）；2) 再对微信窗口：一次 scroll 后立刻 screenshot 确认位置，直到看到目标日期的第一条（上午）消息；3) 逐条点开卡片：点卡片正文区 → desktop screenshot 看新窗口（微信阅读窗/浏览器/视频号）→ 读正文/画面后按 Alt+F4 或点右上角关闭新窗口，切回微信；4) 结束时如实列出「已读到的内容 + 没覆盖的」。同一个滚动/点击不要来回试 3 次以上：无效就换方法（拖动滚动条、点「跳转到最新消息」、Ctrl+F 搜索、或 local_run 的 PowerShell UIAutomation 枚举列表）。"
)


def run_agent_turn(session: SessionLog, workspace: Path, provider: str,
                   user_text: str, *, model: str = "", cua: bool = False,
                   cua_session_id: str = "", approval_mode: str = "manual",
                   auto_apps: list[str] | tuple[str, ...] | None = None,
                   extra_pre_hooks: list | tuple | None = None,
                   extra_post_hooks: list | tuple | None = None,
                   approval_wrapper: Any = None,
                   engine: str = "", engine_mode: str = "",
                   stream: bool | None = None,
                   max_seconds: float | None = None,
                   planner_model: str = "",
                   cancel_event: Any = None):
    """Build the three seams (LLM, tools, session) and run one synchronous turn.

    ``engine`` selects the CUA engine (``freefall`` = the streaming line-command
    planner, ``tool`` = the original tool-calling AgentLoop).  Empty means
    resolve from config/env (``cua.json`` ``engine``, ``PARTNER_CUA_ENGINE``),
    whose default is ``freefall``.  The planner-only knobs (``engine_mode``,
    ``stream``, ``max_seconds``, ``cancel_event``) also fall back to config/env.
    """

    from partner.cua.config import (cua_enabled, cua_engine, cua_engine_mode,
                                    cua_max_seconds, cua_max_steps, cua_stream,
                                    cua_planner_model, load_config)
    from partner.cua.instant import _to_action, parse_instant

    config = load_config(workspace)
    use_cua = bool(cua and cua_enabled(workspace))
    selected_engine = cua_engine(workspace, raw=(engine or None)) if use_cua else "tool"
    selected_mode = cua_engine_mode(workspace, raw=(engine_mode or None)) if use_cua else "drive"
    planner_model_name = (cua_planner_model(workspace, raw=(planner_model or None))
                          if use_cua and selected_engine == "freefall" else "")
    effective_model = planner_model_name or str(model or "")
    instant_command = None
    if use_cua and selected_mode == "drive" and bool(config.get("instant")):
        instant_command = parse_instant(str(user_text or ""))
    # The fast path is genuinely model-free: do not even construct a provider.
    llm = None if instant_command is not None else build_provider(
        workspace, str(provider or ""), model=effective_model)
    registry = ToolRegistry()
    registry.register_many(builtin_tools(workspace, allow_workflow_run=True))
    from partner.cua.registration import register_cua_tool

    register_cua_tool(registry, workspace)
    from partner.cua.approval import CuaApprovalProvider, wrap_approval_provider

    fingerprint = resolve_model_fingerprint(
        workspace, requested_model=effective_model,
        actual_model=str(getattr(llm, "model", "") or ""))
    if use_cua and selected_mode == "background":
        raise CuaError(
            BACKGROUND_MODE_UNAVAILABLE_CODE,
            "background CUA mode requires the Windows accessibility bridge and is not available",
            501,
        )
    use_planner = bool(use_cua and selected_engine == "freefall")
    if use_planner:
        # Per-call approval router for the planner: a safety "confirm"
        # decision uses a manual CuaApprovalProvider even in auto mode; every
        # other call uses the user-selected provider.  The caller's
        # approval_wrapper (unified safety gate from events/entry.py) still
        # wraps this router, so the existing safety hooks/audit keep applying.
        manual_provider = CuaApprovalProvider(
            workspace, fallback=None, model_fingerprint=fingerprint,
            default_session_id=str(cua_session_id or ""), approval_mode="manual",
            auto_apps=list(auto_apps or ()))
        base_provider = CuaApprovalProvider(
            workspace, fallback=None, model_fingerprint=fingerprint,
            default_session_id=str(cua_session_id or ""),
            approval_mode=str(approval_mode or "manual"),
            auto_apps=list(auto_apps or ()))
        if str(approval_mode or "manual") == "auto":
            # 2026-12-22: in auto mode the user pre-authorized every action; a
            # risk "confirm" routed to the manual provider would create a
            # pending approval that never expires (the run hung 27 minutes on
            # ctrl+alt+w).  Auto mode simply uses the auto provider.
            approval = base_provider
        else:
            approval = RiskApproval(base_provider, manual_provider, task=str(user_text or ""))
    else:
        approval = wrap_approval_provider(workspace, None, model_fingerprint=fingerprint,
                                          default_session_id=str(cua_session_id or ""),
                                          approval_mode=str(approval_mode or "manual"),
                                          auto_apps=list(auto_apps or ()))
    # 2026-12-17: safety policy/approval/output-guard hooks are injected by the
    # caller (events/entry.py) so the CUA package does not import the safety
    # package (that would create a cua <-> safety import cycle).  Manual mode
    # gets the full gate (policy pre-hook + approval wrapper); auto mode keeps
    # the user-selected auto approval path (safety auto policy is stricter than
    # CUA auto; that reconciliation is a documented gap) plus output guard.
    if approval_wrapper is not None:
        approval = approval_wrapper(approval)
    hooks: list[Any] = [PathGuard(workspace), ReadOnlyGuard()]
    hooks.extend(list(extra_pre_hooks or ()))
    hooks.extend(list(extra_post_hooks or ()))
    pipeline = ToolPipeline(
        registry,
        session_log=session,
        hooks=hooks,
        approval=approval,
    )
    # Conservative fast path: only an explicit config opt-in, one parsed command,
    # and the normal drive engine qualify.  Dispatch still traverses ToolPipeline,
    # preserving safety hooks, approval wrapper, action audit, and bridge receipt.
    if instant_command is not None:
        command = instant_command
        app, action, params = _to_action(command)
        call_id = "instant_" + uuid.uuid4().hex[:12]
        call = ToolCall(call_id=call_id, name="computer_use",
                        arguments={"app": app, "action": action, "params": params},
                        turn_id="instant")
        started = time.monotonic()
        stopped = False
        try:
            checker = getattr(cancel_event, "is_set", None)
            stopped = bool(checker()) if callable(checker) else False
        except Exception:  # noqa: BLE001 - cancellation probes fail open only for dispatch setup
            stopped = False
        if stopped:
            return TurnResult(text="本次电脑操作已取消。", status="cancelled", steps=[],
                              tool_calls=[], usage={}, elapsed_seconds=0.0,
                              turn_id="instant", error="cancelled")
        try:
            result = asyncio.run(pipeline.call(call))
        except Exception as exc:  # noqa: BLE001 - preserve honest failure
            result = ToolResult(call_id=call_id, name="computer_use", ok=False,
                                content=[], error=f"ERR_CUA_INSTANT: {type(exc).__name__}: {exc}", meta={})
        meta = result.meta.get("cua") if isinstance(result.meta, dict) else {}
        detail = str((meta or {}).get("result") or result.error or "")
        text = detail or ("已完成电脑操作。" if result.ok else "电脑操作未完成。")
        status = "done" if result.ok else "error"
        return TurnResult(text=text, status=status, steps=[],
                          tool_calls=[{"call_id": call_id, "name": "computer_use",
                                       "arguments": call.arguments}],
                          usage={}, elapsed_seconds=time.monotonic() - started,
                          turn_id="instant", error="" if result.ok else str(result.error or ""))
    if use_planner:
        planner = FreefallPlanner(
            llm,
            pipeline,
            session,
            workspace=str(workspace),
            task=str(user_text or ""),
            mode=cua_engine_mode(workspace, raw=(engine_mode or None)),
            max_steps=cua_max_steps(workspace),
            max_seconds=cua_max_seconds(workspace, raw=max_seconds),
            stream=cua_stream(workspace, raw=stream),
            timeout=180.0,
            max_tokens=4096,
            model=effective_model,
            cancel_event=cancel_event,
        )
        return run_planner_sync(planner, str(user_text or ""), model=effective_model)
    loop = AgentLoop(
        llm,
        pipeline,
        session,
        workspace=str(workspace),
        system_prompt=(CUA_SYSTEM_PROMPT if use_cua else DEFAULT_SYSTEM_PROMPT),
        # The CUA path gets a larger, configurable step budget; non-CUA
        # callers stay at the AgentLoop default of 8 steps.
        max_steps=cua_max_steps(workspace) if use_cua else 8,
        max_tokens=4096 if use_cua else 2048,
        timeout=180.0 if use_cua else 180.0,
        max_seconds=CUA_TURN_MAX_SECONDS if use_cua else 0.0,
    )
    return run_turn_sync(loop, user_text, model=str(model or ""))


def projected_answer(session: SessionLog, result) -> Tuple[str, str]:
    """Read the final answer bubble from the session projection (fallback to TurnResult)."""

    fallback_status = "done" if result.status == "done" else "error"
    try:
        bubbles = chat_bubbles(session.events())
    except Exception:  # noqa: BLE001 - projection failure must not lose the answer
        return str(result.text or ""), fallback_status
    last = None
    for bubble in reversed(bubbles):
        if bubble.get("role") == "assistant" and bubble.get("kind") == "message":
            last = bubble
            break
    if last is None or str(last.get("text") or "") != str(result.text or ""):
        return str(result.text or ""), fallback_status
    status = "done" if last.get("status") == "done" else "error"
    return str(last.get("text") or ""), status


def run_cua_turn(*, workspace: str | Path, session_id: str, provider: str,
                 user_text: str, model: str = "", cua_session_id: str = "",
                 approval_mode: str = "manual",
                 auto_apps: list[str] | tuple[str, ...] | None = None,
                 extra_pre_hooks: list | tuple | None = None,
                 extra_post_hooks: list | tuple | None = None,
                 approval_wrapper: Any = None,
                 engine: str = "", engine_mode: str = "",
                 stream: bool | None = None,
                 max_seconds: float | None = None,
                 planner_model: str = "",
                 cancel_event: Any = None) -> Dict[str, Any]:
    """Open the pre-created session and run one computer_use turn.

    The engine (planner or legacy AgentLoop) is selected from config/env as
    described in :func:`run_agent_turn`; the signature stays backward
    compatible for ``events/entry.py`` and the web chat loop.
    """

    ws = Path(workspace)
    session = SessionLog.open(ws, str(session_id))
    result = run_agent_turn(session, ws, str(provider or ""), str(user_text or "").strip(),
                            model=str(model or ""), cua=True,
                            cua_session_id=str(cua_session_id or ""),
                            approval_mode=str(approval_mode or "manual"),
                            auto_apps=list(auto_apps or ()),
                            extra_pre_hooks=extra_pre_hooks,
                            extra_post_hooks=extra_post_hooks,
                            approval_wrapper=approval_wrapper,
                            engine=engine, engine_mode=engine_mode, stream=stream,
                            max_seconds=max_seconds, planner_model=planner_model,
                             cancel_event=cancel_event)
    text, status = projected_answer(session, result)
    return {"text": str(text or ""), "status": status, "session_id": session.session_id}


__all__ = ["CUA_SYSTEM_PROMPT", "run_agent_turn", "projected_answer", "run_cua_turn"]
