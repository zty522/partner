"""Project-line Events: one falsifiable business step at a time."""
from __future__ import annotations

from pathlib import Path
from typing import Any
import hashlib
import json
import os
import re

from partner.event_fabric.catalog import EventDefinition
from partner.governance.project_cognition import build_project_cognition_context
from partner.events._llm import call_model, json_object, event_facts
def _file_sha256(handle) -> str:
    """SHA-256 of an open binary stream; hashlib.file_digest is 3.11+."""
    if hasattr(hashlib, "file_digest"):
        return hashlib.file_digest(handle, "sha256").hexdigest()
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(65536), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _workspace(ctx: Any) -> str:
    return str(getattr(ctx, "workspace", "") or "")


def _fresh_first_round(params: dict[str, Any]) -> bool:
    contract = params.get('intent_contract') if isinstance(params.get('intent_contract'), dict) else {}
    try:
        round_number = int(contract.get('round_number') or 0)
    except (TypeError, ValueError):
        round_number = 0
    original = str(contract.get('original_request') or params.get('request') or '')
    return round_number == 1 and bool(re.search(
        r'(?:第一轮|第\s*1\s*轮|first\s+round).{0,100}(?:生成|建立|创建|只允许|generate|create|establish)',
        original, re.I | re.S))


def state_inspect(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    project_id = str(params.get("project_id") or "")
    value = build_project_cognition_context(
        _workspace(ctx), project_id, project_steps=int(params.get("project_steps") or 0),
        max_chars=int(params.get("max_chars") or 60000),
    )
    # Discover context beside user-specified inputs. Project IDs can be
    # newly classified; that must not hide the actual scientific project.
    request = str(params.get('request') or '')
    local = []
    for raw in re.findall(r'/[^\s\"<>，。]+\.(?:pdb|cif|csv|json|sdf)', request):
        source = Path(raw)
        if not source.is_file(): continue
        root = source.parent
        for parent in list(source.parents)[:4]:
            if (parent/'data').is_dir() and parent.name not in ('work','mnt'):
                root = parent
                break
        listing = []
        excerpts = []
        for entry in sorted(root.iterdir()):
            listing.append(entry.name + ('/' if entry.is_dir() else ''))
            if entry.is_file() and entry.suffix == '.md' and len(excerpts)<4:
                excerpts.append({'path':str(entry), 'text':entry.read_text(errors='replace')[:3000]})
            if entry.is_dir() and entry.name in ('data','analysis','results','docs'):
                listing.extend(str(x.relative_to(root)) + ('/' if x.is_dir() else '') for x in list(entry.iterdir())[:25])
        local.append({'input':str(source), 'project_root':str(root), 'entries':listing[:100], 'documents':excerpts})
    attached = []
    for attachment in params.get('attachments') or []:
        raw = attachment.get('path') if isinstance(attachment, dict) else attachment
        source = Path(str(raw or ''))
        if source.is_file():
            row = {'path': str(source), 'bytes': source.stat().st_size}
            if source.suffix.lower() in ('.json', '.csv', '.txt', '.md'):
                row['excerpt'] = source.read_text(errors='replace')[:5000]
            attached.append(row)
    from partner.runtime.execution_context import recent_execution_context
    recent = recent_execution_context(_workspace(ctx), project_id, str(getattr(ctx, 'job_id', '')))
    from partner.runtime.execution_context import verified_project_artifacts
    from partner.runtime.action_execution import write_json
    fresh_first = _fresh_first_round(params)
    artifacts = ([] if fresh_first else
        verified_project_artifacts(_workspace(ctx),project_id,str(getattr(ctx,'job_id','')),
                                   [r['input'] for r in local]))
    index=Path(getattr(ctx,'working_dir',Path(_workspace(ctx))/'state/event_runtime/work'/str(getattr(ctx,'job_id','inspect'))))/'verified_project_artifacts.json'
    write_json(index,{'project_id':project_id,'artifacts':artifacts})
    value['verified_artifact_index']={'path':str(index),'count':len(artifacts),'recent':artifacts[:16],
        'historical_execution_inputs_suppressed':fresh_first}
    # (2026-10-26 问题84)：项目根必须优先使用真实路径——plan 冻结动作声明的
    # work_dir、request 里提取的本地路径、user_sources 目录。此前无条件使用
    # canonical（share/projects/<project_id> 骨架），execute 扫到空壳目录只能
    # 判 blocked_no_input_data（84e 实证：E:/work/projects/age_prediction 有真实
    # 数据，却被带进 share/projects/age_prediction 空目录扫描，内部/外部 MAE/RMSE
    # 全部为 null）。canonical 只作兜底（真实路径不存在时）。
    _candidate_roots = []
    _selected = params.get('selected') if isinstance(params.get('selected'), dict) else {}
    _sel_params = _selected.get('parameters') if isinstance(_selected.get('parameters'), dict) else {}
    # (2026-10-26 问题84b)：inspect 常在 plan 之前运行（拿不到 selected.work_dir），
    # 必须直接从 request 原文提取盘符路径（E:/work/... / /mnt/e/...）。84f 实证：
    # request 含 "E:/work/projects/age_prediction" 但原正则只捕 Unix 后缀文件路径，
    # 候选为空 → fallback 空壳 canonical → execute 又 blocked。
    _req_paths = []
    for _m in re.finditer(r'[A-Za-z]:[\\/][A-Za-z0-9._-]+(?:[\\/][A-Za-z0-9._-]+)*|/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*', request):
        _p = _m.group(0).rstrip('/\\.,;:)')
        if _p and _p not in _req_paths:
            _req_paths.append(_p)

    def _map_host(_p_: str) -> str:
        # Windows 盘符路径（E:/...）在 WSL 侧映射为 /mnt/e/... 才能探测存在
        _mm = re.match(r'^([A-Za-z]):[\\/](.+)$', _p_)
        return '/mnt/' + _mm.group(1).lower() + '/' + _mm.group(2) if _mm else _p_

    for _cand in ([str(_sel_params.get('work_dir') or '')]
                  + _req_paths
                  + [str(x.get('project_root') or '') for x in local if isinstance(x, dict)]
                  + [str(x.get('input') or '') for x in local if isinstance(x, dict)]
                  + [str(x) for x in params.get('user_sources') or [] if isinstance(x, str)]
                  + [str((x.get('url') or x.get('target') or '')) for x in params.get('user_sources') or [] if isinstance(x, dict)]):
        _cand = str(_cand or '').strip()
        if not _cand or '*' in _cand:
            continue
        _cand = _map_host(_cand)
        try:
            _cp = Path(_cand).resolve()
        except OSError:
            continue
        if _cp.is_dir() and str(_cp) not in {str(x) for x in _candidate_roots}:
            _candidate_roots.append(_cp)
    _real_root = None
    for _rr in _candidate_roots:
        # 目录里确有数据/结果/分析/文档内容才算真实项目根；空壳骨架跳过
        _content = [p for p in sorted(_rr.glob('*'))[:60]]
        _has_real = any((_rr / d).is_dir() for d in ('data', 'results', 'analysis', 'docs', 'src'))
        _has_files = any(p.is_file() for p in _content)
        if _has_real or _has_files:
            _real_root = _rr
            break
    canonical_project_root = Path(_workspace(ctx)) / 'share' / 'projects' / project_id
    if _real_root is not None:
        value['project_root'] = str(_real_root)
        value['project_root_index'] = [
            str(path.relative_to(_real_root))
            for path in sorted(_real_root.glob('*'))[:40]
        ]
        value['project_root_source'] = 'declared_work_dir_or_request_path'
    elif canonical_project_root.is_dir():
        # (2026-10-26 问题84b)：canonical 只是空壳骨架（无任何文件）时不是有效项目根，
        # 不注入 project_root，避免 execute 被带进空目录扫描 → blocked。
        _canon_has_file = any(p.is_file() for p in canonical_project_root.rglob('*'))
        if not _canon_has_file:
            value['project_root'] = ''
            value['project_root_source'] = 'canonical_empty_skeleton'
        else:
            value['project_root'] = str(canonical_project_root)
            value['project_root_index'] = [
                str(path.relative_to(canonical_project_root))
                for path in sorted(canonical_project_root.glob('*'))[:40]
            ]
            value['project_root_source'] = 'canonical_fallback'
    root_id=str(params.get('root_event_id') or '')
    if re.fullmatch(r'evt_[a-f0-9]+',root_id):
        feedback=Path(_workspace(ctx))/'state/application/request_context'/f'{root_id}.json'
        if feedback.is_file():
            value['operator_feedback']=json.loads(feedback.read_text())
    value = {'recent_execution':recent, 'attached_evidence':attached, 'local_input_context':local, **value}
    return {"ok": True, "status": "completed", "semantic_output": value,
            "summary": f"已重建 {project_id} 的项目状态与证据上下文"}


def _execution_facts_block(params: dict[str, Any]) -> str:
    """收尾决策节点的硬事实注入：本轮 execute/verify 的真实产物。

    event_facts 的 max_chars/逐节点 4000 截断会让 execute 的 files 列表与
    统计结论落在截断边界外，导致 reflect/continuation 误判"本轮未产生
    文件"→ 误触续轮 → PDF 永不生成（SPEED_6 实证 2026-10-28）。
    本块在 event_facts 之外单独注入，硬性给足产物信息。
    """
    outputs = params.get('flow_outputs') if isinstance(params.get('flow_outputs'), dict) else {}
    ex = outputs.get('execute') or {}
    ex_sem = ex.get('semantic_output') if isinstance(ex.get('semantic_output'), dict) else {}
    files = ex_sem.get('files') or ex_sem.get('artifact_paths') or []
    summary = str(ex_sem.get('summary') or ex_sem.get('outcome') or '')
    err = str(ex.get('error') or '')
    verify = outputs.get('verify') or {}
    v_sem = verify.get('semantic_output') if isinstance(verify.get('semantic_output'), dict) else {}
    v_text = str(v_sem.get('verdict') or v_sem.get('conclusion') or v_sem.get('summary')
                 or verify.get('summary') or '')
    lines = []
    lines.append('【本轮 execute/verify 真实产物（文件系统与执行回执，必须据此判断，禁止声称"本轮未产生文件/未执行检验"）】')
    if files:
        lines.append('产物文件清单:')
        for p in list(files)[:14]:
            lines.append(f'- {p}')
    if summary:
        lines.append('执行结果摘要:')
        lines.append(summary[:2500])
    if err:
        lines.append(f'execute 错误: {err[:300]}')
    if v_text:
        lines.append(f'verify 结论: {v_text[:600]}')
    if not files and not summary:
        lines.append('（未检测到 execute 产物——若 execute 节点已完成，请以 event_facts 中的 execute 状态为准）')
    return '\n'.join(lines)


def _lookahead_expected_block(params: dict[str, Any]) -> str:
    """前瞻规划（步骤2 lookahead）：执行前 plan/design 的显式预期。

    plan（round_plan/design）已输出假设、预期观察、反证条件、验证方式。
    把它们原样注入 reflect 的 prompt，要求"执行后对照"——这是预测 vs
    实际失配信号的来源，也是自进化（步骤4）的输入。
    """
    outputs = params.get('flow_outputs') if isinstance(params.get('flow_outputs'), dict) else {}
    parts: list[str] = []
    for node in ("design", "round_plan", "plan"):
        sem = (outputs.get(node) or {}).get('semantic_output')
        if not isinstance(sem, dict):
            continue
        hyps = sem.get('hypotheses') or []
        if isinstance(hyps, list):
            for h in hyps[:4]:
                if not isinstance(h, dict):
                    continue
                hid = str(h.get('id') or '?')
                claim = str(h.get('claim') or '')[:200]
                action = str(h.get('action') or '')[:150]
                expect = str(h.get('expected_observation') or h.get('expected_effect') or '')[:250]
                disproof = str(h.get('disproof') or '')[:150]
                evid = str(h.get('required_evidence') or '')[:120]
                parts.append(f"- 假设[{hid}] {claim}；动作：{action}；预期观察：{expect}；"
                             f"反证条件：{disproof}；所需证据：{evid}")
        # 叶子任务级别的 done_when / expected_observation
        tasks = sem.get('tasks') or sem.get('leaves') or []
        if isinstance(tasks, list):
            for t in tasks[:6]:
                if not isinstance(t, dict):
                    continue
                name = str(t.get('id') or t.get('name') or '?')
                done = str(t.get('done_when') or '')[:180]
                expect = str(t.get('expected_observation') or '')[:180]
                if done or expect:
                    parts.append(f"- 任务[{name}] 完成条件：{done}；预期观察：{expect}")
        # A1-MPPI（2026-11-04 A1 补位）：plan-level 多候选加权前瞻——轨迹先验
        # 生成候选+权重（与 A2 置信过滤互补），注入对照基准并落盘可审计记录。
        try:
            from partner.evolution.mppi_planner import plan_lookahead
            _ws_a1 = (params.get('workspace') or '')
            if not _ws_a1:
                import os as _os
                _ws_a1 = _os.environ.get('PARTNER_WORKSPACE', '')
            _a1 = plan_lookahead(_ws_a1, project_id=str(sem.get('project_id') or ''),
                                 goal=str(sem.get('goal') or sem.get('objective') or '')[:300])
            _wmap = _a1.get('weights') or {}
            for _c in (_a1.get('candidates') or [])[:3]:
                _cid = str(_c.get('id') or '?')
                parts.append(f"- 候选[{_cid}] 动作：{str(_c.get('action') or '')[:120]}；"
                             f"预期观察：{str(_c.get('expected_observation') or '')[:120]}；"
                             f"成功概率：{round(float(_wmap.get(_cid) or 0), 3)}")
            parts.append("- MPPI 加权选择：chosen={}，权重={}".format(
                _a1.get('selected_id'),
                json.dumps({k: round(v, 3) for k, v in _wmap.items()}, ensure_ascii=False)[:180]))
        except Exception:
            pass
        # A1（2026-10-31 P2-A1）：候选方案加权前瞻——把 plan 的 candidates
        # （含各自预期观察/成功概率）与 weighted_choice 一并纳入对照基准，
        # reflect 逐条对照真实结果，失配候选进入 prediction_vs_actual。
        cands = sem.get('candidates') or []
        if isinstance(cands, list):
            for c in cands[:3]:
                if not isinstance(c, dict):
                    continue
                cid = str(c.get('id') or '?')
                act = str(c.get('action') or c.get('description') or '')[:150]
                expect = str(c.get('expected_observation') or '')[:200]
                lik = str(c.get('success_likelihood') or '')
                if act or expect:
                    parts.append(f"- 候选[{cid}] 动作：{act}；预期观察：{expect}"
                                 + (f"；成功概率：{lik}" if lik else ""))
        # A2（2026-11-01 P2-A2，WorldEvolver Selective Foresight）：候选前瞻
        # 进入对照基准前先做置信过滤——低置信/无证据支持的预测不注入推理
        # 上下文（不可靠前瞻会被误用或劣化下游决策），过滤数显式披露。
        from partner.evolution.foresight_filter import summarize as ff_summarize
        _ff = ff_summarize(cands, 0.7)
        if _ff:
            parts.append(_ff)
        wc = sem.get('weighted_choice')
        if isinstance(wc, dict):
            chosen = str(wc.get('chosen_id') or '')
            weights = wc.get('weights') if isinstance(wc.get('weights'), dict) else {}
            if chosen:
                parts.append(f"- 加权选择：chosen={chosen}，权重={json.dumps(weights, ensure_ascii=False)[:200]}")
    if not parts:
        return ""
    return ("【执行前的规划预期（lookahead 对照基准，来自本轮 design/plan，必须逐条与真实结果对照）】\n"
            + "\n".join(parts[:12]))


def _deliberate(ctx: Any, params: dict[str, Any], purpose: str, instruction: str) -> dict[str, Any]:
    focus = ""
    upstream = params.get("upstream") if isinstance(params.get("upstream"), dict) else {}
    pre = (upstream.get("pre_iteration_reflect") or {}).get("semantic_output") or {}
    raw_focus = str(pre.get("improvement_focus") or "").strip()
    if raw_focus:
        focus = ("\n【上一轮自反思改进提示（来自 INSTANCE 历史 PROJECT_ITERATION 轮次 + 自进化修改 + message_critic 拒收记录，必须遵守）】\n"
                 + raw_focus + "\n")
    recalled=((params.get('flow_outputs') or {}).get('recall') or {}).get('semantic_output') or {}
    import hashlib as _hl
    def _synth_rid(r):
        rid = r.get('record_id')
        if rid:
            return rid
        content = r.get('content') if isinstance(r.get('content'), (str, dict)) else str(r.get('content') or '')
        if isinstance(content, dict):
            content = json.dumps(content, ensure_ascii=False, sort_keys=True)
        mat = (str(r.get('recorded_at') or ''), str(r.get('project_id') or ''), str(content))
        return 'mem:' + _hl.sha1('|'.join(mat).encode('utf-8')).hexdigest()[:16]
    avail = []
    known = set()
    for k in ('lessons','active_habits','preferences'):
        for r in recalled.get(k,[]) or []:
            if not isinstance(r, dict):
                continue
            if not r:
                continue
            rid = _synth_rid(r)
            known.add(rid)
            content = r.get('content')
            # Lessons carry their full content (up to 480 chars) so the
            # LLM prompt actually sees the lesson text, not just a hint.
            limit = 480 if k == 'lessons' else 160
            cs = (str(content)[:limit] if not isinstance(content, dict)
                  else json.dumps(content, ensure_ascii=False)[:limit])
            avail.append({'kind': k, 'rid': rid,
                          'status': r.get('status', ''),
                          'snippet': cs})
    from partner.memory import EventMemory
    avail_json = json.dumps(avail[:12], ensure_ascii=False)
    # Sprint 37 (第四步纠偏): inject the project brief's falsified routes /
    # next minimum action / forbidden directions so the planner treats them as
    # hard constraints.  Without this, plan/continuation repeatedly re-propose
    # actions the project itself has already proven ineffective (e.g. re-sorting
    # by QED/SA in molecular_generation).
    guardrails = ""
    try:
        from partner.governance.project_cognition import load_project_brief_guardrails
        guardrails = load_project_brief_guardrails(
            getattr(ctx, "workspace", None) or "",
            str(params.get("project_id") or ""))
    except Exception:
        guardrails = ""
    if guardrails:
        guardrails = "\n" + guardrails + "\n"
    raw, usage = call_model(ctx, purpose=purpose, prompt=(
        "【先理解，再规划】开始前先完整阅读下方上下文：用户目标与约束（原始目标）、上一轮实际做了什么与结果（已执行与证据）、"
        "已确认的缺口与禁止项（guardrails）、可引用的长期笔记（记忆）。理解清楚后，才按指令规划本轮最小可执行的单一动作；"
        "规划必须直接服务原始目标，不重复已否证动作，不为耗时间空转。\n"
        + "事实=" + event_facts(params, max_chars=int(params.get("max_chars") or 8000))
        + "\n\n【规划指令】" + focus + guardrails + instruction
        + f"\n可引用的真实记忆(最多24条,kind+rid+snippet): {avail_json}. 使用记忆时输出memory_usage列表,每项含record_id(必须是上述rid之一)、effect、status(applied/rejected);没使用则空列表.不能声称读取未提供的记忆."
        + "\n简洁回答，每个字段一两句话，完整 JSON 不超过 800 汉字，不复述输入全文。只输出 JSON；不得把生成报告、发送消息或重复旧结果算作项目推进。\n"
    ))
    value = json_object(raw)
    usage_rows = value.get('memory_usage') or []
    if not isinstance(usage_rows, list):
        usage_rows = []
    invalid_usage = 0
    for usage_row in usage_rows:
        if not isinstance(usage_row, dict):
            continue
        # An LLM hallucinated record_id must not crash the Event: skip the
        # invalid row (so it is never recorded as referenced) and keep going.
        # A single bad row is a prompt-compliance slip, not a run failure.
        if usage_row.get('record_id') not in known or usage_row.get('status') not in ('applied','rejected'):
            invalid_usage += 1
            continue
        EventMemory(ctx.workspace).record_usage(event_id=params.get('event_id',params.get('node_id','')),
            flow_id=params.get('flow_id',''),memory_ids=[usage_row['record_id']],
            effect={'model_reported_effect':usage_row.get('effect'), 'verification':'await downstream outcome'},status='referenced')
    if invalid_usage:
        value['memory_usage_dropped_invalid'] = invalid_usage
    summary = (value.get("reason") or value.get("hypothesis") or value.get("lesson")
               or value.get("next_question") or purpose.replace("_", " "))
    return {"ok": True, "status": "completed", "semantic_output": value,
            "summary": str(summary),
            "token_usage": usage, "model_output": raw}



def plan_propose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Single-step plan + event flow propose: 合并 hypothesis/critic/select.

    LLM 直接产出：本轮要执行的 event 是什么、参数是什么、为什么选它、
    怎么证伪、回滚方案。集成 proposer + attacker + selector 三视角于一次 LLM 调用。
    """
    _precomputed = (params.get("intent_contract") or {}).get("precomputed_plan")
    _steps = ([str(step).strip() for step in _precomputed if str(step).strip()]
              if isinstance(_precomputed, list) else [])
    if _steps:
        # The web entry decision already produced the plan in its single model
        # call; do not ask the model again (see partner/runtime/entry_decision.py).
        _action = "；".join(_steps)[:2000]
        _selected = {
            "id": "entry_decision_plan",
            "candidate_id": "entry_decision_plan",
            "event_type": "project.agent_action",
            "description": "；".join(_steps)[:500],
            "parameters": {"action": _action, "plan_steps": _steps,
                           "round_number": 1},
            "reason": "plan authored once by the web entry decision (single LLM call per turn)",
            "expected_observation": "",
            "success_criteria": _steps,
            "evidence_contract": {"requires_new_business_evidence": True},
            "rollback": "remove only artifacts created by this bounded action",
            "goal_gaps": _steps,
            "proposed_by": "entry_decision",
        }
        return {
            "ok": True,
            "status": "completed",
            "semantic_output": {
                "candidates": [],
                "weighted_choice": {},
                "selected": _selected,
                "plan_source": "entry_decision",
            },
            "summary": _selected["description"],
            "token_usage": {"model_calls": 0},
            "model_output": "",
        }
    _a1_ref = ""
    try:
        from partner.evolution.mppi_planner import prior_hint
        _a1_ref = prior_hint(_workspace(ctx),
                             project_id=str(params.get('project_id') or ''),
                             goal=str((params.get('intent_contract') or {}).get('goal') or '')[:200])
    except Exception:
        pass
    output = _deliberate(ctx, params, "project_plan_propose",
        "你同时是 proposer / attacker / selector: 给出本轮最小可执行 event 的**多候选方案与加权选择**（A1 前瞻，MPPI/WorldEvolver 式）。"
        + _a1_ref
        + "先输出 candidates 数组（2-3 个彼此不同的候选动作，每项含 id,event_type,parameters,action 描述,expected_observation（执行前对该动作结果的显式预期）,cost_estimate（预计耗时/代价，低/中/高）,risk（风险，低/中/高）,success_likelihood（0-1，达成预期观察的概率））；"
        "再输出 weighted_choice：{weights:{candidate_id:0-1权重}, chosen_id, rationale}——权重按预期收益/成本/风险综合给出（Gibbs 式加权，不得平均分配、不得都打满分），chosen_id 必须指向权重最高的候选；"
        "selected 必须与 weighted_choice.chosen_id 对应的候选一致（含其完整参数、expected_observation、disproof、risk、success_criteria、evidence_contract、rollback、goal_gaps）。"
        "每个动作必须是最小但完整的业务实验，必要依赖/加载/修错/一次实测包含在同 action 内。不要拆纯 import/文件列举/权重检查成独立轮次；"
        "不要凭追阈值绕过用户要求。除非用户目标本身只是核验已经存在的产物，否则不得选择只读检查作为最终动作；"
        "selected 的 event_type、参数、允许写入目录和预期产物会成为机器强制执行合同，执行阶段不得扩展。"
        "宁选能产生真实端到端业务测量的 event，工具检查作为其内部步骤。"
        "若一轮执行量过大, 先跑小样本再扩展, 不要凭空要求大规模阈值。"
        "已成功恢复/解析/索引/复制的产物不能再次作为主任务, 必须找新增 evidence 或新算法。"
        "只输出 JSON，不超过1600汉字，不复述输入全文。")
    semantic = output.get("semantic_output") if isinstance(output.get("semantic_output"), dict) else {}
    selected = semantic.get("selected") if isinstance(semantic.get("selected"), dict) else {}
    # A1（2026-10-31 P2-A1 多候选+加权前瞻）：selected 必须与 weighted_choice 的最高权重候选一致。
    # 不一致时以权重最高候选为准并留痕（审计可查），不静默吞掉加权结果。
    _cands = semantic.get("candidates") or []
    _wc = semantic.get("weighted_choice") if isinstance(semantic.get("weighted_choice"), dict) else {}
    if isinstance(_cands, list) and _cands:
        _by_id = {str(c.get("id")): c for c in _cands if isinstance(c, dict) and c.get("id")}
        _chosen_id = str(_wc.get("chosen_id") or "")
        _weights = _wc.get("weights") if isinstance(_wc.get("weights"), dict) else {}
        _best_id = None
        _best_w = -1.0
        for _cid, _w in _weights.items():
            try:
                _fw = float(_w)
            except (TypeError, ValueError):
                _fw = 0.0
            if _fw > _best_w:
                _best_w = _fw
                _best_id = str(_cid)
        _top_id = _chosen_id if _chosen_id in _by_id else (_best_id if _best_id in _by_id else None)
        if _top_id and _by_id.get(_top_id):
            _top = dict(_by_id[_top_id])
            # 候选可能缺少下游必需的字段，从 selected 补齐（不覆盖候选自己的值）。
            for _k, _v in selected.items():
                if _k not in _top or _top.get(_k) in (None, ""):
                    _top[_k] = _v
            if not _top.get("reason"):
                _top["reason"] = "weighted_choice 最高权重候选（A1 加权前瞻）"
            if selected.get("id") != _top.get("id"):
                semantic["selection_repaired"] = (
                    "selected_rebased_to_weighted_choice_top: %s" % _top.get("id"))
            selected = _top
            semantic["selected"] = selected
    blueprint = (params.get("intent_contract") or {}).get("round_blueprint") or {}
    # The parent cycle has already frozen the purpose of this round.  The
    # domain LLM may propose implementation details, but it must not advance to
    # a later round (or replay an earlier one) merely because historical
    # memories mention those artifacts.  Bind the executable action to the
    # current blueprint before Commitment hashes it.
    if isinstance(blueprint, dict) and str(blueprint.get("round_goal") or "").strip():
        proposed = dict(selected)
        round_goal = str(blueprint["round_goal"]).strip()
        required = list(blueprint.get("required_evidence") or [])
        failure_conditions = list(blueprint.get("failure_conditions") or [])
        semantic["planner_selected"] = proposed
        semantic["selected"] = {
            "id": "round_blueprint_action",
            "candidate_id": "round_blueprint_action",
            "event_type": "project.agent_action",
            "description": round_goal,
            "parameters": {
                "action": round_goal,
                "round_number": blueprint.get("round_number"),
                "required_evidence": required,
                "failure_conditions": failure_conditions,
            },
            "reason": "machine-bound to the parent cycle's frozen round blueprint",
            "expected_observation": str(blueprint.get("expected_effect") or ""),
            "success_criteria": required,
            "evidence_contract": {
                "requires_new_business_evidence": True,
                "required_evidence": required,
                "forbidden_future_round_execution": True,
            },
            "rollback": "remove only artifacts created by this bounded round",
            "goal_gaps": [round_goal],
            "proposed_by": "runtime_round_blueprint_guard",
        }
        semantic["selection_repaired"] = "selected_action_bound_to_frozen_round_blueprint"
        output["semantic_output"] = semantic
        selected = semantic["selected"]
    request = str((params.get("intent_contract") or {}).get("original_request")
                  or params.get("request") or "")
    if selected and _read_only_action(selected) and not _request_is_verification(request):
        candidates = [row for row in semantic.get("candidates") or []
                      if isinstance(row, dict) and not _read_only_action(row)]
        if candidates:
            chosen = dict(candidates[0])
        else:
            chosen = {"id":"repaired_blueprint_action", "event_type":"project.agent_action",
                      "parameters":{"action":str(blueprint.get("round_goal") or request)[:2000]},
                      "expected_observation":str(blueprint.get("expected_effect") or ""),
                      "disproof":"required project evidence is absent", "risk":"bounded"}
        semantic["selected"] = {
            **chosen,
            "reason":"deterministic guard replaced a read-only action that could not advance the project goal",
            "success_criteria": chosen.get("success_criteria") or
                list(((params.get("intent_contract") or {}).get("round_blueprint") or {}).get("required_evidence") or []),
            "evidence_contract": chosen.get("evidence_contract") or {"requires_new_business_evidence":True},
            "rollback": chosen.get("rollback") or "remove only artifacts created by this bounded action",
            "goal_gaps": chosen.get("goal_gaps") or ["execute the declared project experiment"],
        }
        semantic["selection_repaired"] = "read_only_action_rejected_for_experimental_goal"
        output["semantic_output"] = semantic
    return output



def hypothesis_propose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _deliberate(ctx, params, "project_hypothesis_propose",
        "提出 2-4 个彼此不同、可证伪且本轮可执行的项目假设。字段 hypotheses，每项含 id,claim,action,event_type,parameters,expected_observation,disproof,required_evidence,risk。每个候选动作应是最小但完整的业务实验，必要的依赖检查、加载、修错和一次实测应包含在同一动作内。不要将纯 import、文件列举、权重形状检查拆成独立项目轮次；只有已经真实失败且需单独定位的问题才选诊断动作。")


def hypothesis_critic(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _deliberate(ctx, params, "project_hypothesis_critic",
        "扮演反驳者，检查每个假设是否重复、不可证伪、缺输入、只产报告或超出权限。字段 accepted,rejected,unknowns,reason。")


def action_select(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _deliberate(ctx, params, "project_action_select",
        "从已通过反驳的可用动作中选择一个最能补齐原始目标缺口的动作。先列 goal_gaps（原始目标尚缺哪些可验证能力/产物），不要反复调整参数追逐模型自己设定的阈值而绕过用户要求的算法实现。字段 selected_event,parameters,reason,success_criteria,evidence_contract,rollback,goal_gaps。优先选择能产生最小端到端业务测量的动作，将工具检查作为该动作的内部步骤；不要仅为取得一个新 JSON 而选择探活。当计算量过大时先真实运行小批样本，不凭空要求大规模阈值。")


_READ_ONLY_ACTION_MARKERS = ("read", "inspect", "verify", "hash_check", "state_check")


def _read_only_action(selected: dict[str, Any]) -> bool:
    event_type = str(selected.get("event_type") or "").lower()
    parameters = selected.get("parameters") if isinstance(selected.get("parameters"), dict) else {}
    action = str(parameters.get("action") or "").lower()
    return any(marker in event_type or marker in action for marker in _READ_ONLY_ACTION_MARKERS)


def _request_is_verification(request: str) -> bool:
    text = str(request or "")
    if re.search(r"生成|训练|建立|创建|推进|改进|修改|写入|candidate|experiment|train|create", text, re.I):
        return False
    return bool(re.search(r"只(?:做|需|需要)?(?:核验|检查|读取)|验证已有|核对已有|verify existing|read[- ]only", text, re.I))


def _is_current_workspace_task(request: str) -> bool:
    """A user task that explicitly means the project/process working tree."""

    text = str(request or "")
    scope = bool(re.search(
        r"当前工作区|工作区根目录|当前目录|根目录|工作区里的|workspace root|current workspace|project root|repo root",
        text, re.IGNORECASE))
    action = bool(re.search(
        r"读取|列出|查找|新建|创建|写入|检查|确认|read|list|create|write|find|inspect|verify",
        text, re.IGNORECASE))
    return scope and action


def _resolve_current_workspace(ctx: Any, request: str) -> Path | None:
    """Resolve 'current workspace' to the process project root, not the Job sandbox.

    Executor Jobs run in an isolated work dir for reproducibility; a task that
    explicitly asks about the current workspace must operate on the real project
    tree.  Keep the same safety boundary as declared output roots: only inside
    the workspace's parent (the shared work tree).
    """

    if not _is_current_workspace_task(request):
        return None
    candidate = Path.cwd().resolve()
    if not candidate.is_dir():
        return None
    allowed = Path(str(getattr(ctx, "workspace", "") or "")).expanduser().resolve().parent
    try:
        candidate.relative_to(allowed)
    except ValueError:
        return None
    return candidate


def _declared_output_root(request: str, workspace: str,
                          intent_contract: dict[str, Any] | None = None) -> tuple[Path | None, str]:
    """Return an explicit user output root when it is inside the shared work tree."""
    patterns = (
        r"工作目录(?:限定为|必须为|设为|为|[:：])\s*[`\"']?(/[^\s`\"'，。；;]+)",
        r"(?:working[_ ]?directory|work[_ ]?dir)\s*(?:=|:|is)\s*[`\"']?(/[^\s`\"'，。；;]+)",
        r"(?:在|输出到|写入|保存到)\s*[`\"']?(/[^\s`\"'，。；;]+)\s*(?:创建并推进|创建|推进|执行|开展|完成|保存|输出)",
    )
    raw = ""
    for pattern in patterns:
        match = re.search(pattern, request, re.IGNORECASE)
        if match:
            raw = match.group(1).rstrip(".、)")
            break
    if not raw and isinstance(intent_contract, dict):
        constraints = intent_contract.get("constraints") or []
        if isinstance(constraints, str):
            constraints = [constraints]
        for constraint in constraints:
            text = str(constraint)
            if not re.search(r"工作目录|输出目录|指定路径|路径.*(?:限定|严格|必须)", text):
                continue
            match = re.search(r"(/[^\s`\"'，。；;]+)", text)
            if match:
                raw = match.group(1).rstrip(".、)")
                break
    if not raw:
        return None, ""
    candidate = Path(raw).expanduser().resolve()
    allowed_root = Path(workspace).expanduser().resolve().parent
    try:
        candidate.relative_to(allowed_root)
    except ValueError:
        return None, f"declared output root is outside shared work tree: {candidate}"
    return candidate, ""


def _declared_changed_paths(declared: list[str]) -> list[str]:
    """Resolve existing declared business artifacts for workspace tasks.

    Declared paths can occasionally be contaminated by a long natural-language
    summary from a prior execution; probing such a value with ``Path.is_file``
    raises ``OSError(ENAMETOOLONG)``.  Only keep short, resolvable existing
    files and never let a malformed declaration fail the action.
    """

    found: list[str] = []
    for raw in declared or []:
        text = str(raw or "").strip()
        if not text or len(text) > 4096 or "\n" in text:
            continue
        try:
            path = Path(text).expanduser().resolve()
            if path.is_file():
                found.append(str(path))
        except (OSError, ValueError):
            continue
    return sorted(dict.fromkeys(found))


def _safe_path_is_file(raw: str) -> bool:
    text = str(raw or "").strip()
    if not text or len(text) > 1024 or "\n" in text:
        return False
    try:
        return Path(text).is_file()
    except (OSError, ValueError):
        return False


def _artifact_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    if not root.exists():
        return {}
    value: dict[str, tuple[int, int]] = {}
    for path in root.rglob("*"):
        if not path.is_file() or ".execution" in path.parts:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        value[str(path.resolve())] = (stat.st_size, stat.st_mtime_ns)
    return value


def _deterministic_paired_audit(refs: list[str], work: Path) -> Path | None:
    """Audit two frozen regression arms when the action LLM is unavailable."""
    import hashlib
    candidates = []
    for raw in refs:
        path = Path(str(raw))
        if path.suffix.lower() != '.json' or not path.is_file():
            continue
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(value.get('predictions'), list) and isinstance(value.get('metrics'), dict):
            candidates.append((path, value))
    baseline = next(((p,v) for p,v in candidates
        if not ((v.get('run_config') or {}).get('features') or {}).get('declared_feature')), None)
    candidate = next(((p,v) for p,v in candidates
        if ((v.get('run_config') or {}).get('features') or {}).get('declared_feature')), None)
    if not baseline or not candidate:
        return None
    bp, b = baseline; cp, c = candidate
    bpred, cpred = b['predictions'], c['predictions']
    paired = (len(bpred) == len(cpred) and all(
        str(x.get('sample_id')) == str(y.get('sample_id'))
        and float(x.get('y_true')) == float(y.get('y_true'))
        for x,y in zip(bpred,cpred)))
    bf = {int(row['fold']): row for row in b.get('fold_metrics') or []}
    cf = {int(row['fold']): row for row in c.get('fold_metrics') or []}
    folds = [{'fold':fold, 'baseline_rmse':float(bf[fold]['rmse']),
              'candidate_rmse':float(cf[fold]['rmse']),
              'rmse_delta':float(bf[fold]['rmse'])-float(cf[fold]['rmse'])}
             for fold in sorted(set(bf) & set(cf))]
    bm, cm = b['metrics'], c['metrics']
    delta = float(bm['rmse']) - float(cm['rmse'])
    same_data = ((b.get('provenance') or {}).get('data_hash') ==
                 (c.get('provenance') or {}).get('data_hash'))
    same_folds = ((b.get('run_config') or {}).get('folds') ==
                  (c.get('run_config') or {}).get('folds'))
    same_seeds = ((b.get('run_config') or {}).get('seeds') ==
                  (c.get('run_config') or {}).get('seeds'))
    guardrails = {
        'paired_sample_ids_and_y_true': paired, 'same_data_hash': same_data,
        'same_folds': same_folds, 'same_seeds': same_seeds,
        'five_fold_results_complete': len(folds) == 5,
        'no_target_leakage': bool((b.get('guardrails') or {}).get('no_target_leakage'))
            and bool((c.get('guardrails') or {}).get('no_target_leakage')),
        'official_test_not_used_for_tuning': bool((b.get('guardrails') or {}).get('official_test_not_used_for_tuning'))
            and bool((c.get('guardrails') or {}).get('official_test_not_used_for_tuning')),
        'within_budget': bool((b.get('guardrails') or {}).get('within_budget'))
            and bool((c.get('guardrails') or {}).get('within_budget')),
        'mae_not_worse': float(cm['mae']) <= float(bm['mae']),
        'r2_not_worse': float(cm['r2']) >= float(bm['r2']),
    }
    accepted = delta >= .03 and all(guardrails.values())
    def digest(path): return 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest()
    value = {'schema_version':1, 'audit_kind':'paired_fold_guardrail',
        'execution_source':'deterministic_event_fallback_after_action_model_unavailable',
        'inputs':[{'path':str(bp),'sha256':digest(bp)},{'path':str(cp),'sha256':digest(cp)}],
        'paired_sample_count':len(bpred) if paired else 0,
        'baseline_metrics':bm, 'candidate_metrics':cm,
        'rmse_delta':delta, 'threshold':.03, 'fold_results':folds,
        'guardrails':guardrails, 'verdict':'accept' if accepted else 'reject',
        'reason':'threshold and all frozen guardrails passed' if accepted else
                 'one or more threshold/guardrail checks failed'}
    from partner.runtime.action_execution import write_json
    target=work/'final_audit.json'; write_json(target,value); return target


def _next_molecular_method(workspace: str, requested: str = "") -> tuple[str, list[str]]:
    """Choose an untried candidate arm from a small declared method portfolio.

    The append-only history is an index, so a new round never scans prior Job
    JSON.  An explicit requested arm remains authoritative when it is valid.
    """
    allowed = ("maxmin_fingerprint", "scaffold_round_robin", "scaffold_cap",
               "pareto_diverse")
    if requested:
        if requested not in allowed:
            raise ValueError(f"unknown molecular candidate method: {requested}")
        return requested, []
    history = Path(workspace) / "state" / "project_iteration" / "molecular_method_history.jsonl"
    tried: list[str] = []
    if history.is_file():
        for line in history.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                method = str(json.loads(line).get("candidate_method") or "")
            except (ValueError, TypeError):
                continue
            if method in allowed and method not in tried:
                tried.append(method)
    return next((method for method in allowed if method not in tried), allowed[-1]), tried


def _deterministic_molecular_selection_canary(workspace: str, work: Path,
                                               request: str = "") -> list[Path]:
    """Execute one novel frozen molecular-method comparison inside this Event."""
    import hashlib
    from partner.application import molecular_selection_adapter as molecular
    project = Path(workspace) / 'share' / 'projects' / 'molecular_generation'
    pool_path = project / 'datasets' / 'bootstrap' / 'molecular_synth_comparison.csv'
    rows = molecular.load_pool(project)

    def arm(method: str) -> dict[str, Any]:
        repeats = []
        for seed in molecular.SEED_PROTOCOL:
            picked = molecular.select(rows, method=method, seed=seed)
            repeats.append({'seed': seed, 'selected': [
                {'smiles': rows[i]['smiles'], 'qed': rows[i]['qed'],
                 'sa': rows[i]['sa'], 'scaffold': rows[i]['scaffold']}
                for i in picked]})
        payload = {'schema_version': 1, 'method': method,
                   'pool_size': len(rows), 'pool_hash': molecular.pool_hash(rows),
                   'select_count': molecular.SELECT_COUNT,
                   'seeds': list(molecular.SEED_PROTOCOL), 'repeats': repeats}
        payload['metrics'] = {
            'validity': molecular._validity(payload),
            'uniqueness': molecular._uniqueness(payload),
            'qed_mean': molecular._qed_mean(payload),
            'sa_mean': molecular._sa_mean(payload),
            'scaffold_count': molecular._scaffold_count(payload),
            'selected_count': molecular._selected_count(payload),
            'nn_tanimoto_mean': molecular._nn_tanimoto_mean(payload),
        }
        return payload

    work.mkdir(parents=True, exist_ok=True)
    explicit = re.search(r"candidate_method\s*=\s*([a-z_]+)", request or "", re.I)
    candidate_method, prior_methods = _next_molecular_method(
        workspace, explicit.group(1).lower() if explicit else "")
    baseline, candidate = arm(molecular.BASELINE_METHOD), arm(candidate_method)
    baseline_path, candidate_path = work/'baseline_selection.json', work/'candidate_selection.json'
    from partner.runtime.action_execution import write_json
    write_json(baseline_path, baseline)
    write_json(candidate_path, candidate)
    bm, cm = baseline['metrics'], candidate['metrics']
    guardrails = {
        'same_pool_hash': baseline['pool_hash'] == candidate['pool_hash'],
        'same_seeds': baseline['seeds'] == candidate['seeds'],
        'validity_complete': cm['validity'] == 1.0,
        'selected_count_complete': cm['selected_count'] == molecular.SELECT_COUNT,
        'candidate_more_diverse': cm['nn_tanimoto_mean'] > bm['nn_tanimoto_mean'],
        'candidate_sa_within_frozen_ceiling': cm['sa_mean'] <= 1.60,
        'candidate_qed_gain_meets_frozen_minimum': (
            cm['qed_mean'] - bm['qed_mean'] >= 0.02),
    }
    comparison = {
        'schema_version': 1,
        'protocol': 'molecular_selection_canary_v2',
        'research_question': (f'Does frozen {candidate_method} selection improve the declared '
                              'molecular objectives over the project rule baseline on the same pool?'),
        'iteration': {'candidate_method': candidate_method,
                      'previously_tested_methods': prior_methods,
                      'novel_arm': candidate_method not in prior_methods},
        'input': {'path': str(pool_path),
                  'sha256': 'sha256:' + hashlib.sha256(pool_path.read_bytes()).hexdigest()},
        'baseline': {'method': baseline['method'], 'metrics': bm},
        'candidate': {'method': candidate['method'], 'metrics': cm},
        'deltas_candidate_minus_baseline': {
            key: round(float(cm[key])-float(bm[key]), 6) for key in bm},
        'guardrails': guardrails,
        'verdict': 'accept' if all(guardrails.values()) else 'reject',
        'limitations': ('QED, SA, scaffold and fingerprint metrics are computational proxies; '
                        'they do not establish target activity, wet-lab synthesizability or clinical value.'),
    }
    comparison_path = work/'molecular_selection_comparison.json'
    write_json(comparison_path, comparison)
    history = Path(workspace) / 'state' / 'project_iteration' / 'molecular_method_history.jsonl'
    history.parent.mkdir(parents=True, exist_ok=True)
    with history.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps({
            'candidate_method': candidate_method,
            'verdict': comparison['verdict'],
            'comparison_path': str(comparison_path),
            'input_sha256': comparison['input']['sha256'],
        }, ensure_ascii=False) + '\n')
    return [baseline_path, candidate_path, comparison_path]


def execute_task_with_budget(adapter: Any, prompt: str, seconds: int) -> str:
    """Call an adapter's execute_task, tolerating adapters without ``seconds``."""

    try:
        return str(adapter.execute_task(prompt, seconds=seconds) or "")
    except TypeError as exc:
        if "seconds" not in str(exc):
            raise
        return str(adapter.execute_task(prompt) or "")


def action_execute_inline(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Execute one bounded project action through the configured agent port.

    The action is still a canonical Event: it receives a frozen intent,
    evidence contract and working directory and must return an auditable
    textual terminal.  No PlanExecutor, registry or recursive Harness is used.
    """
    selected = params.get("selected") if isinstance(params.get("selected"), dict) else {}
    if not selected:
        selected = params.get("previous_semantic") if isinstance(params.get("previous_semantic"), dict) else {}
    # Core v1 freezes a commitment immediately before execution.  Its envelope
    # is not itself an executable plan, so unwrap the frozen selected action.
    if isinstance(selected.get("decision"), dict):
        frozen = selected["decision"].get("selected")
        if isinstance(frozen, dict):
            selected = dict(frozen)
    if not selected:
        selected = params
    adapter = getattr(ctx, "adapter", None)
    if adapter is None or not hasattr(adapter, "execute_task"):
        return {"ok": False, "status": "failed", "error": "project agent port unavailable"}
    # Authorized supervision can arrive while the bounded action is running.
    # Read it between commands without restarting or replaying the action.
    root_id = str(params.get('root_event_id') or '')
    if re.fullmatch(r'evt_[a-f0-9]+', root_id):
        adapter.execution_feedback_path = str(Path(_workspace(ctx)) / 'state/application/request_context' / f'{root_id}.json')
    project_id = str(params.get("project_id") or getattr(ctx, "project_id", ""))
    runtime_work = Path(str(params.get("action_work") or
        (Path(_workspace(ctx)) / "state/event_runtime/work" /
         str(getattr(ctx, "job_id", "job")) / str(params.get("flow_id") or "action"))))
    request = str(params.get("request", ""))
    # (2026-10-27 问题84c-8) 续轮 job 的 params.request 为空（_enqueue_followup
    # 未把 continuation.next_goal 写入 request）时，execute 的"用户目标"注入为
    # 空 → LLM 失去本轮目标锚点，自由发挥去 arxiv 检索（flow_af65ee781aca4842
    # R2 实证）。回退到 continuation.next_goal / round_plan.goal，让本轮目标
    # 硬约束（MAE/RMSE 计算优先）与"用户目标="注入始终有真实锚点。
    if not request:
        _fos = params.get("flow_outputs") or {}
        _con = ((_fos.get("continuation") or {}).get("semantic_output") or {})
        request = str(_con.get("next_goal") or _con.get("next_actions") or '')
    if not request:
        _rp = ((_fos.get("round_plan") or {}).get("semantic_output") or {})
        request = str(_rp.get("goal") or '')
    # (2026-10-27 84c6g 实证) 续轮 execute 的 params 可能连 flow_outputs 都没有
    # （节点 params 不落盘、后台动作仅收窄字段），request 回退仍为空 → execute
    # prompt 失去"用户目标"锚点 → _force_local 判 False → LLM 检索文件名空转
    # （R2 连续复现）。兜底：intent_contract.original_request（用户原始请求，
    # 恒含 MAE/RMSE 口径），并始终把原始请求拼进"用户目标="，作为本地计算
    # 硬闸的恒定锚点——即使本轮推进目标措辞不含指标词也能拦截 arxiv 空转。
    if not request:
        request = str((params.get('intent_contract') or {}).get('original_request') or '')
    _oq = str((params.get('intent_contract') or {}).get('original_request') or '')
    _user_goal = (str(_oq)[:4000] + ('\n本轮推进目标=' + str(request)[:2000]
                                     if request and request != _oq else '')) if _oq else request
    declared_root, root_error = _declared_output_root(
        request, _workspace(ctx),
        params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else None)
    workspace_root = _resolve_current_workspace(ctx, request)
    work = workspace_root or declared_root or runtime_work
    work.mkdir(parents=True, exist_ok=True)
    runtime_work.mkdir(parents=True, exist_ok=True)
    # (2026-10-29 SPEED_8c 终极根因) 后台动作 checkpoint 隔离：source_retrieve
    # 等前置节点与 execute 共用同一 flow 工作目录 .execution/checkpoint.json，
    # 前置节点先写完 state=completed 的 checkpoint 后，execute 后台循环命中
    # action_execution.execute 的 saved.state==completed 短路 → 直接 return 旧
    # 答案，execute 从未真正执行（SPEED_8c checkpoint conv 开头是 active_learning
    # 检索 prompt 实证：四轮 execute 产物全是 source_retrieve 的旧检索回执）。
    # execute 使用独立审计目录，保证 checkpoint 按节点隔离。
    _audit_root = runtime_work / 'execute'
    _audit_root.mkdir(parents=True, exist_ok=True)
    read_only = _read_only_action(selected)
    decision = ((params.get("flow_outputs") or {}).get("core_commit") or {}).get("semantic_output") or {}
    decision = decision.get("decision") if isinstance(decision.get("decision"), dict) else {}
    frozen_hash = str(decision.get("content_hash") or "")
    if root_error:
        contract = {
            "schema_version": 1,
            "decision_id": str(decision.get("decision_id") or ""),
            "frozen_content_hash": frozen_hash,
            "frozen_event_type": str(selected.get("event_type") or ""),
            "read_only": read_only,
            "required_output_root": "",
            "runtime_work_root": str(runtime_work.resolve()),
            "actual_work_root": "",
            "changed_paths": [],
            "execution_started": False,
            "conformant": False,
            "violations": [root_error],
        }
        from partner.runtime.action_execution import write_json
        contract_path = runtime_work / "execution_contract.json"
        write_json(contract_path, contract)
        return {"ok": False, "status": "failed", "error": root_error,
                "business_delta": False, "executed_capability": "project.agent_action",
                "files": [str(contract_path)], "evidence_refs": [str(contract_path)],
                "semantic_output": {"business_delta": False,
                    "execution_contract": contract,
                    "execution_contract_path": str(contract_path),
                    "artifact_count": 0, "artifact_checks": [],
                    "command_receipts": [], "verified_artifacts": []}}
    before = {} if workspace_root is not None else _artifact_snapshot(work)
    constraints = ((params.get('intent_contract') or {}).get('execution_constraints') or {})
    benchmark_inputs = constraints.get('benchmark_inputs') or {}
    round_number = int((params.get('intent_contract') or {}).get('round_number') or 1)
    if constraints.get('benchmark_embedded') and benchmark_inputs and round_number == 1:
        # Research-boundary rounds around a frozen benchmark do not need an
        # open-ended coding agent.  Emit a typed, reproducible state artifact
        # from the declared dataset/feature/protocol; the benchmark child still
        # performs the actual baseline/candidate computation independently.
        import csv
        import hashlib
        dataset = Path(str(benchmark_inputs.get('dataset_path') or ''))
        runner = Path(str(benchmark_inputs.get('arm_runner_path') or ''))
        if dataset.is_file() and runner.is_file():
            with dataset.open('r', encoding='utf-8', errors='replace', newline='') as handle:
                reader = csv.reader(handle)
                columns = next(reader, [])
                row_count = sum(1 for _ in reader)
            handoff_refs = ((((params.get('flow_outputs') or {}).get('design') or {})
                             .get('semantic_output') or {}).get('learning_handoff_refs') or [])
            state = {
                'schema_version': 1,
                'kind': 'benchmark_research_state',
                'round_number': round_number,
                'research_question': str(params.get('request') or '')[:4000],
                'protocol_id': constraints.get('benchmark_protocol_id'),
                'declared_feature': benchmark_inputs.get('declared_feature'),
                'dataset': {'path': str(dataset.resolve()), 'rows': row_count,
                            'columns': columns,
                            'sha256': hashlib.sha256(dataset.read_bytes()).hexdigest()},
                'arm_runner': {'path': str(runner.resolve()),
                               'sha256': hashlib.sha256(runner.read_bytes()).hexdigest()},
                'guardrails': constraints.get('benchmark_guardrail_results') or {},
                'learning_handoff_refs': handoff_refs,
                'learning_consumed': bool(round_number > 1 and handoff_refs),
                'decision_effect': ('freeze data/split/feature boundary before execution'
                                    if round_number == 1 else
                                    'apply the cited handoff to leakage review and interpretation'),
                'claim_boundary': ('This artifact freezes inputs and risks; it does not claim '
                                   'a model improvement. Only benchmark Settlement may do so.'),
            }
            from partner.runtime.action_execution import write_json
            typed_path = work / f'benchmark_research_state_round_{round_number}.json'
            write_json(typed_path, state)
            typed_reply = (
                f'【业务产物】{typed_path} [bytes={typed_path.stat().st_size}]\n'
                f'【执行动作】基于冻结数据、特征、评价器与护栏生成第{round_number}轮研究状态。\n'
                '【真实发现】已核验输入哈希、行数、字段和学习交接引用；尚未提前声称指标改善。\n'
                '【未解决】实际效应由后续 baseline/candidate 与 Settlement 裁决。')
        else:
            typed_reply = ''
    else:
        typed_reply = ''
    prompt = (
        "你正在执行 Partner 的一个有界项目 Event，不是在写计划或报告。\n"
        f"项目={project_id}\n用户目标={_user_goal}\n"
        f"已选动作={json.dumps(selected, ensure_ascii=False)}\n"
        # The action model needs the frozen decision and direct evidence refs,
        # not a replay of the whole memory/Flow history.  Bounded, but rich
        # enough to execute precisely from the verified context (raised from 8k).
        f"已核实上下文={event_facts(params, max_chars=20000)}\n"
        f"工作目录={work}\n"
        f"运行时审计目录={_audit_root}\n"
        + (
            "【当前工作区任务】用户所说的“当前工作区”就是上面的工作目录；"
            "所有读取、写入、业务产物都必须位于该目录内。运行时审计目录只用于内部回执，"
            "不得把交付文件写到审计目录或任何 state/event_runtime 目录下。\n"
            if workspace_root is not None else ""
        )
        + f"运行时 Event ID={params.get('event_id', '')}；Job ID={getattr(ctx, 'job_id', '')}。需要记录溯源编号时只使用这些真实编号，不自行发明。\n"
        "只能执行冻结的已选动作；不得把核验扩展为训练、修改、生成或其他未冻结动作。"
        "不得写占位文件或人为编造指标来满足产物要求。数值必须来自真实输入和实际运行。"
        "交付物克制：默认只生成 1-2 个用户可读的最终报告（md/pdf）；过程数据、中间 json/csv 留在工作目录，"
        "不登记为用户交付产物；只有用户明确要求表格/图片/PDF/指定文件时才额外生成。"
        "若实在无法产出真文件，必须明确说明失败原因 + 缺失的输入/工具。"
        "用户明确指定输出目录时必须使用该目录；否则使用上方运行时工作目录。不得修改 Partner 运行框架、控制策略或凭据。"
        "跨轮对照实验中，如果上游数据已有 split/fold/partition 标签或样本ID，必须逐样本复用这些冻结分组；"
        "重新调用随机划分函数，即使 seed 和比例相同，也不能声称是同一 split。任何输入哈希不匹配都必须先修正或明确失败，不能以人工判断绕过。"
        "结束时必须输出最后一段：\n"
        "【业务产物】<绝对路径1> [bytes=N]\n"
        "【执行动作】<一句话>\n"
        "【真实发现】<一句话>\n"
        "【未解决】<一句话>"
    )
    # (2026-10-28 续轮数据源根因) 续轮 execute 的 params 常缺 project_root/
    # user_sources（continuation 只带窄字段），event_facts 无项目数据路径 →
    # execute 扫空工作目录 → 指标全 null → 空转续轮死循环（SPEED_5 实证：
    # 工作区为空、metrics.json 全 null、每轮 15-25 分钟空转）。无条件从
    # 原始请求提取真实项目根并注入，主轮/续轮一视同仁。
    # (2026-10-29 SPEED_8c 第四轮 checkpoint 实证) 只从 request/_oq 提取不够：
    # execute 节点 params 的 request 常为空、intent_contract 未透传 → _prj_hint
    # 空 → LLM 无数据根锚点 → 第一轮就把 "predictions.csv" 当检索词空转
    # （checkpoint conv 首行即 arxiv_search 查询）。flow_outputs 里其实有
    # inspect.project_root（WSL 路径）与 plan.selected.parameters.work_dir
    # （常为 Windows 风格）——把它们并入候选源，任何字段命中即注入。
    _prj_hint = ""
    try:
        _fos_ins = ((params.get('flow_outputs') or {}).get('inspect') or {}).get('semantic_output') or {}
        _ins_root = str(_fos_ins.get('project_root') or '')
        _plan_sel = ((params.get('flow_outputs') or {}).get('plan') or {}).get('semantic_output') or {}
        _plan_sel = _plan_sel.get('selected') if isinstance(_plan_sel.get('selected'), dict) else {}
        _plan_wd = str((_plan_sel.get('parameters') or {}).get('work_dir') or '')
        _prj_candidates = ' '.join(x for x in (_oq or '', request or '', _ins_root, _plan_wd) if x)
        for _m in re.finditer(r'[A-Za-z]:[\\/][A-Za-z0-9._-]+(?:[\\/][A-Za-z0-9._-]+)*|/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*', _prj_candidates):
            _p = _m.group(0).rstrip('/\\.,;:)')
            if not _p or '*' in _p:
                continue
            _mm = re.match(r'^([A-Za-z]):[\\/](.+)$', _p)
            _mp = '/mnt/' + _mm.group(1).lower() + '/' + _mm.group(2) if _mm else _p
            if Path(_mp).is_dir() and Path(_mp) != work:
                _prj_hint = _mp
                break
    except Exception:
        pass
    if _prj_hint:
        prompt += (
            f"\n【项目数据根】{_prj_hint}（用户项目的真实数据目录，可读）。"
            "本地指标计算必须从该项目数据根读取原始数据（如 results/ 下预测/标签文件），"
            "先 read_file/列目录确认数据存在，再执行计算；工作目录只用于写入本轮新产物。"
            "不要把文件名当作检索词，也不要因为没有数据就空转——数据在项目数据根里。"
        )
        # (2026-10-29 SPEED_8c 实证) 仅提示"数据在数据根"不够：qwen execute
        # 仍只检查工作目录就宣告"missing required input data"（两次实证）。
        # 直接把数据根的真实目录清单注入 prompt，让 execute 不需要自己 find。
        try:
            _entries = sorted(Path(_prj_hint).iterdir())[:12]
            _lines = []
            for _e in _entries:
                if _e.is_dir():
                    _lines.append(f"{_e.name}/ (目录)")
                else:
                    try:
                        _lines.append(f"{_e.name} ({_e.stat().st_size}B)")
                    except OSError:
                        _lines.append(_e.name)
            prompt += (
                "\n【数据根实际内容（来自真实列目录，禁止声称缺失）】\n"
                + "\n".join(_lines[:12])
                + "\n若任务点名的 CSV 不在此列，用 find 在数据根下查找含同名/近名文件"
                  "（*prediction*.csv/*error*.csv），优先选择表头含 test_source 或年龄/预测/标签列的"
                  "文件执行计算，并在产物说明中写明替代文件路径与列对应关系。"
            )
        except OSError:
            pass
    # v8（断点A）：验收判据前置注入。执行模型必须知道 outcome_verify 会怎么判，
    # 按判据产出"数据型业务产物 + 哈希声明 + goal 绑定"，消除"真干活不被认可"的
    # 契约断裂（r7 job_da24b9c1d5184b5a / job_ffe9065fb08a4fb9 均因此 falsified）。
    # (2026-10-27 问题84c-6) 续轮目标对齐：request 含明确的指标计算目标时，
    # execute 必须直接执行该计算，禁止改写成外部检索/环境探索（84q 第二轮
    # execute 空转实证：continuation 要求算 cross_dataset 对照表，execute 却
    # 去 arxiv 检索并全 429 失败）。
    if re.search(r'MAE|RMSE|对照表|指标|误差', request, flags=re.I):
        prompt += (
            '\n【本轮目标硬约束】本轮用户目标明确要求计算具体指标（如 MAE/RMSE '
            '对照表），必须优先基于本地数据直接执行该计算并产出真实数值文件；'
            '禁止把可本地完成的指标计算改写成外部文献检索或环境探索。'
            '检索/查资料只作为补充证据手段，不得替代核心计算。'
        )
        prompt += (
            '\n【数据文件缺失处理（2026-10-29 实证：SPEED_8 两轮 execute 均因找不到'
            '用户指定的 per_sample_error_comparison.csv 而空转检索）】用户点名的数据文件'
            '不存在时，禁止直接放弃或去检索该文件名：先用 find 在【项目数据根】下查找'
            '同名/近名文件（如 *prediction*.csv / *error*.csv），并检查各 CSV 的表头'
            '（列名含 test_source/age/预测/标签 等即可用）。选择列结构最匹配的替代文件'
            '执行计算，并在产物说明中明确写出"用户指定文件 X 不存在，实际使用替代文件 Y'
            '（含列…）"以及两者列结构的对应关系。只有数据根下确实没有任何可计算文件时，'
            '才如实报告失败与缺失输入。'
        )
        if re.search(r'校正|去偏差|MAE|RMSE|误差', request, flags=re.I):
            prompt += (
                '\n【校正口径硬约束（2026-10-30 SPEED_8c 实证：第8轮 execute 只算原始'
                'MAE/RMSE，漏算校正后指标，用户要求"校正后 MAE/RMSE"未满足）】本任务'
                '要求输出【校正后】误差指标：先按（年龄段×数据来源）分组计算该组平均偏差'
                'bias=mean(predicted-actual)，再对每组用校正预测 y_corrected=predicted-bias'
                '重新计算 MAE=mean(|actual-y_corrected|) 与 RMSE=sqrt(mean((actual-y_corrected)^2))。'
                'grouped_metrics.json 每组必须同时含：sample_count、mae_corrected、rmse_corrected、'
                'bias、mae（原始，供对照）。禁止只输出原始 MAE 而遗漏 mae_corrected。'
                'max_mae_attribution.json 的 max_mae_value 必须取自 mae_corrected。'
                '【报告图源产物集（2026-10-30 第13轮实证：execute 只落盘 3 个 JSON、'
                '漏掉逐样本对照与分组误差 CSV → PDF 呈现层无图源、auto 兜底 0 图）】'
                '本任务还必须一并落盘以下 3 个产物，缺一不可：'
                '(a) prediction_vs_actual_comparison.json：数组，每项含 sample_id、actual_age、'
                'predicted_age、source_type、age_group，并含 overall 汇总对象（original_mae、'
                'corrected_mae、original_rmse、corrected_rmse）；'
                '(b) error_comparison_plot_data.csv：表头列 age_group,source_type,mae_corrected,'
                'rmse_corrected,sample_count（供报告"年龄段×内外部误差对比图"）；'
                '(c) sources_predictions.json：记录所用预测文件路径与列名映射（数据来源溯源）。'
                '三者在【业务产物】行逐一给出绝对路径。'
            )
    prompt += (
        "\n【验收判据·必须遵守】后续 outcome_verify 将按以下全部条件判定本轮是否算业务推进"
        "（execution_verified），缺一即判 falsified：\n"
        "1) business_delta=true：必须产出真实可验证的【数据型业务产物】（JSON/CSV/代码/数据文件，"
        "可哈希校验）；仅 PDF/叙述/日志不算业务数据产物。\n"
        "2) artifact_checks：产物路径真实存在、sha256 与磁盘实际一致。\n"
        "3) 产物必须是本轮新产出（哈希不与历史产物重复）。\n"
        "4) 产物必须位于本 Job 工作目录（不得引用其他 Job 路径）。\n"
        "5) 产物内容不得含模拟/占位/推导标记（simulated/mock/placeholder/模拟/推导 等词）。\n"
        "6) 若声明消费了语料准入输入或外部来源，必须写 input_consumption.json"
        "（consumed_inputs: path,sha256,purpose）。\n"
        "因此：【业务产物】行必须给出数据型产物绝对路径，并尽量附带 goal 绑定，格式：\n"
        "【业务产物】<绝对路径> [bytes=N] [goal=<对应本轮目标哪个方面>]\n"
        "若无法产出真实数据产物，必须如实写失败原因与缺失输入/工具，禁止硬凑报告类文件充当业务产物。"
    )
    # v8：把上一轮/本轮已暴露的缺口（gap_report.json round_gaps）注入执行上下文，
    # 要求本轮产物必须针对这些缺口产出（缺口驱动闭环，断点A 的 execute 侧一半）。
    try:
        _gap_path = (Path(_workspace(ctx)) / 'state/event_runtime/work'
                     / str(getattr(ctx, 'job_id', '')) / 'gap_report.json')
        if _gap_path.is_file():
            _gap_data = json.loads(_gap_path.read_text(encoding='utf-8'))
            _gaps = _gap_data.get('round_gaps') if isinstance(_gap_data, dict) else []
            if _gaps:
                prompt += ('\n【本轮必须消解的缺口清单】（来自 gap_report.json，产物必须逐条对消解负责，'
                           '不得无视）：' + json.dumps(_gaps, ensure_ascii=False)[:4000])
    except Exception:
        pass
    inspected = (((params.get('flow_outputs') or {}).get('inspect') or {})
                 .get('semantic_output') or {})
    if inspected.get('project_root'):
        prompt += ('\n已定位项目根目录=' + str(inspected['project_root'])
                   + '\n项目根目录一级索引=' + json.dumps(
                       inspected.get('project_root_index') or [], ensure_ascii=False)
                   + '。先使用这个有界目录和已验真索引，禁止扫描整个 partner_workspace。')
    if read_only:
        prompt += ("\n这是机器冻结的只读动作。只能读取、列举、计算哈希或验证已有内容；"
                   "禁止训练模型、修改文件或生成新的业务产物。没有新文件不是失败，缺失输入时应直接报告失败。")
    else:
        prompt += ("\n这是机器冻结的可写执行动作。必须产生与 selected 明确一致的业务证据；"
                   "只跑 ls/find/cat/head/tail 且没有新业务证据等同于失败。")
    if _fresh_first_round(params):
        prompt += (f'\n这是显式新鲜首轮协议。不得读取或复用其他 Job 的运行产物；任何包含 '
                   f'/state/event_runtime/work/job_ 且 Job ID 不是 {getattr(ctx, "job_id", "")} 的路径都不是本轮输入。'
                   '本轮只能使用用户显式输入和当前 Event 新生成的数据，且不得提前执行后一轮候选。')
    index=((params.get('flow_outputs') or {}).get('inspect',{}).get('semantic_output') or {}).get('verified_artifact_index')
    if index:
        recent=[]
        for row in list(index.get('recent') or [])[:6]:
            if isinstance(row,dict):
                recent.append({key:row.get(key) for key in
                               ('path','sha256','job_id','flow_id','relation','role')})
        compact_index={'path':index.get('path'),'count':index.get('count'),'recent':recent,
                       'historical_execution_inputs_suppressed':index.get('historical_execution_inputs_suppressed')}
        prompt += '\n已验真历史产物索引摘要='+json.dumps(compact_index,ensure_ascii=False)+'。优先按此索引找到所需实验；工作根目录同名旧文件不能替代实际运行来源。此索引由运行器核验生成，只读使用，禁止自行改写索引或完成/验收记录；只提交实际业务文件给后续核验Event。'
    prompt += ('\n你已经处于project.action_execute Event内。selected_event是上层动作意图，不能将它当作Python函数或命令。'
        '禁止在本动作内调用其他Event，也不需要查找Event分发入口、list_registered_events或CLI。'
        '直接使用真实Python库、shell工具及下方给出的底层只读浏览器接口完成已选业务动作。')
    prompt += ('\n当前行动本身已经由 Partner 统一 Model Gateway 中配置的模型执行。若任务需要语义判断，'
               '直接在本次模型响应中完成并把依据写入业务产物；禁止生成脚本自行查找 OPENAI_API_KEY、'
               'ANTHROPIC_API_KEY 或猜测模型供应商，也禁止绕过 config/api.json 新建第二套模型配置。'
               '确需后续独立模型裁决时，生成类型化 model_request.json 交给后续 LLM Event，不能把“未发现其他厂商环境变量”'
               '报告成 Partner 没有可用模型。')
    prompt += ('\n浏览器只读/视频学习能力已移除：不得导入 partner.social_video，'
               '不得写 next_flow_request.json，也不得声称完成了视频学习。'
               '若任务需要外部资料，请用现有工具直接读取可访问的文本来源。')
    attachment_refs = [str(row.get('path') if isinstance(row, dict) else row)
                       for row in params.get('attachments') or []]
    attached_context_refs = [str(row.get('input') or '') for row in
        ((((params.get('flow_outputs') or {}).get('inspect') or {}).get('semantic_output') or {})
         .get('local_input_context') or []) if isinstance(row, dict)]
    eligible_rows = ((((params.get('flow_outputs') or {}).get('input_eligibility') or {})
                     .get('semantic_output') or {}).get('eligible_inputs') or [])
    eligible_refs = [str(row.get('path') or '') for row in eligible_rows
                     if isinstance(row, dict) and row.get('path')]
    _raw_explicit_refs = (
        list(params.get('evidence_refs') or [])
        + list((params.get('intent_contract') or {}).get('evidence_refs') or [])
        + attachment_refs + attached_context_refs + eligible_refs)
    explicit_refs = []
    for _raw_ref in _raw_explicit_refs:
        _ref = str(_raw_ref or "").strip()
        if not _ref or len(_ref) > 1024 or any(ch in _ref for ch in "\n\r`"):
            continue
        explicit_refs.append(_ref)
    if eligible_refs:
        prompt += ('\n语料准入Event已冻结以下研究输入，当前实验必须直接消费这些路径，不得回退到项目目录中'
                   '未经准入的同名文件、日志或临时产物：' +
                   json.dumps(eligible_refs[:30], ensure_ascii=False) +
                   '。结果产物必须记录实际消费的输入路径与SHA256，并在工作目录写入'
                   'input_consumption.json（字段 consumed_inputs，每项含path,sha256,purpose）；'
                   '若未消费这些合格输入，后续Verify必须拒绝科学主张。')
    prompt += ('\n运行器允许的跨 Job 证据路径=' + json.dumps(
        list(dict.fromkeys(explicit_refs))[:40], ensure_ascii=False)
        + '。未列出的其他 Job 目录禁止读取；历史索引只用于发现，不能直接作为本轮证据。')
    typed_audit = (_deterministic_paired_audit(explicit_refs, work)
                   if re.search(r'final_audit|异质性.{0,12}审计|paired.{0,12}audit', request, re.I)
                   else None)
    molecular_outputs = (_deterministic_molecular_selection_canary(_workspace(ctx), work, request)
                         if project_id == 'molecular_generation'
                         and 'molecular_selection_canary_v1' in request else [])
    if typed_reply:
        pass
    elif molecular_outputs:
        typed_reply = ('\n'.join(
            f"【业务产物】{path} [bytes={path.stat().st_size}]" for path in molecular_outputs)
            + "\n【执行动作】Event 在冻结数据、方法、seed 和评价器下执行分子选择 baseline/candidate。\n"
              "【真实发现】配对比较已经写入机器可读产物，结论交由后续 Verify 与 Settlement。\n"
              "【未解决】这些指标仅是计算代理，不能证明靶点活性或湿实验可合成性。")
    else:
        typed_reply = (f"【业务产物】{typed_audit} [bytes={typed_audit.stat().st_size}]\n"
                       "【执行动作】Event 执行冻结的类型化 paired/fold/guardrail 审计。\n"
                       "【真实发现】机器审计产物已生成，结论交由后续 Verify 与 Settlement。\n"
                       "【未解决】无。" if typed_audit else "")
    try:
        # (2026-10-22) execute 预算显式给足：默认 240s 只够一轮 LLM 调用，
        # read_file 回填后再调一轮必超时，导致"只读不写"空转。这里强制
        # 至少 900s（对齐问题55 action_execute 1400s 意图），让 read_file
        # 之后的 write 产物轮有足够时间。
        action_budget = int(getattr(ctx, "action_seconds", 0) or 0)
        budget = action_budget if action_budget >= 300 else 900
        reply = typed_reply or execute_task_with_budget(adapter, prompt, budget).strip()
    except (RuntimeError, TimeoutError) as exc:
        if re.search(r'final_audit|异质性.{0,12}审计|paired.{0,12}audit', request, re.I):
            audit = _deterministic_paired_audit(explicit_refs, work)
            if audit:
                reply = (f"【业务产物】{audit} [bytes={audit.stat().st_size}]\n"
                         "【执行动作】动作模型不可用；Event 执行冻结的类型化 paired/fold/guardrail 审计。\n"
                         "【真实发现】机器审计产物已生成，结论交由后续 Verify 与 Settlement。\n"
                         "【未解决】模型没有返回终态叙述。")
            else:
                raise
        else:
            audit = None
        if audit:
            recovered_checks = []
        else:
        # The bounded action runner can exhaust its final model turn after its
        # commands have already produced parseable business data.  Recover the
        # execution terminal from those machine receipts; scientific success
        # still belongs to outcome_verify/Settlement.  Other failures remain
        # failures and retain their original exception.
            from partner.runtime.artifact_checks import inspect_artifacts
            from partner.runtime.action_execution import _business_data_checks
            recovered_checks = inspect_artifacts(work)
            receipts = list((runtime_work / '.execution').glob('command_*.json'))
            successful_receipts = []
            for receipt in receipts:
                try:
                    row = json.loads(receipt.read_text())
                except (OSError, ValueError, TypeError):
                    continue
                if (row.get('executed') and not row.get('timed_out')
                        and row.get('exit_code') == 0):
                    successful_receipts.append(receipt)
            valid = _business_data_checks(recovered_checks)
            if not successful_receipts or not valid or not re.search(
                    r'budget exhausted|deadline exhausted', str(exc), re.I):
                raise
            reply = ('\n'.join(f"【业务产物】{row['path']} [bytes={row.get('bytes', 0)}]"
                               for row in valid[:20])
                     + '\n【执行动作】模型终端预算耗尽；Event 根据成功命令回执和可解析业务产物恢复执行终态。'
                     + '\n【真实发现】仅确认本 Event 产生了真实数据，目标结论由后续核验与 Settlement 裁决。'
                     + '\n【未解决】模型未返回最终叙述。')
    reply = re.sub(r"<(think|analysis)>.*?</\1>", "", reply,
                   flags=re.IGNORECASE | re.DOTALL).strip()
    if re.search(r"</?(think|analysis)>", reply, re.IGNORECASE):
        return {"ok": False, "status": "failed", "error": "project agent reasoning block was not closed",
                "failure_class": "model", "mechanism": "project_agent/unclosed_reasoning"}
    if not reply or reply.startswith("Task recorded:"):
        return {"ok": False, "status": "failed", "error": "project agent returned no executed result",
                "failure_class": "environment", "mechanism": "project_agent/no_execution"}
    # Sentinel guard (2026-10-19): __PARTNER_AGENT_STILL_RUNNING_OR_UNAVAILABLE__
    # is an internal placeholder meaning the action backend did NOT produce a
    # real result.  It must never settle a round as completed.  Both the
    # background path (event_worker) and this inline path enforce this.
    if ("STILL_RUNNING" in reply) or ("unavailable" in reply.lower()):
        return {"ok": False, "status": "failed",
                "error": "后台动作未返回真实执行结果（内部占位符：agent 未实际执行），本轮视为执行失败，禁止自我结算",
                "failure_class": "model", "mechanism": "project_agent/placeholder_result",
                "semantic_output": {"execution_status": "placeholder_result",
                                    "original_outcome": reply[:200]}}
    if workspace_root is not None:
        # A workspace task is not an isolated output dir; a full-tree snapshot
        # would be huge and owned_files() has a bounded budget.  Use the paths
        # execute declares in its reply as the artifact scope.
        after = {}
        changed = []
    else:
        after = _artifact_snapshot(work)
        changed = sorted(path for path, fingerprint in after.items()
                         if before.get(path) != fingerprint)
    violations = []
    if root_error:
        violations.append(root_error)
    if read_only and changed:
        violations.append("read-only frozen action modified or created business artifacts")
    if declared_root and any(not Path(path).is_relative_to(declared_root) for path in changed):
        violations.append("artifact written outside declared output root")
    contract = {
        "schema_version": 1,
        "decision_id": str(decision.get("decision_id") or ""),
        "frozen_content_hash": frozen_hash,
        "frozen_event_type": str(selected.get("event_type") or ""),
        "read_only": read_only,
        "required_output_root": str(declared_root) if declared_root else "",
        "runtime_work_root": str(runtime_work.resolve()),
        "actual_work_root": str(work.resolve()),
        "changed_paths": changed,
        "execution_started": True,
        "conformant": not violations,
        "violations": violations,
    }
    from partner.runtime.action_execution import write_json
    contract_path = runtime_work / "execution_contract.json"
    write_json(contract_path, contract)
    from partner.runtime.artifact_checks import owned_files
    files = [] if workspace_root is not None else [str(path) for path in owned_files(work)]
    # The execution narrative is runtime audit evidence, not a project mutation.
    # Keep it out of an explicitly declared project directory, especially for
    # read-only commitments.
    evidence_path = runtime_work / "执行结果.md"
    evidence_path.write_text(reply + "\n", encoding="utf-8")
    if str(evidence_path) not in files:
        files.append(str(evidence_path))
    if str(contract_path) not in files:
        files.append(str(contract_path))
    # 业务产物判定：抓 reply 中"【业务产物】<绝对路径>"声明，逐个 stat 校验。
    # deepseek-v4-pro 常幻觉"声明产出"但实际没跑命令，必须以文件系统为准。
    declared = []
    declared_goals: dict[str, str] = {}
    for line in reply.splitlines():
        if "业务产物" in line and "bytes=" in line:
            m = re.search(r"(/[^\s`\"'，。；;]+\.(?:json|txt|csv|pdb|py|sh|md|sdf|mol|npy|nii|png|svg))", line)
            if m and len(m.group(1)) <= 1024:
                declared.append(m.group(1))
                # v8：支持【业务产物】<path> [bytes=N] [goal=<对应本轮目标哪个方面>] 绑定
                gm = re.search(r"\[goal=([^\]]+)\]", line)
                if gm:
                    declared_goals[m.group(1)] = gm.group(1).strip()[:120]
    # Declarations are not evidence. Only this task's generated data and
    # recorded successful commands can establish an execution delta.
    from partner.runtime.artifact_checks import check_file, inspect_artifacts
    if workspace_root is not None:
        checks = [check_file(Path(path)) for path in declared if _safe_path_is_file(path)]
    else:
        checks = inspect_artifacts(work)
    from partner.runtime.domain_handoff import read_request
    handoff=read_request(work)
    receipts = list((runtime_work / '.execution').glob('command_*.json'))
    executed = bool(typed_reply) or any(json.loads(p.read_text()).get('exit_code') == 0 for p in receipts)
    def is_domain_artifact(row):
        """Exclude runtime/audit paperwork from project progress evidence."""
        path = Path(str(row.get('path') or ''))
        lowered = path.name.lower()
        if not row.get('valid') or '.execution' in path.parts:
            return False
        if lowered in {'execution_contract.json', '执行结果.md', 'checkpoint.json'}:
            return False
        if any(token in lowered for token in (
                'event_log', 'run_log', 'flow_graph', 'receipt', 'ack_wait')):
            return False
        return True
    domain_checks = [c for c in checks if is_domain_artifact(c)]
    artifact_files = [c['path'] for c in domain_checks]
    # (2026-10-30 P2 根因A修复·R17 实证) 正文直出落盘路径：typed_reply 为空、
    # 无 command 回执时，execute 直接把业务正文/产物写盘（L1183 执行结果.md、
    # 数据 CSV/JSON）。此时 executed 必须认"业务产物已真实落盘"，否则
    # business_delta=false → presentation.notification_decide 把 kind 判成
    # progress 且 notify=false → compose..send 全 skipped → 用户 15min 静默
    # （R17 flow_8d5c4cb 实证：只收到受理回执+PDF）。
    executed = executed or bool(artifact_files)
    for declared_path in declared:
        if _safe_path_is_file(declared_path) and declared_path not in files:
            files.append(declared_path)
    if workspace_root is not None and declared:
        # D12: a workspace task writes into the live project tree; changed_paths
        # must cover the artifacts it actually declared instead of staying [].
        changed = _declared_changed_paths(declared)
        for path in changed:
            if declared_root and not Path(path).is_relative_to(declared_root):
                violations.append("artifact written outside declared output root")
        contract["changed_paths"] = changed
        contract["conformant"] = not violations
        write_json(contract_path, contract)
    from partner.index.resource_catalog import ResourceCatalog
    catalog=ResourceCatalog(_workspace(ctx))
    for artifact in files:
        catalog.register(artifact,'artifact',str(params.get('job_id') or getattr(ctx,'job_id','') or ''),
                         {'flow_id':params.get('flow_id'),'project_id':params.get('project_id')})
    business_delta = bool(executed and artifact_files and contract["conformant"] and not read_only)

    ok = bool(contract["conformant"])
    
    # v2: 添加 goal_coverage 和 artifact_claims
    design = ((params.get('flow_outputs') or {}).get('design') or {}).get('semantic_output') or {}
    round_goal = design.get('round_goal', '')
    
    goal_coverage = []
    artifact_claims = []

    for file_path in files:
        file_type = 'unknown'
        if file_path.endswith('.json'):
            file_type = 'json'
        elif file_path.endswith('.md'):
            file_type = 'markdown'
        elif file_path.endswith('.py'):
            file_type = 'python'

        # v8：优先使用执行模型在【业务产物】行声明的 goal 绑定；只有业务数据产物
        # 才算覆盖（纯支持性文档/审计文件不算推进），无绑定则如实标"未明确绑定"。
        declared_goal = declared_goals.get(file_path, '')
        goal_aspect = declared_goal or '未明确绑定'
        if declared_goal:
            coverage_status = 'bound'
        elif file_path in artifact_files:
            coverage_status = 'unbound_artifact'
        else:
            coverage_status = 'supporting_doc'
        coverage_item = {
            'artifact': file_path,
            'goal_aspect': goal_aspect,
            'coverage_status': coverage_status
        }
        goal_coverage.append(coverage_item)
        
        claim = {
            'artifact': file_path,
            'claim': f'产出了 {file_type} 类型的文件',
            'evidence_requirement': '需要验证文件内容是否符合 round_goal',
            'verification_status': 'pending'
        }
        artifact_claims.append(claim)
    
    # (2026-10-25 问题83h) execute 禁止自产 PDF 报告：报告由呈现层 PDF flow
    # 统一生成（report_draft→pdf_render，含文献风格图与迭代史）。execute 内
    # LLM 自写的 .pdf 保留在磁盘但不再列为业务产物，避免中间轮/收尾轮把
    # execute 自写报告当附件投递、并与呈现层报告冲突。
    filtered_files = []
    for _fp in files:
        if Path(str(_fp)).suffix.lower() == '.pdf':
            continue
        filtered_files.append(_fp)
    files = filtered_files

    return {"ok": ok, "status": "completed" if ok else "failed",
            "error": "; ".join(violations), "summary": reply[:500],"requested_child_flow":handoff,
            "outcome": reply[:4000], "files": files, "evidence_refs": files,
            "business_delta": business_delta, "executed_capability": "project.agent_action",
            "semantic_output": {"result": reply, "files": files,
                                "business_delta": business_delta,
                                "execution_contract": contract,
                                "execution_contract_path": str(contract_path),
                                "artifact_count": len(artifact_files),
                                "artifact_checks":domain_checks, "all_artifact_checks":checks,
                                "command_receipts":[str(p) for p in receipts],
                                "declared_artifacts": declared,
                                "verified_artifacts": artifact_files,
                                "fabrication_detected": any(not _safe_path_is_file(p) for p in declared),
                                "goal_coverage": goal_coverage,
                                "artifact_claims": artifact_claims}}


def action_execute(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.routing import is_quick
    if is_quick(params) or params.get("inline_execute") is True:
        # Bounded flows (quick profile, research brief) must execute the action
        # synchronously: verify needs the real receipt in the same flow, and a
        # background hand-off would leave it waiting forever.
        return action_execute_inline(ctx, params)
    from partner.runtime.background_actions import BackgroundActions, TERMINAL
    # Fixture adapters remain synchronous for deterministic unit tests. All
    # production DirectAdapter actions use the durable process boundary.
    from partner.kernel.ports import direct_adapter_class

    if not isinstance(ctx.adapter, direct_adapter_class()):
        return action_execute_inline(ctx, params)
    # v5 无输入保护（2026-10-18）：本轮目标需要外部输入（找/检索/调研/精读论文文献）
    # 但既没有合格语料输入、也没有 source_retrieve 产出检索结果时，禁止空跑后台动作。
    # 空转根因：软编排缺检索节点 → corpus 0 合格 → execute 无工作对象仍跑 5 分钟 LLM。
    _fos = params.get('flow_outputs') or {}
    _round = ((_fos.get('round_design') or {}).get('semantic_output') or {})
    _goal = str(_round.get('round_goal') or '') + ' ' + str(params.get('request') or '')
    _eligible = ((_fos.get('input_eligibility') or {}).get('semantic_output') or {}).get('eligible_inputs') or []
    _src_out = (_fos.get('source_retrieve') or {}).get('semantic_output') or {}
    _src_rows = (_src_out.get('sources') or _src_out.get('results')
                 or _src_out.get('retrieved') or [])
    # (2026-10-30 v15) 机制级外部输入判定——替代 v12/v13/v14 词表启发式。
    # 词表猜"检索/文献/精读"必然误伤否定语境（"禁止用检索代替本地计算"）与
    # 探索性目标（"探索性去找新方法并跑本地数据"）。改为规划期结构化声明：
    # round_design.semantic_output.external_needed 是唯一权威信号——
    #   True   → 本轮明确需要外部资料；无合格语料且 source_retrieve 无结果时拦
    #   False/缺失 → 默认本地执行，绝不因目标文本含"检索/文献"字眼拦截
    # 已检索到真实语料（eligible/src_rows 非空）时始终放行（资料已到手，用得上）。
    _ext_declared = False
    try:
        _ext_declared = bool(((_fos.get('round_design') or {}).get('semantic_output') or {})
                             .get('external_needed'))
    except Exception:
        _ext_declared = False
    _has_real_corpus = bool(_eligible) or bool(_src_rows)
    if _ext_declared and not _has_real_corpus:
        return {"ok": False, "status": "failed", "error":
                "无输入源：本轮规划声明 external_needed=true（需要外部资料），但既无合格语料输入"
                "且 source_retrieve 未产出检索结果，禁止空跑 execute。请先确保 event_sequence "
                "包含 active_learning.source_retrieve 并真实抓取到语料。",
                "semantic_output": {"execution_status": "no_input_source",
                                    "missing_input": str(_goal)[:300]}}
    work = Path(_workspace(ctx)) / "state/event_runtime/work" / ctx.job_id / params["flow_id"]
    manager = BackgroundActions(_workspace(ctx))
    try:
        runtime = json.loads((Path(_workspace(ctx))/'config/partner_config.json').read_text()).get('runtime') or {}
        seconds = max(60, min(86400, int(runtime.get('background_action_seconds', 600))))
    except (OSError, ValueError, TypeError):
        seconds = 600
    seconds = int(((params.get('intent_contract') or {}).get('execution_constraints') or {}).get('action_seconds') or seconds)
    # (2026-10-12) Never starve the real execution: the frozen intent may set
    # a smaller budget, but the bounded action runner needs a floor large
    # enough to fetch/scan and produce a parseable business artifact.
    # (2026-10-28 提速) 默认 900s→600s、floor 600s→480s：qwen 云 API 单次
    # 2-3s，8 分钟足够完成指标计算/检索+落盘；缩短 execute 墙钟预算把单轮
    # 从 ~20-30min 压到 ~12-18min，超时也更早暴露。
    seconds = max(480, seconds)
    # (2026-10-27 问题84c-8 补齐) 后台动作路径与 action_execute_inline 同需
    # request 回退：续轮 job 的 execute 节点 params.request 为空（flow 模板
    # 未定义 request 键、_enqueue_followup 未把 next_goal 写入节点 params）
    # 时，execute prompt 的"用户目标"为空 → action_execution._force_local 判
    # False → LLM 自由发挥检索文件名（84c6e R2/R3 与 84c6f R2 四连实证）。
    # 回退 continuation.next_goal / round_plan.goal 注入 request，让本轮
    # 目标硬约束（MAE/RMSE 计算优先）与 _force_local 始终有真实锚点。
    _bg_req = str(params.get('request') or '')
    if not _bg_req:
        _bg_fos = params.get('flow_outputs') or {}
        _bg_con = ((_bg_fos.get('continuation') or {}).get('semantic_output') or {})
        _bg_req = str(_bg_con.get('next_goal') or _bg_con.get('next_actions') or '')
    if not _bg_req:
        _bg_rp = ((_bg_fos.get('round_plan') or {}).get('semantic_output') or {})
        _bg_req = str(_bg_rp.get('goal') or '')
    if _bg_req:
        params = {**params, 'request': _bg_req}
    row = manager.submit(f"{ctx.job_id}:{params['flow_id']}:{params['node_id']}",
        {k: str(getattr(ctx, k, "")) for k in ("workspace", "job_id", "project_id", "instance_id")},
        {**params, "action_work":str(work)}, seconds=seconds)
    # F2（单步前瞻，WorldEvolver 家族）：后台动作提交前记录预期效果
    # （来自 round_plan/design 任务级 expected_observation/done_when），
    # 动作返回后对照真实结果——单转移粒度的预测-观察对照。
    _sf_expected = ""
    _sf_checkable = ""
    try:
        _sf_rp = ((params.get('flow_outputs') or {}).get('round_plan') or {}).get('semantic_output') or {}

        def _sf_as_list(_v):
            if isinstance(_v, list):
                return _v
            return [] if _v in (None, '') else [str(_v)]

        def _sf_anchor(_text):
            # 产物描述是自然语言（「一个物理存在的、非空的 PDF 报告文件」），整串
            # 永远匹配不到真实路径；抽出文件名/专有词才能拿来做可核对锚点。
            _t = str(_text or '')
            _m = re.search(r'[\w\u4e00-\u9fff./\-]+\.(?:pdf|md|json|jsonl|csv|xlsx|png|txt|docx)',
                           _t, re.I)
            if _m:
                return _m.group(0)
            return ' '.join(re.findall(r'[A-Za-z][A-Za-z0-9_\-]{2,}', _t)[:3])

        # 单步前瞻的对象是"这一步 action 要留下什么"，不是本轮的项目级目标。
        # plan.selected 的 description/parameters 直接描述这个 action（含 path 等），
        # round_plan 的 goal 是整轮计划、常来自上轮遗留问题；拿它当 expected 会让
        # 每一步前瞻都判 mismatch（2026-11-05 实测 recall 仅 0.014）。
        _sf_plan = ((params.get('flow_outputs') or {}).get('plan') or {}).get('semantic_output') or {}
        _sf_sel = _sf_plan.get('selected') if isinstance(_sf_plan, dict) else None
        _sf_tasks = []
        if isinstance(_sf_sel, dict):
            _sf_desc = str(_sf_sel.get('description') or '').strip()
            _sf_params = _sf_sel.get('parameters') or {}
            _sf_art = (_sf_anchor(json.dumps(_sf_params, ensure_ascii=False))
                       or _sf_anchor(_sf_desc))
            if not _sf_desc and _sf_art:
                # planner 有时只给 event_type+parameters、不给 description；
                # 这时"执行什么、落到哪个路径"本身就是可核对的预期。
                _sf_desc = '执行 %s，产出/核对 %s' % (
                    str(_sf_sel.get('event_type') or _sf_sel.get('id') or '动作'),
                    _sf_art)
            if _sf_desc or _sf_art:
                _sf_tasks = [{'expected_observation': _sf_desc, 'artifact': _sf_art}]
        if not _sf_tasks:
            _sf_tasks = _sf_rp.get('tasks') or _sf_rp.get('leaves') or []
        # 兼容 round_plan 的真实结构：它产 flows[{goal,acceptance}]、acceptance_criteria、
        # expected_outputs，不产 tasks/leaves（历史 25 行空对空即此因）。
        if not isinstance(_sf_tasks, list) or not _sf_tasks:
            _sf_flows = _sf_rp.get('flows')
            if isinstance(_sf_flows, list) and _sf_flows:
                _sf_tasks = [{'expected_observation': str((f or {}).get('goal') or ''),
                              'artifact': ' | '.join(filter(None, (_sf_anchor(a) for a in
                                                     _sf_as_list((f or {}).get('acceptance'))[:2])))} 
                             for f in _sf_flows if isinstance(f, dict)]
        if not isinstance(_sf_tasks, list) or not _sf_tasks:
            _sf_acc = _sf_as_list(_sf_rp.get('acceptance_criteria'))
            _sf_out = _sf_as_list(_sf_rp.get('expected_outputs'))
            if _sf_acc or _sf_out:
                # 整轮验收条件/产物清单是最后可用的预期；再不行退到 round goal。
                # goal 是整轮目标，拿它比这一步会判失配——那是诚实的失配：planner
                # 确实没有给出这一步的预期。
                _sf_tasks = [{'expected_observation': (' | '.join(str(a) for a in _sf_acc[:2])
                                                       or str(_sf_rp.get('goal') or '')),
                              'artifact': ' | '.join(filter(None, (_sf_anchor(o) for o in _sf_out[:3])))}]
        if not isinstance(_sf_tasks, list) or not _sf_tasks:
            _sf_goal = str(_sf_rp.get('goal') or '')
            _sf_out2 = _sf_as_list(_sf_rp.get('expected_outputs'))
            if _sf_goal and _sf_out2:
                _sf_tasks = [{'expected_observation': _sf_goal,
                              'artifact': ' | '.join(filter(None, (_sf_anchor(o) for o in _sf_out2[:3])))}]
        if isinstance(_sf_tasks, list):
            for _t in _sf_tasks[:2]:
                if not isinstance(_t, dict):
                    continue
                _sf_expected += str(_t.get('expected_observation') or _t.get('done_when') or '') + " "
                _sf_checkable += str(_t.get('artifact') or _t.get('output_path')
                                     or _t.get('evidence') or '') + " "
    except Exception:
        _sf_expected, _sf_checkable = "", ""
    _sf_expected = _sf_expected.strip()
    _sf_checkable = _sf_checkable.strip()
    # F2 修复（2026-11-05）：此前 checkable_evidence 硬编码为空串、expected 取不到
    # 时也照写，导致账本 25 行 matched 恒为 true（空对空）。现在两项都必须有值，
    # 否则不写预测，只记一条 skipped 说明，让"没有前瞻"成为可见事实。
    if _sf_expected and _sf_checkable:
        try:
            from partner.evolution.single_step_foresight import record_foresight as sf_record
            sf_record(str(getattr(ctx, "workspace", "") or ""), str(row.get('task_id') or ""),
                      str(params.get('request') or '')[:200], _sf_expected,
                      checkable_evidence=_sf_checkable,
                      node_id=str(params.get('node_id') or ''),
                      flow_id=str(params.get('flow_id') or ''))
        except Exception:
            pass
    else:
        # 两项都空也必须留痕：否则"这个 flow 根本没产前瞻"和"前瞻写了但被吞掉"
        # 在账本上完全无法区分——这正是原来 25 行空对空能长期存在的原因。
        try:
            _sf_skip = (Path(str(getattr(ctx, "workspace", "") or "")) /
                        'state/application/calibration/single_step_foresight_skipped.jsonl')
            _sf_skip.parent.mkdir(parents=True, exist_ok=True)
            with open(_sf_skip, 'a', encoding='utf-8') as _sf_f:
                _sf_f.write(json.dumps({
                    'step_id': str(row.get('task_id') or ''),
                    'flow_id': str(params.get('flow_id') or ''),
                    'node_id': str(params.get('node_id') or ''),
                    'reason': ('no_expected_effect_in_plan'
                               if not _sf_expected else 'no_checkable_evidence_in_plan'),
                    'expected_chars': len(_sf_expected),
                    'checkable_chars': len(_sf_checkable),
                }, ensure_ascii=False) + chr(10))
        except Exception:
            pass
    if row['status'] not in TERMINAL:
        return {"ok":False, "status":"waiting", "background_task_id":row['task_id'],
                "summary":"已提交后台动作，等待真实执行回执"}
    result = manager.directory / row['task_id'] / 'result.json'
    if row['status'] in {'completed','failed'} and result.exists():
        output = json.loads(result.read_text())
        # Sentinel guard (2026-10-19): a background action that only returns
        # the internal progress sentinel (__PARTNER_AGENT_STILL_RUNNING_OR_
        # UNAVAILABLE__) has NOT performed real work — e.g. the underlying
        # LLM/bridge was loading or busy and the executor fell back to the
        # placeholder.  Treat it as a failure so the round can retry or be
        # reported as failed instead of silently settling a 0-evidence round.
        _outcome = str(output.get('outcome') or output.get('summary') or '')
        if (output.get('ok') and
                ('STILL_RUNNING' in _outcome or 'unavailable' in _outcome.lower()
                 or 'still running' in _outcome.lower())):
            output['ok'] = False
            output['error'] = ('后台动作未返回真实执行结果（内部占位符：agent 未实际执行），'
                               '本轮视为执行失败，禁止自我结算')
            semantic = output.setdefault('semantic_output', {})
            semantic.update(execution_status='placeholder_result',
                            error=output['error'],
                            original_outcome=_outcome[:200])
        if not output.get('ok'):
            checkpoint = work / '.execution/checkpoint.json'
            output['evidence_refs'] = list(dict.fromkeys((output.get('evidence_refs') or []) + [str(result), str(checkpoint)]))
            semantic = output.setdefault('semantic_output', {})
            semantic.update(execution_status='failed', working_dir=str(work),
                            error=output.get('error', ''), checkpoint=str(checkpoint))
        # 成功时 evidence_refs 往往只含 action 自报的字段；把工作目录里真实落盘的
        # 产物补进来，否则单步前瞻声明的锚点（.md/.pdf 文件名）永远查不到，
        # 判定会一律掉进 unverifiable——"前瞻有内容"仍然等于没验证。
        if output.get('ok'):
            try:
                _sf_products = sorted(
                    str(p) for p in Path(work).rglob('*')
                    if p.is_file() and p.suffix.lower() in
                    {'.md', '.pdf', '.json', '.jsonl', '.txt', '.csv', '.png'})[:8]
            except Exception:
                _sf_products = []
            if _sf_products:
                output['evidence_refs'] = list(dict.fromkeys(
                    list(output.get('evidence_refs') or []) + _sf_products))
        # F2（单步前瞻）：动作已返回，对照真实结果并沉淀失配教训。
        try:
            from partner.evolution.single_step_foresight import resolve_foresight as sf_resolve
            _sfr = sf_resolve(
                str(getattr(ctx, "workspace", "") or ""), str(row.get('task_id') or ""),
                str(output.get('outcome') or output.get('summary') or '')[:300],
                [str(r) for r in (output.get('evidence_refs') or [])],
                success=bool(output.get('ok')))
            if _sfr.get("matched") is False:
                semantic = output.setdefault('semantic_output', {})
                semantic["single_step_foresight"] = {
                    "matched": False,
                    "deviation": _sfr.get("deviation", ""),
                    "lesson": _sfr.get("lesson", ""),
                }
        except Exception:
            pass
        return output
    return {"ok":False, "status":"failed", "error":row.get('error') or 'background action failed',
            "evidence_refs":[str(manager.directory / row["task_id"] / "task.json")] + ([str(result)] if result.exists() else [])}


def input_consumption_verify(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Prove that the action consumed admitted inputs rather than nearby noise."""
    import hashlib
    from partner.runtime.action_execution import write_json
    eligible = ((((params.get('flow_outputs') or {}).get('input_eligibility') or {})
                 .get('semantic_output') or {}).get('eligible_inputs') or [])
    frozen = {str(row.get('path')): str(row.get('sha256') or '') for row in eligible
              if isinstance(row, dict) and row.get('path')}
    work_value = str(getattr(ctx, 'working_dir', '') or '').strip()
    work = (Path(work_value) if work_value else
            Path(_workspace(ctx)) / 'state/event_runtime/work' /
            str(getattr(ctx, 'job_id', 'project')))
    # The executor's working dir is <job>/<flow_id>/ (see action_execute), so
    # the declaration may land under the flow subdirectory while the audit
    # resolves <job>/ itself.  Probe the known layouts in order, then fall
    # back to the first declaration found under the job dir.
    declared_path = work / 'input_consumption.json'
    if not declared_path.is_file():
        flow_id = str(params.get('flow_id') or '').strip()
        if flow_id:
            candidate = work / flow_id / 'input_consumption.json'
            if candidate.is_file():
                declared_path = candidate
    if not declared_path.is_file():
        for candidate in sorted(work.glob('**/input_consumption.json')):
            declared_path = candidate
            break
    declared = {}
    if declared_path.is_file():
        try:
            declared = json.loads(declared_path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            declared = {}
    rows = declared.get('consumed_inputs') if isinstance(declared, dict) else []
    if not isinstance(rows, list):
        rows = []
    verified, rejected = [], []
    hash_index = {str(h): p for p, h in frozen.items() if h}
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_path = str(row.get('path') or '')
        path = Path(raw_path)
        declared_hash = str(row.get('sha256') or '')
        expected = frozen.get(raw_path)
        if not expected or not path.is_file():
            # The executor may declare the consumed path using a different
            # copy/location of the same admitted content (e.g. a re-located
            # transfer file whose body still names the original job path).
            # Accept it when the declared content hash matches a frozen
            # admission exactly; the admission contract is about the content,
            # not the path spelling.
            if declared_hash and declared_hash in hash_index:
                try:
                    actual = hashlib.sha256(path.read_bytes()).hexdigest()
                except OSError:
                    actual = ''
                if actual == declared_hash:
                    verified.append({
                        'path': raw_path,
                        'normalized_to': hash_index[declared_hash],
                        'sha256': actual,
                        'purpose': str(row.get('purpose'))[:500],
                        'content_match': True,
                    })
                    continue
            rejected.append({'path': raw_path, 'reason': 'not an admitted current-round input'})
            continue
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected or declared_hash != expected:
            rejected.append({'path': raw_path, 'reason': 'hash does not match frozen admission'})
            continue
        if not str(row.get('purpose') or '').strip():
            rejected.append({'path': raw_path, 'reason': 'missing consumption purpose'})
            continue
        verified.append({'path': raw_path, 'sha256': actual,
                         'purpose': str(row.get('purpose'))[:500]})
    # External-source learning consumption: a round may legitimately consume
    # live-fetched external sources (arXiv / GitHub / docs) that are NOT part
    # of the local frozen corpus.  A declared source_url + content_hash +
    # local_path, whose hash matches the file on disk, counts as valid
    # consumption so active-learning rounds are not rejected just because the
    # consumed content came from outside the local admission list.
    external_verified, external_rejected = [], []
    for row in rows:
        if not isinstance(row, dict):
            continue
        src = str(row.get('source_url') or '').strip()
        local = str(row.get('local_path') or '').strip()
        chash = str(row.get('content_hash') or '').strip()
        if not (src.startswith(('http://', 'https://', 'arxiv://', 'github:')) and local and chash):
            continue
        path = Path(local)
        if not path.is_file():
            external_rejected.append({'source_url': src, 'local_path': local,
                                      'reason': 'local copy missing'})
            continue
        try:
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            actual = ''
        if actual != chash:
            external_rejected.append({'source_url': src, 'local_path': local,
                                      'reason': 'content hash mismatch'})
            continue
        external_verified.append({'source_url': src, 'local_path': local,
                                  'sha256': actual,
                                  'purpose': str(row.get('purpose'))[:500],
                                  'source_consumed': True})
    request = str((params.get('intent_contract') or {}).get('original_request') or
                  params.get('request') or '')
    corpus_required = bool(re.search(
        r'论文|文献|内容|来源|corpus|paper|literature|source', request, re.I))
    valid = (bool(verified) or bool(external_verified)) if corpus_required else (
        bool(verified) or bool(external_verified) or not frozen)
    value = {
        'consumption_valid': valid,
        'corpus_required': corpus_required,
        'eligible_count': len(frozen),
        'verified_consumed_inputs': verified,
        'external_consumed_inputs': external_verified,
        'rejected_consumption_claims': rejected,
        'rejected_external_claims': external_rejected,
        'receipt_path': str(declared_path),
        'rule': ('an admitted path, matching frozen hash and declared purpose is required for corpus claims; '
                 'live-fetched external sources with a matching content hash also count as valid consumption'),
    }
    audit_path = work / 'input_consumption_audit.json'
    write_json(audit_path, value)
    return {
        'ok': True, 'status': 'completed', 'semantic_output': value,
        'evidence_refs': [str(audit_path)] + ([str(declared_path)] if declared_path.is_file() else []),
        'summary': ('已验证实际消费的准入输入或外部来源' if valid else
                    '执行未证明消费任何准入输入或外部来源，科学主张将被拒绝'),
    }


def _drill_semantic_for_checks(node_out: dict[str, Any]) -> dict[str, Any]:
    """递归下钻事件输出，直到找到含 artifact_checks 的 semantic_output 层。

    background action（action_execute 走 manager.submit）的 execute 输出可能
    多层嵌套 semantic_output（r7 实机：ex['semantic_output']['semantic_output']
    ['artifact_checks']），outcome_verify 若只取一层会判 evidence=[]，导致
    "真干活却被 verify 判空"的契约断链（问题 31 断点A）。
    """
    seen = 0
    sem = node_out
    while isinstance(sem, dict) and seen < 8:
        if sem.get('artifact_checks'):
            return sem
        nxt = sem.get('semantic_output')
        if not isinstance(nxt, dict):
            break
        sem = nxt
        seen += 1
    return sem if isinstance(sem, dict) else {}


def outcome_verify(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    from partner.runtime.artifact_checks import check_file
    sem = prior.get('semantic_output') or {}
    # The execute node is the actual producer of artifact_checks; the
    # consumption-audit node that immediately precedes this verify in the flow
    # chain does not carry them.  Fall back to the execute output so evidence
    # is never silently empty, which would reject every round as unverified.
    if not sem.get('artifact_checks'):
        executed = ((params.get('flow_outputs') or {}).get('execute') or {})
        execute_sem = _drill_semantic_for_checks(executed)
        if execute_sem.get('artifact_checks'):
            sem = execute_sem
    _early_contract = params.get('intent_contract') if isinstance(params.get('intent_contract'), dict) else {}
    _early_request = str(_early_contract.get('original_request') or params.get('request') or '')
    _file_task_early = bool(re.search(
        r"当前工作区|工作区根目录|当前目录|根目录|新建.{0,8}文件|创建.{0,8}文件|列出.{0,8}条目|"
        r"README|workspace root|current workspace|create.{0,20}file|list.{0,20}(entries|directory)|write.{0,20}file",
        _early_request, re.IGNORECASE))
    _raw_checks = sem.get('artifact_checks') if isinstance(sem.get('artifact_checks'), list) else []
    if _file_task_early and not _raw_checks:
        _raw_checks = (sem.get('all_artifact_checks') if isinstance(sem.get('all_artifact_checks'), list) else [])
        if not _raw_checks:
            _declared = sem.get('declared_artifacts') if isinstance(sem.get('declared_artifacts'), list) else []
            _raw_checks = [{'path': str(path)} for path in _declared]
    evidence = []
    _readable_suffixes = {'.md', '.markdown', '.txt', '.json', '.yaml', '.yml',
                          '.py', '.csv', '.tsv', '.html', '.xml'}
    for row in _raw_checks:
        if not isinstance(row, dict) or not row.get('path'):
            continue
        path = str(row.get('path'))
        if _file_task_early and _safe_path_is_file(path) and Path(path).suffix.lower() in _readable_suffixes:
            check = check_file(Path(path))
            check['valid'] = True
            evidence.append(check)
        elif row.get('valid') and _safe_path_is_file(path):
            evidence.append(check_file(Path(path)))
    expected = {str(row.get('path')): row.get('sha256')
                for row in _raw_checks if isinstance(row, dict) and row.get('path')}
    previous_hashes = set((params.get('intent_contract') or {}).get('previous_artifact_hashes') or [])
    import hashlib
    for attachment in params.get('attachments') or []:
        raw_attachment = str(attachment.get('path') if isinstance(attachment, dict) else attachment)
        if not _safe_path_is_file(raw_attachment):
            continue
        path = Path(raw_attachment)
        if path.is_file():
            with path.open('rb') as handle:
                previous_hashes.add(_file_sha256(handle))

    novel = any(row.get('sha256') not in previous_hashes for row in evidence)
    foreign_job_refs = []
    if _fresh_first_round(params):
        current = str(getattr(ctx, 'job_id', ''))
        for row in evidence:
            path = Path(row['path'])
            if path.suffix.lower() not in ('.json', '.jsonl', '.md', '.py', '.txt'):
                continue
            try:
                text = path.read_text(errors='replace')[:200000]
            except OSError:
                continue
            foreign_job_refs.extend(ref for ref in re.findall(
                r'/state/event_runtime/work/(job_[A-Za-z0-9]+)', text) if ref != current)
    contract = sem.get("execution_contract") if isinstance(sem.get("execution_contract"), dict) else {}
    contract_required = prior.get("executed_capability") == "project.agent_action"
    contract_ok = bool(contract.get("conformant")) if contract_required else True
    required_root = Path(str(contract.get("required_output_root"))).resolve() if contract.get("required_output_root") else None
    root_ok = (not required_root or all(Path(row["path"]).resolve().is_relative_to(required_root)
                                       for row in evidence))
    scientific_contract_violations = _matched_split_violations(params, evidence)
    # Provenance gate: an artifact that explicitly declares itself to be a
    # simulated / derived / placeholder value is not a real execution result.
    # Without this gate the round-3 style "coverage derived from history, not
    # a real pytest run" artifacts were verified as genuine progress, which
    # is exactly the empty spinning the user observed. Content markers are
    # checked, not just file existence or hash match.
    _SIMULATED_MARKERS = (
        'simulated', 'mock data', 'mock_data', 'placeholder', '推导值',
        '模拟值', '模拟数据', '模拟生成', '基于历史数据推导', '模拟推导',
        '非真实动态插桩', '未实际运行', '非实测', '并非真实',
    )
    provenance_suspected = []
    for row in evidence:
        try:
            text = Path(row['path']).read_text(errors='replace')[:200000].lower()
        except OSError:
            text = ''
        hits = [m for m in _SIMULATED_MARKERS if m in text]
        if hits:
            provenance_suspected.append({'path': row['path'], 'markers': hits[:6]})
    # (2026-10-26 问题84)：任务达成校验。execute 产物若显式声明 blocked/无法计算/
    # 核心指标为空（如 internal_mae=null 的 blocked_no_input_data 状态），说明本轮
    # 没有完成用户目标——不得算 execution_verified，否则 settlement 会错误 supported、
    # 整轮"成功"结束而任务从未完成（84e 实证）。只有"产出了真实文件"不算完成。
    _BLOCKED_MARKERS = (
        'blocked_no_input_data', 'cannot compute', 'cannot_compute',
        '无法计算', '数据不可访问', 'no input data', 'no_input_source',
        'insufficient input', 'input missing', 'missing input', 'null"',
        '"status": "blocked', 'mean_shift_correction_applied": false',
    )
    _METRIC_HINTS = ('mae', 'rmse', 'metric', '指标', 'prediction', '预测',
                     'accuracy', 'correlation', '泛化', '评估', 'evaluate')
    _goal_blocked = False
    for row in evidence:
        try:
            _txt = Path(row['path']).read_text(errors='replace')[:200000].lower()
        except OSError:
            continue
        _hit_marker = any(m in _txt for m in _BLOCKED_MARKERS)
        _hit_metric = any(k in _txt for k in _METRIC_HINTS)
        if _hit_marker and _hit_metric:
            _goal_blocked = True
            break
    contract_params = params.get('intent_contract') if isinstance(params.get('intent_contract'), dict) else {}
    _request_text = str(contract_params.get('original_request') or params.get('request') or '')
    _file_task = _file_task_early or bool(re.search(
        r"当前工作区|工作区根目录|当前目录|根目录|新建.{0,8}文件|创建.{0,8}文件|列出.{0,8}条目|"
        r"README|workspace root|current workspace|create.{0,20}file|list.{0,20}(entries|directory)|write.{0,20}file",
        _request_text, re.IGNORECASE))
    # (2026-12-22 user report) Read-only requests ("看看…/读一下…/总结…") are
    # answered by the answer itself.  Judging them with the write-task evidence
    # gate (new artifact + business_delta) forced every such reply to end with
    # "未获得可验证的业务数据，不计为推进" + "本次运行没有登记产物".
    from partner.routing import request_is_read_only
    _execute_out = ((params.get('flow_outputs') or {}).get('execute') or {})
    if not isinstance(_execute_out, dict):
        _execute_out = {}
    _read_request = request_is_read_only(_request_text)
    _read_answer = str(_execute_out.get('outcome') or _execute_out.get('summary')
                       or sem.get('result') or '').strip()
    _unparsed_call_markers = ('\uff5c\uff5cDSML\uff5c\uff5c', '</invoke>', '</parameter>',
                              '<invoke ', '<parameter ', 'to=project.', 'function_calls')
    read_task_verified = bool(
        _read_request
        and str(_execute_out.get('status') or 'completed') == 'completed'
        and _execute_out.get('ok', True) is not False
        and _read_answer
        and not any(marker in _read_answer for marker in _unparsed_call_markers)
    )
    _file_evidence = [row for row in evidence
                      if Path(str(row.get('path') or '')).suffix.lower()
                      in {'.md', '.markdown', '.txt', '.json', '.yaml', '.yml'}]
    file_task_verified = bool(
        _file_task and _file_evidence and novel and contract_ok and root_ok
        and not foreign_job_refs and not scientific_contract_violations
        # File-task verification is about the produced document existing and
        # matching its hash.  Limitation text such as "未运行项目" is not a
        # simulated measured result and must not invalidate a file task.
        and all(row['valid'] and row['sha256'] == expected.get(row['path'])
                for row in _file_evidence))
    execution_verified = read_task_verified or file_task_verified or bool(
        sem.get('business_delta') and evidence and novel and contract_ok and root_ok
        and not foreign_job_refs and not scientific_contract_violations
        and not provenance_suspected and not _goal_blocked and all(
            row['valid'] and row['sha256'] == expected.get(row['path']) for row in evidence))
    contract_params = params.get('intent_contract') if isinstance(params.get('intent_contract'), dict) else {}
    eligibility = contract_params.get('input_eligibility') if isinstance(
        contract_params.get('input_eligibility'), dict) else {}
    if not eligibility:
        eligibility = ((((params.get('flow_outputs') or {}).get('input_eligibility') or {})
                        .get('semantic_output')) or {})
    corpus_required = bool(re.search(
        r'论文|文献|语料|综述|期刊|教材|paper|literature|corpus|检索|查阅',
        str(contract_params.get('original_request') or params.get('request') or ''), re.I))
    consumption = ((((params.get('flow_outputs') or {}).get('input_consumption') or {})
                    .get('semantic_output')) or {})
    corpus_eligible = ((eligibility.get('corpus_ready') is True
                        and consumption.get('consumption_valid') is True)
                       if corpus_required else True)
    # (2026-10-30 P2 根因B修复·R17 实证) corpus_required 旧词表含"内容|来源|
    # source"，把"数据来源/内容分析"这类口径描述误判成语料检索需求 → required=
    # True → eligible=False → verify fail_layer=input_eligibility（R17 实判）。
    # 收窄为真正表达"外部资料检索"的词。另有兜底：任务声明要语料但 execute
    # 已用本地数据/项目数据根真实产出业务结果（evidence 含 domain 数值产物）
    # 时，视为输入已就地消费，不因"没跑外部检索"误伤结算。
    if corpus_required and not corpus_eligible:
        _local_consumed = any(
            Path(str(row.get('path') or '')).suffix.lower() in ('.csv', '.json', '.jsonl', '.npy', '.nii')
            and row.get('valid') for row in evidence)
        if _local_consumed:
            corpus_eligible = True
    adequacy = ((((params.get('flow_outputs') or {}).get('input_adequacy') or {})
                .get('semantic_output')) or {})
    metric_protocol_ready = adequacy.get('adequate_for_declared_metrics') is not False
    comparison_required = bool(contract_params.get('comparison_required'))
    if not comparison_required:
        comparison_required = bool(((((params.get('flow_outputs') or {}).get('design') or {})
                                     .get('semantic_output')) or {}).get('comparison_required'))
    matched = _learning_matched_evidence(ctx, params, evidence)
    comparison_complete = bool(matched) or not comparison_required
    scientific_claim_supported = bool(execution_verified and corpus_eligible
                                      and metric_protocol_ready and comparison_complete)
    from partner.runtime.implementation_evidence import inspect_implementations
    implementations = inspect_implementations(prior.get("files") or [])
    learning_matched = matched
    layers = {
        'execution_verified': execution_verified,
        'artifact_verified': bool(evidence and all(row.get('valid') for row in evidence)),
        'input_eligible': corpus_eligible,
        'metric_protocol_ready': metric_protocol_ready,
        'comparison_complete': comparison_complete,
        'scientific_claim_supported': scientific_claim_supported,
        'file_task_verified': file_task_verified,
        'read_task_verified': read_task_verified,
        'task_kind': ('read_task' if _read_request else
                      ('file_task' if _file_task else 'result_task')),
    }
    
    # v2: 添加 verdict_report
    fail_layer = None
    missing_evidence = []
    next_round_fix = []

    # v8（断点A）：execution 层失败时把真实子条件写进归因，替代笼统"执行未通过验证"，
    # 让下一轮 execute 读到 gap_report 就能知道缺什么（r7 01/04 均死于"未获得可验证业务数据"
    # 但 gap 里只有笼统文案，execute 无从修）。
    if not execution_verified:
        _sub_failures = []
        if _goal_blocked:
            fail_layer = 'goal_blocked'
            missing_evidence.append('任务核心指标未产出——本轮产物显式声明 blocked/无法计算或指标为空')
            next_round_fix.append(
                '下一轮必须读取真实项目数据完成核心指标计算（如按 test_source 分内部/外部计算 MAE/RMSE），'
                '不得再产出 blocked/空指标状态文件')
        if not sem.get('business_delta'):
            _sub_failures.append('execute 未声明业务增量（business_delta=false）——未产出数据型业务产物或产物被判定非业务')
        if not evidence:
            _sub_failures.append('artifact_checks 为空或全部无效——execute 未声明可验证产物路径，或产物路径/哈希不通过')
        elif not novel:
            _sub_failures.append('产物哈希与历史重复——本轮没有新产出')
        if not contract_ok:
            _sub_failures.append('execution_contract 未 conformant（violations 非空）')
        if not root_ok:
            _sub_failures.append('产物落在声明的输出根目录之外')
        if foreign_job_refs:
            _sub_failures.append(f'产物引用其他 Job 路径（{len(foreign_job_refs)} 处）')
        if provenance_suspected:
            _sub_failures.append('产物内容含模拟/占位/推导标记，不能作为真实执行证据')
        if scientific_contract_violations:
            _sub_failures.append('配对/防泄漏科学合约违规')
        if provenance_suspected:
            fail_layer = 'provenance'
            missing_evidence.append('产物声明为模拟/推导值，不能视为真实执行证据')
            next_round_fix.append('对声明为模拟的指标执行真实运行（如真实 pytest 插桩）后再主张推进')
        else:
            fail_layer = 'execution'
            missing_evidence.extend(_sub_failures or ['执行未通过验证'])
            next_round_fix.extend(
                ('确保 execute 产出真实数据型业务产物并在【业务产物】行声明路径+bytes+goal 绑定，'
                 '产物须为本轮新建且位于本 Job 工作目录，不含模拟/占位标记') if not _sub_failures else
                [('修复上述缺口：' + '；'.join(_sub_failures))])
        if not layers.get('artifact_verified') and fail_layer in ('provenance', 'execution') and evidence:
            fail_layer = 'artifact'
            missing_evidence.append('产物验证失败')
            next_round_fix.append('检查产物完整性和哈希值')
        elif not layers.get('input_eligible'):
            fail_layer = 'input_eligibility'
            missing_evidence.append('输入资格不符')
            next_round_fix.append('重新筛选符合资格的输入')
        elif not layers.get('metric_protocol_ready'):
            fail_layer = 'metric_protocol'
            missing_evidence.append('指标协议未就绪')
            next_round_fix.append('完善指标定义和计算方法')
        elif not layers.get('comparison_complete'):
            fail_layer = 'comparison'
            missing_evidence.append('比较未完成')
            next_round_fix.append('完成 baseline 和 candidate 的比较')
        elif not layers.get('scientific_claim_supported'):
            fail_layer = 'scientific_claim'
            missing_evidence.append('科学主张未获支持')
            next_round_fix.append('提供更充分的证据支持主张')
    
    progress_note = '本轮无显著进展'
    if evidence:
        progress_note = f'本轮验证了 {len(evidence)} 个产物'
    if read_task_verified:
        progress_note = '本轮完成只读阅读并给出回答'
    
    # Gap ledger: persist the round's unmet requirements as a durable file so
    # the next round's design MUST consume it (gap-driven iteration).
    from partner.runtime.action_execution import write_json as _wj
    gap_path = Path(getattr(ctx, 'working_dir', _workspace(ctx) + '/state/event_runtime/work/' + str(getattr(ctx, 'job_id', '')))) / 'gap_report.json'
    gap_rows = []
    for g in missing_evidence:
        gap_rows.append({'gap': str(g), 'kind': str(fail_layer or 'evidence'),
                         'resolution_required_by_next_round': True})
    for fix in next_round_fix:
        gap_rows.append({'gap': str(fix), 'kind': 'next_round_fix',
                         'resolution_required_by_next_round': True})
    if gap_rows:
        try:
            _wj(gap_path, {'round_gaps': gap_rows, 'fail_layer': fail_layer,
                           'verified': execution_verified,
                           'produced_at': getattr(ctx, 'started_at', '') or ''})
        except Exception:
            pass
    verdict_report = {
        'fail_layer': fail_layer,
        'missing_evidence': missing_evidence,
        'next_round_fix': next_round_fix,
        'progress_note': progress_note,
        'progress_since_last_round': len(evidence),
        'gap_report_path': str(gap_path) if gap_rows else '',
    }
    # provenance is part of the layer report so downstream iteration_decide /
    # report draft can explain in user language why the round was not counted.
    layers['provenance_verified'] = not provenance_suspected
    layers['provenance_suspected'] = provenance_suspected
    
    return {"ok": True, "status": "completed", "business_delta":execution_verified,
            "semantic_output":{"verified":execution_verified, "scientific_claim_supported": scientific_claim_supported,
                "task_kind": ('read_task' if _read_request else
                              ('file_task' if _file_task else 'result_task')),
                "file_task_verified": file_task_verified,
                "read_task_verified": read_task_verified,
                "verification_layers": layers, "evidence":evidence, "implementation_evidence":implementations,
                "execution":sem, "new_content":novel,
                "execution_contract": contract, "execution_contract_ok": contract_ok,
                "input_consumption": consumption,
                "input_adequacy": adequacy,
                "required_output_root_ok": root_ok,
                "provenance_violations": sorted(set(foreign_job_refs)),
                "scientific_contract_violations": scientific_contract_violations,
                "learning_matched_evidence": learning_matched,
                "limitation":"执行与产物核验不等于输入合格、比较完成或科学主张成立", "verdict_report": verdict_report},
            "evidence_refs":[r['path'] for r in evidence if r['valid']],
            "summary":("只读任务已完成（已读取并作答，无需登记产物）" if read_task_verified else
                       "文件任务已完成并通过核验" if file_task_verified else
                       "科学主张已通过分层核验" if scientific_claim_supported else
                       "执行产物已核验，但输入资格、匹配比较或科学主张仍未通过")
                      if execution_verified else "未获得可验证的业务数据，不计为推进"}


def _learning_matched_evidence(ctx: Any, params: dict[str, Any], evidence: list[dict[str, Any]]) -> dict[str, Any]:
    """Project comparison projection used by the later learning settlement.

    Two acceptance modes (2026-10-10):
    A. Learning-consumption mode: the round's real artifacts physically touch
       a transfer_map target_component from the active-learning handoff (the
       transfer_mapping.json / learning_handoff.json produced earlier in this
       same job).  This is what makes external-source learning count as a
       real advance even when the target is a code-quality/architecture
       change without an RMSE comparison.
    B. RMSE-comparison mode (legacy): a verified JSON comparison artifact.
    This Event only projects measured values; it does not let an LLM award
    improvement.
    """
    contract = params.get('intent_contract') if isinstance(params.get('intent_contract'), dict) else {}
    job_id = str(getattr(ctx, 'job_id', '') or '')
    ws = Path(str(getattr(ctx, 'workspace', '') or ''))
    # ---- Mode A: learning consumption -------------------------------------
    handoff_candidates = []
    h1 = Path(str(contract.get('learning_handoff_path') or ''))
    if h1.is_file():
        handoff_candidates.append(h1)
    h2 = ws / 'state/event_runtime/work' / job_id / 'transfer_mapping.json'
    if h2.is_file():
        handoff_candidates.append(h2)
    h3 = ws / 'state/event_runtime/work' / job_id / 'learning_handoff.json'
    if h3.is_file():
        handoff_candidates.append(h3)
    target_hints: list[str] = []
    for hpath in handoff_candidates:
        try:
            data = json.loads(hpath.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            continue
        maps = (data.get('transfer_map') if isinstance(data, dict) else None) or []
        for row in maps if isinstance(maps, list) else []:
            tgt = str(row.get('target_component') or '')
            if tgt:
                target_hints.append(tgt)
        cand = data.get('candidate') if isinstance(data, dict) else None
        if isinstance(cand, dict):
            for key in ('target_component', 'target_files', 'files'):
                val = cand.get(key)
                if isinstance(val, str) and val:
                    target_hints.append(val)
                elif isinstance(val, list):
                    target_hints.extend(str(v) for v in val if v)
    _receipt_only = re.compile(r'(?:input[_\-]?consumption|consumption|eligible|eligibility|verification|verify|receipt|ack|manifest)[^/\\]*\.json$', re.I)
    if target_hints:
        hint_basenames = set()
        for hint in target_hints:
            name = Path(str(hint)).name
            if name:
                hint_basenames.add(name)
            hint_basenames.add(str(hint))
        receipt_hits = []
        for row in evidence:
            if not row.get('valid'):
                continue
            path = Path(str(row.get('path') or ''))
            if not path.is_file():
                continue
            name = path.name
            if not any(hint in str(path) or hint == name
                       for hint in hint_basenames if hint):
                continue
            # 2026-10-10 substantive gate: a consumption/eligibility receipt is
            # NOT a real learning outcome.  Only count artifacts that change or
            # produce actual work product (source, data, docs, metrics).
            if _receipt_only.search(str(path)):
                receipt_hits.append(str(path))
                continue
            return {'consumed': True, 'mode': 'learning_consumption',
                    'handoff_ref': str(h2 if h2.is_file() else (h3 if h3.is_file() else h1)),
                    'evidence_path': str(path),
                    'matched_targets': sorted(hint_basenames)[:8],
                    'substantive': True}
        if receipt_hits:
            return {'consumed': False, 'mode': 'learning_consumption',
                    'handoff_ref': str(h2 if h2.is_file() else (h3 if h3.is_file() else h1)),
                    'evidence_path': receipt_hits[0],
                    'matched_targets': sorted(hint_basenames)[:8],
                    'substantive': False,
                    'reason': '只有消费回执/合规证明命中学习目标，无实质产物；学习尚未落地为真实改动'}
    # ---- Mode B: RMSE comparison (legacy) ----------------------------------
    handoff_path = Path(str(contract.get('learning_handoff_path') or ''))
    if not handoff_path.is_file():
        return {}
    if job_id and 'job_' in str(handoff_path) and job_id not in str(handoff_path):
        return {}
    for row in evidence:
        path = Path(str(row.get('path') or ''))
        if not row.get('valid') or path.suffix.lower() != '.json' or not path.is_file():
            continue
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(value, dict):
            continue
        baseline = value.get('baseline_test_rmse', value.get('baseline_rmse'))
        candidate = value.get('candidate_test_rmse', value.get('candidate_rmse'))
        if candidate is None and baseline is not None and 'candidate' in path.name.lower():
            candidate = value.get('test_rmse')
        if baseline is None and isinstance(value.get('baseline'), dict):
            baseline = value['baseline'].get('test_rmse', value['baseline'].get('rmse'))
        if candidate is None and isinstance(value.get('candidate'), dict):
            candidate = value['candidate'].get('test_rmse', value['candidate'].get('rmse'))
        if baseline is None or candidate is None:
            continue
        try:
            baseline_f, candidate_f = float(baseline), float(candidate)
        except (TypeError, ValueError):
            continue
        improved = bool(value.get('rmse_improved', candidate_f < baseline_f))
        return {'baseline': baseline_f, 'candidate': candidate_f,
                'effect': baseline_f - candidate_f, 'improved': improved,
                'metric': 'test_rmse', 'comparison_ref': str(path),
                'learning_handoff_ref': str(handoff_path)}
    return {}


def _matched_split_violations(params: dict[str, Any], evidence: list[dict[str, Any]]) -> list[str]:
    """Fail closed when a later matched-comparison round changes explicit rows.

    This is deliberately narrow: it activates only for round > 1 whose frozen
    blueprint requires the same/frozen split, and only when the source CSV has
    an explicit split/fold/partition column.  In that case a candidate
    prediction table must identify exactly the frozen test rows.  Replaying a
    random splitter with the same seed is not equivalent evidence.
    """
    import csv
    from collections import Counter

    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    blueprint = contract.get("round_blueprint") if isinstance(contract.get("round_blueprint"), dict) else {}
    try:
        round_number = int(blueprint.get("round_number") or 0)
    except (TypeError, ValueError):
        round_number = 0
    frozen_text = json.dumps(blueprint, ensure_ascii=False).lower()
    requires_match = bool(re.search(
        r"(?:相同|同一|冻结|复用).{0,20}(?:split|fold|分组|划分)|(?:same|frozen|reuse).{0,20}(?:split|fold)",
        frozen_text, re.I))
    if round_number <= 1 or not requires_match:
        return []
    paths = [Path(str(row.get("path") or "")) for row in evidence if row.get("valid")]
    csv_paths = [p for p in paths if p.suffix.lower() == ".csv" and p.is_file()]
    split_source = None
    source_rows: list[dict[str, str]] = []
    split_key = ""
    for path in csv_paths:
        try:
            with path.open(newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.DictReader(handle))
        except (OSError, csv.Error, UnicodeDecodeError):
            continue
        if not rows:
            continue
        key = next((name for name in rows[0] if name.lower() in
                    {"split", "fold", "partition", "subset", "set"}), "")
        if key and any(str(row.get(key, "")).lower() in {"test", "holdout"} for row in rows):
            split_source, source_rows, split_key = path, rows, key
            break
    if split_source is None:
        return []
    predictions = [p for p in csv_paths if p != split_source and re.search(
        r"candidate|prediction|predictions|预测", p.name, re.I)]
    if not predictions:
        return ["frozen split has explicit labels but no candidate prediction rows identify the evaluated samples"]
    expected_rows = [row for row in source_rows
                     if str(row.get(split_key, "")).lower() in {"test", "holdout"}]
    for prediction in predictions:
        try:
            with prediction.open(newline="", encoding="utf-8-sig") as handle:
                actual_rows = list(csv.DictReader(handle))
        except (OSError, csv.Error, UnicodeDecodeError):
            continue
        if not actual_rows:
            continue
        actual_split_key = next(
            (
                name
                for name in actual_rows[0]
                if name.lower() in {"split", "fold", "partition", "subset", "set"}
            ),
            "",
        )
        if actual_split_key and any(
            str(row.get(actual_split_key, "")).strip().lower() in {"test", "holdout"}
            for row in actual_rows
        ):
            actual_rows = [
                row
                for row in actual_rows
                if str(row.get(actual_split_key, "")).strip().lower() in {"test", "holdout"}
            ]

        source_fields = set(expected_rows[0]) - {split_key}
        actual_fields = set(actual_rows[0]) - ({actual_split_key} if actual_split_key else set())
        aliases = {"y_true": "y", "target": "y", "label": "y"}
        pairs = [(name, name) for name in sorted(source_fields & actual_fields)]
        pairs += [(actual, source) for actual, source in aliases.items()
                  if actual in actual_fields and source in source_fields and (actual, source) not in pairs]
        # At least one feature/ID plus the target is needed to bind rows.
        pairs = list(dict.fromkeys(pairs))
        if len(pairs) < 2:
            continue
        def canonical(row, *, actual):
            values = []
            for actual_name, source_name in pairs:
                raw = row.get(actual_name if actual else source_name, "")
                try:
                    values.append(f"{float(raw):.12g}")
                except (TypeError, ValueError):
                    values.append(str(raw))
            return tuple(values)
        expected_set = Counter(canonical(row, actual=False) for row in expected_rows)
        actual_set = Counter(canonical(row, actual=True) for row in actual_rows)
        if expected_set != actual_set:
            return [f"candidate evaluation rows do not match explicit frozen split in {split_source.name}"]
        # A machine-readable method claim that says the split was regenerated
        # contradicts the row-level contract even if a lucky seed overlaps.
        for path in paths:
            if path.suffix.lower() != ".json":
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                continue
            if "train_test_split" in text and not re.search(r"explicit|label|column|逐样本|标签", text):
                return ["candidate regenerated a random split instead of consuming explicit frozen split labels"]
        return []
    return ["candidate predictions cannot be joined to the explicit frozen split"]


def _confidence_weight(supported, rejected, unknown, business_delta):
    """EWA: weight = sum(weight_i * evidence_i) for supported/unknown.
    A rejected item drops confidence but does not zero it (unlike a hard
    drop).  business_delta adds a small prior if it is True.
    """
    w_supported = sum(0.9 for _ in supported or [])
    w_unknown = sum(0.4 for _ in unknown or [])
    w_rejected = sum(0.1 for _ in rejected or [])
    score = w_supported + w_unknown - w_rejected + (0.3 if business_delta else 0.0)
    return round(min(1.0, max(0.0, score / 2.0)), 3)


def outcome_reflect(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.routing import is_quick
    if is_quick(params):
        # quick 档只做有界动作，结论以 execute 的真实回执为准，不跑长时间反思模型。
        prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
        sem = prior.get("semantic_output") if isinstance(prior.get("semantic_output"), dict) else {}
        evidence = [str(row.get("path")) for row in (sem.get("evidence") or [])
                    if isinstance(row, dict) and row.get("path")]
        delta = bool(sem.get("business_delta"))
        return {"ok": True, "status": "completed",
                "summary": "quick 档：确定性短反思（无模型调用）",
                "semantic_output": {
                    "supported": ["执行回执已产生"] if delta else [],
                    "rejected": [], "unknown": [],
                    "business_delta": delta, "next_question": "",
                    "lesson": "quick 档只做有界动作，结论以真实回执为准",
                    "evidence_refs": evidence[:6],
                    "objective_complete": delta, "failure_class": "event",
                    "epistemic_gap": "", "missing_external_evidence": "",
                    "source_query": "", "reproducer_passed": False,
                    "repeated_falsified_route": False, "scientific_negative_result": False,
                    "data_scarcity": False, "prediction_vs_actual": [],
                }}
    # 注入幻觉警告：如果 execute 的产物声明与真实文件系统不一致，必须明说"幻觉"。
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    sem = prior.get("semantic_output") if isinstance(prior.get("semantic_output"), dict) else {}
    extra = ""
    if sem.get("fabrication_detected"):
        declared = sem.get("declared_artifacts") or []
        verified = sem.get("verified_artifacts") or []
        extra = (f"\n【系统警告】execute 声明 {len(declared)} 个产物，但文件系统只核验到 "
                 f"{len(verified)} 个（{declared[:5]}）。"
                 "在 supported/rejected 中必须显式记一条 rejected=execute_fabrication_detected，"
                 "并把 business_delta 判 false，禁止用叙事掩盖执行缺口。\n")
    _la_block = _lookahead_expected_block(params)
    base = _deliberate(ctx, params, "project_outcome_reflect",
        _execution_facts_block(params)
        + (_la_block if _la_block else "")
        + " \n只依据已验证结果反思：哪些认识被支持或否证、是否真的推进业务、下一项目问题是什么。有限样本未达阈值只是否定本次配置下的假设，不能推出物理不可能、化学不可达或性能上限。比较两轮效果前必须核对同一样本集合、预处理、搜索预算与指标口径；多个因素变化不能归因于单因素，不同候选数的最优值或TopK不能直接声称排名改善。还须对照 implementation_evidence 的实际函数调用和常量列表：写死候选列表再过滤不等于实现生成算法，记录方法名称不等于运行了该方法；仅有静态调用名也不能证明某分支已执行，须结合命令回执。字段 supported,rejected,unknown,business_delta,next_question,lesson,evidence_refs,objective_complete,failure_class(project/science/epistemic/mechanism/runtime/data),epistemic_gap,missing_external_evidence,source_query,reproducer_passed,repeated_falsified_route,scientific_negative_result,data_scarcity,prediction_vs_actual。路由字段必须依据证据：知识或外部来源缺口才标 epistemic；Partner 机制缺陷必须有稳定复现才标 mechanism/runtime 和 reproducer_passed；科学假设被否证要标 scientific_negative_result，不能伪装成自进化。"
        + "【前瞻对照（lookahead，必须做）】上方【执行前的规划预期】是执行前对预期结果的显式承诺。现在执行已完成，必须逐条对照真实结果，输出字段 prediction_vs_actual：数组，每项 {expected, actual, matched: bool, deviation, lesson}。matched=false 表示预测与实际不符（失配），必须写明 deviation（实际与预期的具体偏差，引用本轮真实数值/产物路径）和 lesson（下次应该怎么做，一句话可执行建议）。只有预期确实被反证/未实现/结果不同才标 false；预期得到验证标 true；没有对应证据的不列项。禁止全部 true 走形式——若存在任何偏差就如实标 false。"
        + "【必须具体，禁止通用模板】supported/rejected/unknown 每项必须写明本轮做了什么、看到了什么、具体数值或路径（例：'生成 coverage_report_round3.json，其中行覆盖率85.4%为基于历史推导的模拟值，非真实 pytest 插桩结果'；'input_consumption_audit 确认消费了 ADR 0112 与 v4 结果文档'）。不得输出与上一轮相同的陈述，不得只写'本轮已产生并核验当前 Job 的业务证据'这类空泛话。lesson 必须写一条本轮具体可复用的教训，并说明它在下一轮如何避免重蹈覆辙。"
        + "执行整体失败与中间数据有效是不同命题：若 evidence 已读取并给出有效数据行数，保留该部分事实，不能仅因后续超时或模型预算耗尽否定已经生成的数据。文件格式核验不证明来源科学合理，结合命令回执判断具体步骤是否运行。"
        + "【四性反思（问题79 软编码）】本轮结束前必须批判性审视自己，并如实输出三个判断字段："
        + " ① critical_gap_remaining：bool——本轮最大的未解决缺陷是否仍存在（例：结论只基于有限样本/单一数据集、方法未被独立验证、"
        + "声称的改进缺对照或统计检验、探索面过窄只试了一种方法、跨数据集泛化未验证）。只要有一个明确、可验证、可继续推进的缺陷，"
        + "就必须填 true——这是阻止浅停（verify 一过就收工）的批判闸门。"
        + " ② exploration_needed：bool——是否存在需要查外部文献/资料/新方法才能推进的明确方向（例：不知道某领域最新方法、"
        + "需要找基线对比、需要确认某技术是否已有人做过）。有就填 true 并在 next_question 写明要检索什么。"
        + " ③ novel_approach_available：bool——本轮是否已形成**本轮还没试过**的新方法/新思路值得下一轮执行验证"
        + "（例：换一种建模方法、换特征/归一化、加统计校正、换评价协议）。有就填 true 并在 next_question 写明新方法"
        + "具体是什么、为什么值得试。三个字段都必须是**基于本轮证据的判断**，不是猜测；没有依据就填 false。"
        + "禁止为了显得勤奋把明显没有依据的字段填 true——那会让系统空转。"
        + extra)
    sem_out = base.get("semantic_output") or {}
    execution = sem.get("execution") if isinstance(sem.get("execution"), dict) else {}
    verified_evidence = sem.get("evidence") or []
    allowed_refs = {str(row.get("path") or "") for row in verified_evidence
                    if isinstance(row, dict) and row.get("path")}
    claimed_refs = {str(path) for path in sem_out.get("evidence_refs") or [] if str(path)}
    foreign_refs = sorted(path for path in claimed_refs if path not in allowed_refs)
    if foreign_refs and verified_evidence:
        # Reflection may use memory as a hypothesis, but it cannot replace the
        # current round's evidence with metrics or limitations from an older
        # Job.  This exact contamination invented a 27-row external-test
        # bottleneck even though the current paired evidence had 30,056 rows.
        # Keep the model's specific round-observations (supported/rejected/
        # unknown/lesson) — a fully templated fallback is what made every
        # round's reflect look identical — and only strip the foreign refs.
        kept_refs = [p for p in (sem_out.get("evidence_refs") or []) if str(p) not in foreign_refs]
        def _as_list(value: Any) -> list[str]:
            if value is None:
                return []
            return value if isinstance(value, list) else [str(value)]
        sem_out = {
            **sem_out,
            "supported": _as_list(sem_out.get("supported")) or ["本轮已产生并核验当前 Job 的业务证据"],
            "rejected": _as_list(sem_out.get("rejected")) + [
                "拒绝引用其他 Job 或未被本轮 verifier 核验的证据来解释当前结果"],
            "unknown": _as_list(sem_out.get("unknown")) or ["只保留当前 verifier 尚未裁决的项目边界"],
            "evidence_refs": kept_refs or sorted(allowed_refs),
            "lesson": sem_out.get("lesson") or "反思证据被限制为当前轮 verifier 的 allowlist",
            # Contamination guard stays hard: a foreign job cannot be used to
            # claim data scarcity or an epistemic gap. Only the narrative
            # (supported/rejected/lesson) keeps the model's specific wording.
            "data_scarcity": False,
            "epistemic_gap": False,
            "missing_external_evidence": False,
            "source_query": "",
            "business_delta": sem_out.get("business_delta", bool(sem.get("verified"))),
            "objective_complete": sem_out.get("objective_complete", bool(sem.get("verified"))),
            "foreign_evidence_refs": foreign_refs,
            "truth_guard_applied": True,
        }
    # With no command or verified artifact, a runtime failure cannot support
    # a scientific explanation. Keep its exact class and prevent a fabricated
    # data-scarcity claim from steering the next round into active learning.
    if execution.get("execution_status") == "failed" and not verified_evidence:
        error = str(execution.get("error") or "project action failed")
        sem_out = {
            "supported": [],
            "rejected": ["本轮没有执行命令或可核验业务产物，不能推断数据稀缺、统计功效或科学结论"],
            "unknown": ["冻结动作尚未成功执行"],
            "business_delta": False,
            "next_question": "如何在相同冻结协议下恢复或重试本轮动作？",
            "lesson": f"运行时失败：{error}",
            "evidence_refs": list(prior.get("evidence_refs") or []),
            "objective_complete": False,
            "failure_class": "runtime",
            "epistemic_gap": False,
            "missing_external_evidence": False,
            "source_query": "",
            "reproducer_passed": False,
            "repeated_falsified_route": False,
            "scientific_negative_result": False,
            "data_scarcity": False,
            "runtime_error": error,
            "truth_guard_applied": True,
        }
    base["semantic_output"] = {
        **sem_out,
        "weight": _confidence_weight(sem_out.get("supported") or [],
                                    sem_out.get("rejected") or [],
                                    sem_out.get("unknown") or [],
                                    sem_out.get("business_delta") or False),
    }
    # (2026-10-29 步骤3) 失配沉淀：把前瞻对照的失配（prediction_vs_actual 中
    # matched=false）结构化写入 notes（lesson 类型 + lookahead_mismatch 标签）。
    # 对标 WorldEvolver 的 Semantic Memory——记的不是摘要，是"我以为 X 会得到
    # Y，实际得到 Z，下次应该 W"。后续 plan 的 recall 会自动召回，供 execute/
    # 规划规避同类失配；失配信号也作为自进化（步骤4）的输入。
    try:
        _pva = (base.get("semantic_output") or {}).get("prediction_vs_actual") or []
        _mismatches = [m for m in _pva if isinstance(m, dict) and not m.get("matched")]
        if _mismatches:
            from partner.mind_lab.notes import NoteStore
            _ws = str(getattr(ctx, "workspace", "") or "")
            _store = NoteStore(_ws) if _ws else None
            _refs = [str(r) for r in (sem_out.get("evidence_refs") or []) if str(r)][:4]
            if _store is not None:
                for _m in _mismatches[:5]:
                    _expected = str(_m.get("expected") or "")[:300]
                    _actual = str(_m.get("actual") or "")[:300]
                    _deviation = str(_m.get("deviation") or "")[:200]
                    _lesson = str(_m.get("lesson") or "")[:200]
                    _content = ("前瞻失配：预期「" + _expected + "」，实际「" + _actual
                                + "」，偏差：" + _deviation + "。下次应该：" + _lesson)
                    # (2026-10-31 B2, ExpeL) 提炼而非原文：失配浓缩为 if-then 规则卡
                    # （insight 字段），原文快照保留在 raw 字段供双召回；is_snapshot 标记
                    # 该笔记不是纯原文快照。后续 notes.recall 对 insight 命中加分。
                    _insight = ("若 预测面临类似条件（" + _deviation + "），则 不应坚持预期「"
                                + _expected + "」；实际观测为「" + _actual + "」，下次应"
                                + _lesson)
                    try:
                        # (2026-10-31 B3, WALL-E) 走 append_rule：同 source+insight 的重复
                        # 失配规则合并更新而非新增行，抑制笔记规模单调增长。
                        _store.append_rule("lesson", {
                            "content": _content,
                            "insight": _insight,
                            "is_snapshot": False,
                            "raw": {"expected": _expected, "actual": _actual,
                                    "deviation": _deviation, "lesson": _lesson},
                            "confidence": 0.6,
                            "source": "lookahead:" + str(getattr(ctx, "job_id", "")),
                            "evidence_refs": _refs,
                            "tags": ["lookahead_mismatch"],
                        })
                    except Exception:
                        pass
    except Exception:
        pass
    return base


def continuation_propose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    params = {**params, 'max_chars': 12000}
    return _deliberate(ctx, params, "project_continuation_propose",
        _execution_facts_block(params)
        + " \n把本轮终态变成下一轮新的可证伪任务，而非重复本轮。必须核对已验真历史产物和监督纠正，已经成功的恢复、解析、索引、文件复制不能再次作为主任务。why_new具体写新增哪个实验/来源/方案结论及与现有结果的差异，停止条件应对应用户目标而非文件数量；在剩余时间内选能完成的最小真实推进。字段 next_goal,why_new,required_inputs,stop_condition。"
        + "【四性续轮（问题79 软编码）】在输出 next_goal 前，先基于上一轮 reflect 的三个判断字段决定续轮形态："
        + " ① 若 critical_gap_remaining=true：下一轮必须直接攻击该缺陷（补对照/补统计检验/换数据集验证/独立验证），"
        + "next_goal 必须写明攻击的是哪个缺陷、用什么具体方法，禁止用'继续探索/进一步优化'这类无指向的泛话。"
        + " ② 若 exploration_needed=true：next_goal 必须包含一次真实的外部检索/文献核对（写清检索什么关键词、"
        + "要找哪类方法），把外部证据作为下一轮的必要输入。"
        + " ③ 若 novel_approach_available=true：next_goal 优先采用该新方法做一轮有界验证，写明该方法与上轮做法的"
        + "具体差异和预期可观测结果。"
        + " ④ 坚持性判定：如果上一轮客观上有未解缺陷或未探索方向，禁止以'本轮已完成目标'为理由停在原地——"
        + "除非用户明确只要求一轮，或剩余预算/时间不足，否则必须给出指向更深的下一轮。"
        + " ⑤ 诚实约束：三个字段上一轮都是 false 且目标已达时，stop_condition 应写'收敛完成'并允许结束；"
        + "不要为了续轮而硬造一个没有证据支撑的下一轮。"
        + "额外输出字段：critical_gap_remaining（bool，下一轮是否仍在攻击未解缺陷）、exploration_needed（bool，"
        + "下一轮是否需外部检索）、novel_approach_available（bool，下一轮是否执行新方法）——与本轮 reflect 对齐，"
        + "供 route 判定继续深度。"
        + "【收尾优先（2026-10-25 问题83i）】若用户原始请求明确要求本轮收尾/终止迭代/生成最终报告"
        + "（如\"最终轮\"\"收尾\"\"不再安排新的实验\"），且本轮已复核/验证达成用户要求："
        + "禁止再提出续轮——next_goal 必须为空字符串、critical_gap_remaining 如实保留（供报告披露），"
        + "并在 why_new 中写明\"按用户要求本轮收尾，不再续轮\"。用户的收尾指令优先于四性续轮。")


DEFINITIONS = [
    EventDefinition("project.state_inspect", "project", "重建项目真实状态和证据边界", state_inspect, reads_existing_artifact=True),
    EventDefinition("project.plan_propose", "project", "单步plan+event流: proposer+attacker+selector 合一", plan_propose, execution_method="llm", timeout_seconds=3600),
    EventDefinition("project.action_execute", "project", "执行一个经过选择的有界项目能力", action_execute, idempotent=False, timeout_seconds=3600),
    EventDefinition("project.input_consumption_verify", "project", "独立核验执行确实消费了准入且哈希冻结的输入", input_consumption_verify, reads_existing_artifact=True),
    EventDefinition("project.outcome_verify", "project", "核验业务动作及其证据", outcome_verify, reads_existing_artifact=True),
    EventDefinition("project.outcome_reflect", "project", "根据终态修订项目认识", outcome_reflect, execution_method="llm"),
    EventDefinition("project.continuation_propose", "project", "形成不重复的下一项目任务", continuation_propose, execution_method="llm"),
]
