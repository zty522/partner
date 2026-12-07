"""Interaction Events: three epistemically distinct reads and direct answer."""
from __future__ import annotations

from typing import Any
import json
import re
from pathlib import Path

from partner.event_fabric.catalog import EventDefinition
from ._llm import call_model, json_object


def _conditional_support_clause(request: str) -> bool:
    """Return true when learning/evolution is only a contingent project branch.

    A request such as ``推进项目并在机制失败时自进化`` still has one primary
    workstream: project research.  Treating the contingent recovery action as
    a second, unconditional objective sends the job directly to ``meta_cycle``
    and bypasses the evidence gate that is supposed to decide whether the
    branch may run.  This small lexical check is deliberately limited to
    explicit conditional markers; an unconditional request to both advance a
    project and improve Partner remains ``mixed``.
    """
    text = str(request or "")
    project_primary = "项目" in text and any(
        term in text for term in ("推进", "研究", "实验", "分析", "执行", "完成")
    )
    support = any(term in text for term in ("自进化", "主动学习", "学习"))
    conditional = any(term in text for term in (
        "如果", "若", "假如", "一旦", "必要时", "需要时", "不足时", "失败时",
        "出现问题时", "遇到问题时", "在机制失败时", "在知识不足时",
    ))
    return project_primary and support and conditional


def _recent_chat_lines(root, persona_hint: str = "", limit: int = 10) -> str:
    """Last N conversation turns (instance chat history first, then global),
    real content only.  Injected so intent / direct-answer understand the
    ongoing conversation instead of a single isolated message."""
    root = Path(str(root))
    candidates = []
    if persona_hint:
        candidates.append(root / "instances" / str(persona_hint) / "state" / "qq_chat_history.jsonl")
    candidates.append(root / "state" / "qq_chat_history.jsonl")
    candidates.append(root / "state" / "dialog_history.jsonl")
    rows: list[dict] = []
    for path in candidates:
        if not path.is_file():
            continue
        try:
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if persona_hint and str(row.get("source") or "") and str(row.get("source")) != "qq":
                        continue
                    rows.append(row)
        except OSError:
            continue
        if rows:
            break
    if not rows:
        return "(暂无聊天记录)"
    parts: list[str] = []
    for row in rows[-limit:]:
        role = str(row.get("role") or "user")
        content = str(row.get("content") or "").replace("\n", " ")[:300]
        if content:
            parts.append(f"[{str(row.get('timestamp') or '')[:19]}] {role}: {content}")
    return "\n".join(parts)


def _intent(ctx: Any, params: dict[str, Any], role: str) -> dict[str, Any]:
    request = str(params.get("request") or "").strip()
    upstream = params.get("upstream") if isinstance(params.get("upstream"), dict) else {}
    prior = params.get("prior") or [
        value.get("semantic_output", value) for value in upstream.values()
        if isinstance(value, dict)
    ]
    # (2026-10-19) 意图契约快路径：消息线程已用一次 flash 分类产出完整
    # intent_contract（route/goal/constraints/workstream_type/warm_reply）。
    # 合成阶段直接采用，不再重复三遍 LLM 审议（understand_1/2/3 曾是
    # 单轮最重的前置冗余，每遍 1.5-3.5 分钟）。只做路由/工作流类型规范化。
    if role == 'synthesize':
        contract = params.get('intent_contract')
        if isinstance(contract, dict) and str(contract.get('goal') or '').strip():
            value = {k: contract[k] for k in (
                'goal', 'constraints', 'success_criteria', 'evidence_requirements',
                'knowledge_gaps', 'route', 'workstream_type', 'dispatch_target',
                'warm_reply', 'payload', 'execution_constraints', 'report_policy',
                'reason', 'assumptions', 'project_hint') if k in contract}
            value.setdefault('goal', str(contract.get('goal') or request)[:500])
            value['route'] = 'project_iteration' if value.get('route') == 'project' else value.get('route')
            if value.get('route') not in ('direct_answer', 'project_iteration'):
                value['route'] = 'project_iteration'
            if value.get('workstream_type') not in (
                    'project_research', 'research_explain', 'active_learning',
                    'self_improvement', 'mixed'):
                value['workstream_type'] = 'project_research'
            value['intent_source'] = 'message_agent_contract'
            return {"ok": True, "status": "completed", "semantic_output": value,
                    "summary": str(value.get("goal") or value.get("reason") or "意图契约采用完成"),
                    "token_usage": {}, "model_output": "", "model_calls": 0,
                    "from_contract": True}

    from partner.runtime.status_context import runtime_status
    status_context = runtime_status(ctx, params)
    role_prompts = {
        "observe": (
            "忠实提取目标、明确约束、期望结果；不得扩张授权。"
            "必须区分用户明确要求与暂定方案：constraints 仅包含原文明示约束。"
            "自行选用的算法、阈值、候选数量写入 assumptions 并标为待验证，不得冒充用户要求。"
            "结构域范围、物种等事实没有文件或来源证据时保持 unknown，先安排证据检查，不得猜成事实。"
            "这是意图摘要，不是研究方案：每个数组最多4项，每项一句话，整个 JSON 不超过1500汉字。"
            "详细技术方案留给项目执行阶段，不要在此重复长篇论证。"
            "只输出 JSON，字段 assumptions,goal,constraints,success_criteria,evidence_requirements,"
              "knowledge_gaps,route,project_hint,reason。"
        ),
        "counter_read": (
            "攻击已有理解：找遗漏、相反解释、不可证伪目标和过度授权。"
            "问候语、专业术语和已有项目归属都不能单独决定是否执行工具。"
            "用户明确只问概念或不启动任务时不得扩张为实验；已有事实需查证的请求不能仅凭口头回答冒充完成。"
            "只输出 JSON，字段 assumptions,goal,constraints,success_criteria,evidence_requirements,"
              "knowledge_gaps,route,project_hint,reason。"
        ),
        "synthesize": (
            "综合原文和前两遍审议，形成最小、可证伪、可验证的最终契约。"
            "route 只能为 direct_answer 或 project_iteration：用户仅问概念、解释差别且无需读取当前外部材料时选 direct_answer；"
            "查询已有任务进展且下方已有运行器读取的真实记录时选 direct_answer，不为状态查询再开研究或取证迭代；缺失部分如实说尚不能确认。"
            "需要新的外部文件读取、检索、计算、修改或推进任务时选 project_iteration。"
            "【硬规则】只要用户消息中包含文件路径（如 /xxx/xxx、xxx.json、xxx.csv）、"
            "或明确提到读取/分析某个文件/数据集/项目下的数据，就必须选 project_iteration，不得判为 direct_answer。"
            "【硬规则】只要用户要求产出报告/分析结果/统计结果，即使是讲解类请求，也必须选 project_iteration——"
            "因为需要读取数据、计算、整理，不是纯概念问答。"
            "同时判断 workstream_type，只能是 project_research、research_explain、active_learning、self_improvement、mixed："
            "主要目标是推进用户项目（改代码、跑实验、改文件、落地产出）选 project_research；"
            "主要目标是总结已学内容、调研某方向/资料、向用户讲解说明、输出学习报告或改进建议（不修改任何项目代码/文件、以产出可消费的知识讲解为目标）选 research_explain；"
            "主要目标是阅读外部/本地资料并形成可消费新知识（不讲解、不总结已有内容）选 active_learning；"
            "主要目标是检查、修复或改进 Partner 自身代码/Event/Flow/消息/报告机制选 self_improvement；"
            "原始请求明确同时要求项目推进、主动学习和 Partner 自身改进时选 mixed。"
            "若主动学习或自进化只出现在‘知识不足时/机制失败时/必要时’等条件从句中，它只是项目 Flow 的候选旁支，"
            "workstream_type 必须仍选 project_research；后续由证据门判断是否触发，不能提前选 mixed。"
            "用户明确说“总结/讲解/调研/介绍一下/给我讲讲/说说/有什么收获/学到的内容/怎么改进/建议”时优先考虑 research_explain，"
            "除非用户同时明确要求修改代码或执行落地操作。"
            "【落地优先硬规则】凡请求中出现实施/落地/修改/改进（动手改）/验证效果/实际执行/把…做成/封装成脚本等"
            "明确落地意图，即使同时包含‘回顾笔记/总结/检查/调研’等字样，也一律选 project_research——"
            "回顾、总结只是手段，真正目标是动手落地并验证；不要把带落地动作的请求降级为纯讲解类 research_explain。"
            "以下均为典型 project_research（动手执行），不是 research_explain："
            "运行/执行测试或回归、修改或修复代码/bug、写脚本并运行、在仓库里跑命令、改文件并验证结果。"
            "只有当用户只要求讲解/介绍/科普/是什么意思/总结一下学到了什么，且不要求动手改任何东西时，才选 research_explain。"
            "派发目标 dispatch_target 必须从下列候选中选一个：\n"
            "  - direct_answer：直接答，不入队\n"
            "  - browser_video_learning：用户想学一条具体视频（payload.url 必填）\n"
            "  - xhs_authoring：用户想在小红书发布内容（payload.topic 必填，payload.media 可选）\n"
            "  - 已有 project_id：从下方当前 instance 项目列表中选一个\n"
            "payload 仅在 dispatch_target=browser_video_learning / xhs_authoring 时填写。"
            "warm_reply：1-2 句普通中文，告诉用户接下来要做什么；不要承诺未确定的结果；不要复读内部 ID、文件名、哈希。"
            "execution_constraints 只提取用户原文明示的运行边界：明确只运行一轮、一次或禁止后续迭代时写"
            "{\"max_rounds\":1}；明确指定轮数时写对应 max_rounds；未明示则写空对象。不得自行添加轮数。"
            "report_policy：用户明确不要报告或 PDF 时写 none；明确要求最终报告时写 final；其余写 milestone。"
            "report_policy=none 时，warm_reply 不得说生成报告或 PDF；JSON 验收产物应称为记录或文件。"
            "这是意图摘要，不是研究方案：每个数组最多4项，每项一句话，整个 JSON 不超过1500汉字。"
            "只输出 JSON，字段 assumptions,goal,constraints,success_criteria,evidence_requirements,"
              "knowledge_gaps,route,workstream_type,dispatch_target,warm_reply,payload,execution_constraints,report_policy,reason。"
        ),
    }
    prompt = (
        "你是 Partner 意图审议 Event。" + role_prompts[role]
        + '\n类型契约：route 必须是字符串枚举 "direct_answer" 或 "project_iteration"，不是计划、数组或步骤。'
        + "\n用户原文=" + json.dumps(request, ensure_ascii=False)
        + "\n用户随附的证据路径（内容须在执行中读取，不可仅凭文件名下结论）="
        + json.dumps(params.get("attachments") or [], ensure_ascii=False)[:4000]
        + "\n当前 instance 已有 project（供 dispatch_target 选择）="
        + json.dumps(params.get("available_projects") or [], ensure_ascii=False)[:4000]
        + "\n已有审议=" + json.dumps(prior, ensure_ascii=False)[:10000]
        + "\n运行器已读取的当前任务记录=" + json.dumps(status_context,ensure_ascii=False)[:10000]
        + "\n近期聊天记录（真实只读，供理解对话语境，不得当作已执行证据）="
        + json.dumps(_recent_chat_lines(getattr(ctx, "workspace", ""),
                                        str(params.get("persona_hint") or getattr(ctx, "instance_id", ""))),
                     ensure_ascii=False)[:6000]
        + "\n基准/候选/消融方法臂=" + json.dumps(params.get("method_arm") or "", ensure_ascii=False)
        + (("\n消融 drop=" + json.dumps((params.get("execution_constraints") or {}).get("ablation_drop") or "", ensure_ascii=False))
           if (params.get("method_arm") or "").startswith("ablation") else "")
        + "\n方法臂语义：candidate 用 GEPA 候选 + DGM 谱系 + ACE 记忆消费；"
          "\nbaseline 走最简单可控路径；no_change 禁止任何代码改动；"
          "\nreflection-only 允许 prompt 改写但不允许 skill/flow 改写；"
          "\nexternal-only 强制外部学习优先；joint 三者并用且交叉验证。"
    )
    raw, usage = call_model(ctx, purpose=f"intent_{role}", prompt=prompt)
    value = json_object(raw)
    if value.get("route") == "project":
        value["route"] = "project_iteration"
    calls = 1
    if role == 'synthesize' and value.get('route') not in ('direct_answer', 'project_iteration'):
        original_raw = raw
        raw, retry_usage = call_model(ctx, purpose=f"intent_{role}", prompt=prompt
            + '\n你上次输出违反 route 类型契约。请重新输出完整契约；仅修正结构，不扩张原始授权。'
            + '\n错误输出=' + original_raw[:12000])
        usage = {k: usage.get(k, 0) + retry_usage.get(k, 0)
                 for k in set(usage) | set(retry_usage)
                 if isinstance(usage.get(k, 0), (int, float)) and isinstance(retry_usage.get(k, 0), (int, float))}
        value = json_object(raw)
        if value.get("route") == "project":
            value["route"] = "project_iteration"
        calls += 1
        if value.get('route') not in ('direct_answer', 'project_iteration'):
            raise ValueError('intent synthesize route remains invalid after one schema repair')
    if role == 'synthesize' and value.get('route') == 'project_iteration':
        allowed = {'project_research', 'research_explain', 'active_learning',
                   'self_improvement', 'mixed'}
        if value.get('workstream_type') not in allowed:
            value['workstream_type'] = 'project_research'
            value['workstream_type_repaired'] = True
        elif (value.get('workstream_type') != 'project_research'
              and _conditional_support_clause(request)):
            value['workstream_type'] = 'project_research'
            value['conditional_support_branch'] = True
            value['workstream_type_repaired'] = True
    return {"ok": True, "status": "completed", "semantic_output": value,
            "summary": str(value.get("goal") or value.get("reason") or "意图审议完成"),
            "token_usage": usage, "model_output": raw, "model_calls": calls}


def intent_observe(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _intent(ctx, params, "observe")


def intent_counter_read(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _intent(ctx, params, "counter_read")


def intent_synthesize(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _intent(ctx, params, "synthesize")


def direct_answer(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.runtime.status_context import runtime_status
    status_context = runtime_status(ctx, params)
    request = str(params.get("request") or "")
    execution_intent = bool(re.search(
        r"调研|文献|论文|讲解|分析|看看|查看|了解|改进|修复|运行|执行|扫描|检查|总结|报告|学习|研究|阅读",
        request, re.I | re.S))
    raw, usage = call_model(ctx, purpose="direct_answer", prompt=(
        "直接回答用户问题。先根据整句语义判断问题的主语、谓语和比较对象，不能因局部词语改答另一个专业问题。"
        "只回答原命题，不擅自换成更强命题：数值按某公式计算，不等于该数值随时间守恒；记录分段数量，不等于知道它按场景还是固定时长切分。"
        "未知的切分方式、采样规则、排名方向和参与原子范围必须保留未知，不自行补成事实。"
        "不为显得专业而增加未经核实的反例、算法身份或必要/充分条件；短问答先清楚回答，再给一句成立的理由。"
        "用两三句普通中文回答，不展开数学证明或额外举例。"
        "回答任务进展时控制在180字以内，优先说具体内容、意义与尚未完成的环节，不报内部编号、文件名、哈希和处理日志；需要纠正上次答复就直接说明更正后的事实。"
        "不得声称自己进行了新实验；可以依据下方运行器真实记录回答进展，计划不等于完成，未知不猜。表达自然、清楚、简洁。"
        "\n【禁止事项（必须遵守）】"
        "1) 禁止把历史任务（其他 job/其他实例/历史对话）的执行记录当作本次任务的结论或证据；"
        "历史记录只允许用来参考或解释，不得作为本次请求的最终答案，更不得据此回答\"做不了\"。"
        "2) 历史任务记录中标注 is_current_job=false 的全部是参考信息；只有标注 is_current_job=true 的才是本次任务已完成的证据。"
        "3) 若本次请求包含执行型意图（调研/文献/讲解/分析/查看/改进/修复/运行/学习等），"
        "本条回答只能说明已收到并将真实执行，可简述计划与预计产出；不得在未真实执行前给出最终结论、结论性数字或\"无法完成\"的判定。"
        "4) 若确实没有本次任务自身的执行证据，明确说\"尚未执行，将开始执行\"，而不是引用旧任务搪塞。\n"
        "对话项目（仅供术语消歧，不代表已执行或已验证）：" + str(params.get('project_id') or '') + "\n用户原文："
        + request
        + "\n运行器已读取的真实任务记录=" + json.dumps(status_context,ensure_ascii=False)[:16000]
        + "\n近期聊天记录（真实只读，供理解对话语境，不得当作已执行证据）="
        + json.dumps(_recent_chat_lines(getattr(ctx, "workspace", ""),
                                        str(params.get("persona_hint") or getattr(ctx, "instance_id", ""))),
                     ensure_ascii=False)[:6000]
    ))
    return {"ok": True, "status": "completed", "answer": raw,
            "summary": raw[:500], "token_usage": usage,
            "semantic_output":{"runtime_status":status_context}}


def project_init(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Initialise a brand-new project from a user-described direction.

    Triggered when ``interaction.intent_synthesize`` produced a contract
    whose ``project_hint`` looks like a fresh project name (no existing
    project matches).  We call into ``project_registry.register_project``
    and ``governance.project_scaffold.scaffold_project`` so the new
    project lands on disk with a real brief and an empty
    ``external_artifacts/`` tree before the next ``project.job_dispatch``
    runs.  No LLM call — the intent contract already contains the goal.

    Parameters:
      params["request"]              — raw user text (for diagnostic only)
      params["intent_contract"]      — dict from upstream intent_synthesize
      params["project_id_hint"]      — optional override; else we
                                        normalize from intent_contract.project_hint
      params["goal"]                 — optional override; else intent_contract.goal
      params["instance_id"]          — which instance is hosting the project
      params["workspace"]            — workspace root path
    """
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    synthesized = (params.get("flow_outputs") or {}).get("understand_3", {}).get("semantic_output", {})
    if isinstance(synthesized, dict):
        contract = {**contract, **synthesized}
    project_hint = (params.get("project_id_hint")
                    or contract.get("explicit_project_id")
                    or contract.get("project_hint")
                    or contract.get("goal")
                    or params.get("request")
                    or "")
    raw = str(project_hint).strip().split()[0] if project_hint else ""
    if not raw:
        # Truly empty input — fail-closed so callers know they forgot
        # to provide a hint.
        return {"ok": False, "status": "failed",
                "error": "project_init: empty project_id after normalisation"}
    import re as _re
    # Normalise: lowercase ASCII tokens joined by "_" + keep CJK chars.
    # filesystem on WSL/NTFS supports UTF-8 so CJK is fine as long as
    # we strip whitespace and path separators.
    ascii_parts = _re.findall(r"[A-Za-z0-9]+", raw)
    cjk_chars = _re.findall(r"[\u4e00-\u9fff]", raw)
    if ascii_parts:
        project_id = "_".join(ascii_parts).lower()[:48].rstrip("_") or "new_project"
    elif cjk_chars:
        project_id = ("".join(cjk_chars)[:16]) or "new_project"
    else:
        project_id = "new_project"
    # Strip any leftover path separators defensively
    project_id = project_id.replace("/", "_").replace("\\", "_")
    if not project_id:
        return {"ok": False, "status": "failed",
                "error": "project_init: empty project_id after normalisation"}
    goal = (params.get("goal") or contract.get("goal")
            or contract.get("desired_outcome") or params.get("request") or "")
    workspace = str(getattr(ctx, "workspace", "") or params.get("workspace") or "")
    instance_id = str(getattr(ctx, "intake_instance_id", "") or params.get("origin_instance")
                      or getattr(ctx, "instance_id", "") or params.get("instance_id") or "")
    if not workspace:
        return {"ok": False, "status": "failed",
                "error": "project_init: workspace missing in ctx/params"}
    # Order matters.  register_project internally calls _summarize_project
    # which calls project_dir(...).mkdir() — so if we register first the
    # scaffold step will see the directory as already-existing and skip the
    # brief write.  Scaffold first (creates dir + brief), then register
    # (the registry row then finds the brief and summarises it).
    scaffold_summary: dict[str, Any] = {}
    try:
        from partner.governance.project_scaffold import scaffold_project
        scaffold_summary = scaffold_project(workspace, instance_id, project_id, goal) or {}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"scaffold_project: {type(exc).__name__}: {exc}"}
    # Now the brief tree is real; register so the project shows up in the
    # global project registry.
    reg_row: dict[str, Any] = {}
    try:
        from partner.projects.project_registry import register_project
        from pathlib import Path
        registry_workspace = Path(workspace).expanduser().resolve()
        if registry_workspace.parent.name == 'instances':
            registry_workspace = registry_workspace.parent.parent
        if instance_id and _re.fullmatch(r'[A-Za-z0-9_-]+', instance_id):
            registry_workspace = registry_workspace / 'instances' / instance_id
        reg_row = register_project(str(registry_workspace), project_id,
                                   status="active",
                                   reason="auto-created by interaction.project_init",
                                   make_public=True) or {}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"register_project: {type(exc).__name__}: {exc}"}
    # 3. Write a minimal intent contract for the new project.
    contract_path = ""
    try:
        from pathlib import Path as _Path
        if workspace:
            base = _Path(workspace).expanduser().resolve()
            if base.parent.name == "instances":
                base = base.parent.parent
            share = base / "share" / "projects" / project_id
            # share must already exist thanks to scaffold_project; mkdir is
            # only a safety net for the edge case where scaffold was skipped
            # because the registry row already existed but the dir was deleted.
            share.mkdir(parents=True, exist_ok=True)
            contract_path = str(share / "project_contract.json")
            payload = {
                "project_name": project_id,
                "current_goal": str(goal)[:600],
                "current_mainline": "fresh project; first Job pending",
                "allowed_scope": list(contract.get("explicit_constraints") or contract.get("constraints") or [])[:8],
                "forbidden_scope": [],
                "source_roots": [],
                "completion_criteria": list(contract.get("success_criteria") or [])[:8],
                "updated_at": _now_iso(),
                "origin": "interaction.project_init",
            }
            import json as _json
            tmp = contract_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(_json.dumps(payload, ensure_ascii=False, indent=2))
            import os as _os
            _os.replace(tmp, contract_path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"project_contract: {type(exc).__name__}: {exc}"}
    # "created_new" means: this call materially created the brief tree on
    # disk.  scaffold_project reports skipped_existing=True when the project
    # root was already there (the registry path may pre-create it via
    # ``_summarize_project``'s project_dir call, but that does not write
    # a brief).
    brief_path = ""
    try:
        from pathlib import Path as _Path
        base = _Path(workspace).expanduser().resolve()
        if base.parent.name == "instances":
            base = base.parent.parent
        brief_path = str(base / "share" / "projects" / project_id / "project_brief.md")
    except Exception:
        pass
    brief_existed_before = bool(scaffold_summary.get("created") and
                                 "project_brief.md" in (scaffold_summary.get("created") or []))
    semantic = {
        "project_id": project_id,
        "goal": str(goal)[:240],
        "registry_row": reg_row,
        "scaffold": scaffold_summary,
        "contract_path": contract_path,
        "created_new": brief_existed_before,
    }
    import hashlib
    from pathlib import Path
    evidence = []
    for filename in (brief_path, contract_path):
        path = Path(filename)
        if not path.is_file() or not path.stat().st_size:
            return {'ok':False, 'status':'failed', 'error':'project artifact missing or empty after write', 'path':filename}
        data = path.read_bytes()
        evidence.append({'path':str(path), 'bytes':len(data),
                         'sha256':hashlib.sha256(data).hexdigest(),
                         'excerpt':data.decode('utf-8')[:1800]})
    semantic['artifact_readback'] = evidence
    return {"ok": True, "status": "completed",
            "project_id": project_id,
            "evidence_refs": [brief_path, contract_path],
            "semantic_output": semantic,
            "summary": (f"新项目已注册 {project_id}（brief={bool(scaffold_summary.get('created'))}）"
                        if semantic["created_new"]
                        else f"项目 {project_id} 已存在，沿用现有 brief")}


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).astimezone().isoformat()




DEFINITIONS = [
    EventDefinition("interaction.intent_observe", "interaction", "第一遍忠实理解用户意图", intent_observe, execution_method="llm"),
    EventDefinition("interaction.intent_counter_read", "interaction", "第二遍反向审查意图理解", intent_counter_read, execution_method="llm"),
    EventDefinition("interaction.intent_synthesize", "interaction", "第三遍形成可证伪意图契约", intent_synthesize, execution_method="llm"),
    EventDefinition("interaction.direct_answer", "interaction", "无需工具的简单问题直接回答", direct_answer, execution_method="llm"),
    EventDefinition("interaction.project_init", "interaction", "从用户描述创建新项目并写入 brief/contract", project_init),
]
