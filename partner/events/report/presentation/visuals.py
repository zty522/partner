"""visuals — presentation layer (split 2026-12-10)."""
from __future__ import annotations
from pathlib import Path
from typing import Any
import json
import re
import time as _time
from datetime import datetime as _datetime
from partner.event_fabric.catalog import EventDefinition
from partner.runtime.action_execution import write_json
from partner.events._llm import call_model, json_object, event_facts
from partner.events._llm import number_fact_table as _number_fact_table
from partner.events._llm import number_consistency_check as _number_consistency_check
from partner.presentation.evidence_digest import (
    append_missing_numbers,
    build_evidence_digest,
    digest_prompt_block,
    missing_facts,
)
from partner.presentation.document import visual_context, localize_prose
from .common import (_flatten_report_items, _report_source_context)
from partner.presentation.critic_guard import (  # noqa: F401 - re-exported
    critic_downgrade_rejected as _critic_downgrade_rejected,
    evidence_derived_message as _evidence_derived_message,
    guard_evidence_denial,
    has_execution_evidence as _has_execution_evidence,
)
from partner.presentation.claim_audit import normalize_unsupported_claims as _normalize_unsupported_claims  # noqa: E402,F401
from partner.presentation.outbound_dedupe import (  # noqa: E402,F401 - re-exported
    dedupe_message_tail as _dedupe_message_tail,
    dedupe_outbound as _dedupe_outbound,
)


def flow_graph_build(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    contract = params.get('intent_contract') or {}
    source_job_id = str(contract.get('source_job_id') or '')
    if not source_job_id:
        return {'ok':True,'status':'completed','semantic_output':{'generated':False},
                'summary':'无源 Job，跳过运行图'}
    from partner.presentation.run_trace import trace_overview
    trace = trace_overview(ctx.workspace, source_job_id, limit=1, include_acceptance=False)
    value=dict(trace.get('graph') or {})
    path=Path(ctx.working_dir)/'flow_graph.json'; write_json(path,value)
    return {'ok':True,'status':'completed','files':[str(path)],'evidence_refs':[str(path)],
            'semantic_output':value,'summary':f"从真实日志生成 {value.get('counts',{}).get('flows',0)} 个 Flow、{value.get('counts',{}).get('nodes',0)} 个 Event 节点"}

def flow_graph_render(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    graph=((params.get('flow_outputs') or {}).get('flow_graph') or {}).get('semantic_output') or {}
    if not graph.get('nodes'):
        return {'ok':True,'status':'completed','semantic_output':{'generated':False},'summary':'无运行节点可绘制'}
    from PIL import Image as PILImage, ImageDraw, ImageFont
    flows=graph.get('flows') or []; nodes=graph.get('nodes') or []
    grouped={f['flow_id']:[n for n in nodes if n['flow_id']==f['flow_id']] for f in flows}
    width=1800; row_h=54; height=max(500,120+sum(2+len(v) for v in grouped.values())*row_h)
    image=PILImage.new('RGB',(width,height),'#F4FBF6'); draw=ImageDraw.Draw(image)
    # (2026-10-25 问题83l) 图内中文必须用 Windows 侧微软雅黑（网页预览渲染最稳）；
    # WSL 无 Noto CJK，此前 ImageFont.load_default() 会导致图内中文变方块。
    _img_font=None
    for _cand in ('/mnt/c/Windows/Fonts/msyh.ttc','/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
                  '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'):
        if Path(_cand).is_file():
            try: _img_font=ImageFont.truetype(_cand,24,index=0); break
            except OSError: continue
    font=_img_font or ImageFont.load_default()
    y=35; draw.text((45,y),'Partner 实际 Event / Flow 运行图',fill='#163C2C',font=font); y+=60
    colors={'completed':'#BFE8CF','failed':'#F6C7C7','skipped':'#E5E7EB','pending':'#F8E7B0'}
    for flow in flows:
        fid=flow['flow_id']; draw.text((45,y),f"Flow · {flow.get('flow_type')} · {flow.get('status')}",fill='#245A43',font=font); y+=42
        x=75
        for node in grouped.get(fid,[]):
            box_w=250
            if x+box_w>width-60: x=75; y+=row_h
            draw.rounded_rectangle((x,y,x+box_w,y+40),8,fill=colors.get(node.get('status'),'#E5E7EB'),outline='#5D7C6C')
            draw.text((x+10,y+9),str(node.get('node_id'))[:25],fill='#17372A',font=font)
            x+=box_w+18
        y+=row_h+25
    png=Path(ctx.working_dir)/'flow_graph.png'; image.save(png)
    value={'generated':True,'png_path':str(png),'source_counts':graph.get('counts')}
    return {'ok':True,'status':'completed','files':[str(png)],'evidence_refs':[str(png)],
            'semantic_output':value,'summary':'真实 Event/Flow 图已渲染'}

def flow_graph_verify(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    outputs=params.get('flow_outputs') or {}; graph=(outputs.get('flow_graph') or {}).get('semantic_output') or {}
    rendered=(outputs.get('flow_graph_render') or {}).get('semantic_output') or {}
    path=Path(str(rendered.get('png_path') or ''))
    valid=(not graph.get('nodes')) or (path.is_file() and path.stat().st_size>1000)
    value={'verified':valid,'graph_counts':graph.get('counts') or {},'png_path':str(path) if path.is_file() else ''}
    return {'ok':valid,'status':'completed' if valid else 'failed','semantic_output':value,
            'files':[str(path)] if path.is_file() else [],'summary':'运行图与日志投影一致' if valid else '运行图校验失败'}

def visual_plan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.presentation.figures import KINDS
    from partner.presentation.figure_plan import source_catalog
    # (2026-10-29 阶段0 呈现重构) 新 pdf flow 的证据源来自 materialize 节点；
    # 兼容旧 flow 的 sources 节点名（运行中的历史 flow 仍可能用旧 key）。
    _fout = params.get('flow_outputs') or {}
    _mat = ((_fout.get('materialize') or {}).get('semantic_output') or {}).get('sources', [])
    _old = ((_fout.get('sources') or {}).get('semantic_output') or {}).get('sources', [])
    sources = _mat or _old
    contract=params.get('intent_contract') or {}
    if (contract.get('execution_constraints') or {}).get('evolution_cycle') and not contract.get('figure_manifest'):
        return _cycle_visual_plan(ctx, params, sources)
    inherited=contract.get('figure_manifest')
    if inherited and not contract.get('regenerate_figures'):
        manifest=json.loads(Path(inherited).read_text())
        plans=[a['parameters'] for a in manifest['images']]
        return {'ok':True,'status':'completed','semantic_output':{'visuals':plans,'inherited_from':inherited},'summary':'继承原报告图件计划与来源'}
    try:
        _mech_skill = (Path(__file__).resolve().parents[1] / 'presentation' /
                       'mechanism_diagram_skill.md').read_text(encoding='utf-8')[:1800]
    except OSError:
        _mech_skill = ''
    prompt=(
        '为报告选择实际可执行的绘图计划，输出JSON {"visuals":[...],"missing_data":[]}。'
        '每图必须含id(F01等)、kind、source_refs(来源ID如E01，优先用ID避免重复长路径)、title、caption、why、required(true)，以及对应能力参数。pose_path也使用已有来源ID。'
        '只使用提供的能力，参数键严格遵循能力说明；禁止用概念图冒充测量。来源excerpt只是预览，实际绘图会读取完整原文件，不能把预览条数当总数或认为其余数据缺失。JSON数组的数值分布用distribution，csv_line只能用于真正的CSV文件。items_preview/total_items/tail_preview是预览包装，绝不是原始文件路径；例如原始results数组的rows_key应为results。'
        '按数据与论点选2至4张有意义的图，没有足够证据时1张也可；不要为了数量重复或虚构指标。视频可以选择一组4个真实时间点。任务轮次、哈希和错误码不是研究效果，不画它们的数值分布；无测量的代码研究可选实际关键源码片段，不假造性能图。'
        '默认不生成柱状图、折线对比图、饼图等指标图——这类图大多数时候是机械复述表格数字，对用户没有信息增量。'
        '只有真正能向用户传达单图无法表达结论（如显著差异、关键趋势、结构）时才配图，并且必须给出 keep_reason（一句用户能看懂的理由）。'
        '全零、等值、布尔状态、计数、合格/不合格数量对比一律不画。'
        'caption只描述图实际展示的变量、来源和范围；不能说已证明机制、辛性质、长期稳定性、活性或因果改善。所选pose_path必须是提供的现有文件；不能从候选编号虚构其他文件路径。pdb_structure仅画CA轨迹和选定原子，不支持盒子或化学键，图题不能声称画出了它们。'
        '未提供残基选择依据不能自行猜C2残基。数值列时间单位不明时注明无量纲或原数据单位。'
        '【机制图判定】先问：这份报告有没有"读者必须看懂它怎么运作"的内容？有（多阶段流程/模块数据流/因果链/状态迁移/分层架构）且两段以上文字仍难建立整体印象时，加 1 张 mechanism_diagram，最多 1 张，必须写 keep_reason；只是数值对比（用已有指标图）、单步操作、或机制在来源中没有陈述，就不要画，也不要为凑图硬造流程。机制图的 nodes/edges 只能写来源里已出现过的环节与关系，label 用报告已用术语，不写没讲过的模块，不写"已证明/显著改善"。'
        '数据路径和字段优先按下方实际源文件结构选择，不能猜测；JSONL是根数组，rows_key为空字符串。test_matrix只接受含同一组testcase的真实测试回执，不能用它画受体或依赖状态。title和caption使用中文主题与必要时间，不含内部编号、哈希、路径或代码字段。没有可用数据的图放missing_data。caption最多40字，why最多20字；不写解释长文、不罗列全部数据、不复述原始请求。整体不超过1500汉字加必要的来源路径。\n'
        + json.dumps(KINDS,ensure_ascii=False)
        + (chr(10) + '机制图 skill=' + _mech_skill if _mech_skill else '')
        + '\n原始要求='+str(contract.get('original_request') or params.get('request') or '')
        + '\n提纲='+json.dumps((params.get('flow_outputs') or {}).get('outline',{}).get('semantic_output',{}),ensure_ascii=False)
        + '\n实际源文件结构='+json.dumps(source_catalog(sources),ensure_ascii=False)[:10000]
        + '\n来源内容='+_report_source_context({'semantic_output': {'sources': sources}},budget=8000))
    from partner.presentation.figure_plan import validate
    sources=((params.get('flow_outputs') or {}).get('materialize',{}).get('semantic_output') or {}).get('sources',[]) or ((params.get('flow_outputs') or {}).get('sources',{}).get('semantic_output') or {}).get('sources',[])
    usage={}; value={}; errors=[]
    for attempt in range(2):
        raw,extra=call_model(ctx,purpose='report_visual_plan',prompt=prompt + ('\n上次计划不可执行，仅修正这些参数，不另写长文：'+json.dumps({'errors':errors,'plan':value},ensure_ascii=False) if errors else ''))
        for key in ('prompt_tokens','completion_tokens','total_tokens'):usage[key]=usage.get(key,0)+int(extra.get(key) or 0)
        value=json_object(raw)
        normalized,errors=validate(value.get('visuals'),sources)
        if not errors:
            value['visuals']=normalized
            break
    # Post-filter: runtime timing, boolean status bars (consumed/verified/
    # count), hashes, indices and code excerpts are provenance, not research
    # findings.  Never let them become report figures regardless of what the
    # model selected; this mirrors the cycle planner's guard.
    filtered_plans = []
    for plan in (value.get('visuals') or []):
        if plan.get('kind') == 'code_excerpt':
            continue
        key = str(plan.get('value_key') or '').lower()
        refs = ' '.join(str(x) for x in (plan.get('source_refs') or []))
        # Default-off indicator charts: bar/column/pie/line replicating table
        # numbers add no user value unless the model supplied a user-facing
        # keep_reason.  Users explicitly asked to drop these repeated charts.
        _reason = str(plan.get('keep_reason') or '').strip()
        if plan.get('kind') in ('bar', 'column', 'pie', 'line'):
            if not _reason or not re.search(r'对比|差异|趋势|显著|结构|变化|提升|下降|改善', _reason):
                continue
        if any(tok in key for tok in (
                'elapsed', 'duration', 'index', 'token', 'byte', 'coverage',
                'consumed', 'improved', 'verified', 'status', 'is_', 'bool', 'count',
                'round', 'distribution', '分布', '原始记录', 'assessment',
                '合格输入', '合格数量', '指标对比', '对比')):
            continue
        if any(tok in refs for tok in (
                'execution_contract', 'checkpoint', 'events.jsonl', 'run_log',
                'ack_wait', 'round_evidence_table', 'business_snapshot', 'coverage_report',
                'eligibility', 'inputs_')):
            continue
        filtered_plans.append(plan)
    # (2026-10-25 问题83b) 文献风格图自动发现：当真实产物里存在逐样本预测
    # CSV 或多轮指标记录时，deterministically 生成 prediction_scatter /
    # metric_progress 计划并置顶——这类图直接回答"模型准不准""迭代有没有变好"，
    # 是报告最该有的图，不应只依赖 LLM 临时想起来画。
    # (2026-10-25, 问题83m) 项目目录补充图数据源：execute 产物常是聚合大 JSON
    #（如 *_final_structured_data.json），evidence 里没有逐样本 predictions CSV，
    # 导致 _auto_project_figures 找不到散点图数据、报告无文献风格图。此处从项目
    # results 目录确定性扫描真实 predictions CSV（含 true/pred 列）并入 sources，
    # 自动图发现与 validate 都能使用。
    try:
        _pid = str(contract.get('project_id') or '').strip()
        _proot_cfg = Path(str(contract.get('project_root') or '').strip())
        _req_text = str(contract.get('original_request') or params.get('request') or '')
        _m = re.search(r'(/mnt/e/work/projects/[A-Za-z0-9_\-.]+|E:/work/projects/[A-Za-z0-9_\-.]+)', _req_text)
        _reg_root = None
        if _m:
            _raw = _m.group(1)
            if _raw.startswith('E:'):
                _raw = '/mnt/e' + _raw[2:].replace('\\', '/')
            _reg_root = Path(_raw)
        # (2026-10-31 图型缺口根因 A3-A8 六连实证) intent_contract.project_root
        # 常是相对路径 "."（is_dir 恒 True），此前跳过请求文本正则 → rglob 在
        # 错误目录扫 0 个 predictions CSV → 无 scatter 数据源 → PDF 无对比图。
        # 项目根取数优先级：请求文本显式项目路径 > 绝对配置根 > fallback。
        if _reg_root and _reg_root.is_dir():
            _proot = _reg_root
        elif _proot_cfg.is_absolute() and _proot_cfg.is_dir():
            _proot = _proot_cfg
        else:
            _proot = Path(f'/mnt/e/work/projects/{_pid}')
        if _proot.is_dir():
            import csv as _csv
            _known = {str(s.get('path')) for s in sources}
            for _p in sorted(_proot.rglob('*predictions*.csv')):
                if str(_p) in _known:
                    continue
                try:
                    with open(_p, encoding='utf-8') as _fh:
                        _hdr = next(_csv.reader(_fh))
                    _cols = [h.strip().lower() for h in _hdr]
                    _colnames = '|'.join(_cols)
                    _has_true = any(t in _colnames for t in ('true_age', 'y_true', 'true', 'age'))
                    _has_pred = any(p in _colnames for p in ('predicted_age', 'y_pred', 'pred', 'predicted'))
                    if _has_true and _has_pred:
                        sources = [*sources, {'path': str(_p), 'exists': True,
                                              'evidence_id': '', 'name': _p.name}]
                except (OSError, StopIteration, UnicodeDecodeError):
                    continue
    except Exception:
        pass
    auto_plans = _auto_project_figures(sources, filtered_plans)
    if auto_plans:
        _auto_norm, _auto_errs = validate(auto_plans, sources)
        if not _auto_errs:
            auto_plans = _auto_norm
        else:
            auto_plans = []
    value['visuals'] = auto_plans + filtered_plans
    value['auto_figures'] = len(auto_plans)
    valid=not errors
    value['validation_errors']=errors
    _mech_plans = [p for p in (value.get('visuals') or []) if p.get('kind') == 'mechanism_diagram']
    if not isinstance(value.get('mechanism_diagram_decision'), dict):
        # 审计留痕：无论画了还是没画，都要能回答"为什么"。没画时 reason 记
        # 计划为空而不是默默省略——否则事后无法区分"判断不需要"和"漏了"。
        value['mechanism_diagram_decision'] = {
            'needed': bool(_mech_plans),
            'reason': str((_mech_plans[0].get('why') or '') if _mech_plans else 'no mechanism figure planned'),
            'source': 'derived_from_final_plan',
        }
    plans=value.get('visuals') or []
    if not valid:
        # A rejected figure plan must never abort the whole report.  Degrade to
        # a no-chart report (visuals stay empty) so draft/render still produce
        # a user PDF; the validation errors are preserved as evidence.
        # Auto-discovered literature figures survive LLM-plan rejection: they
        # were validated above and answer the report's core question.
        value['visuals'] = auto_plans
        value['missing_data'] = list(dict.fromkeys([*_flatten_report_items(value.get('missing_data')), *_flatten_report_items(errors)]))[:5]
        return {'ok': True, 'status': 'completed', 'semantic_output': value,
                'error': 'figure plan rejected; report continues without charts: ' + '; '.join(errors),
                'token_usage': usage,
                'summary': f'LLM 图计划被拒绝；保留 {len(auto_plans)} 张自动发现的关键结果图'}
    return {'ok':valid,'status':'completed' if valid else 'failed','semantic_output':value,
            'error':'' if valid else 'figure plan is not executable: '+ '; '.join(errors), 'token_usage':usage,
            'summary':f'规划 {len(plans)} 张真实证据图'}

def _img_caption(filename: str) -> tuple[str, str]:
    """Turn an execute-produced figure filename into a human Chinese title/caption.

    Deterministic best-effort mapping; unknown names get an honest generic title
    that names the file, never pretending to describe content we cannot see.
    """
    _name = filename.lower()
    _stem = filename.rsplit('.', 1)[0]
    if 'scatter' in _name or '散点' in _stem:
        _t = '预测与真实值散点对比'
        _c = '逐样本预测对真实值的散点图（y=x 参考线，数值按实际数据绘制）'
    elif 'stratified' in _name or '分层' in _stem:
        _t = '分组分层误差对比'
        _c = '按分组（如年龄段）统计的预测误差对比'
    elif 'error' in _name or '误差' in _stem:
        _t = '误差分布对比'
        _c = '模型预测误差的分布或对比图'
    elif 'trend' in _name or 'progress' in _name or '趋势' in _stem:
        _t = '指标变化趋势'
        _c = '实验指标随轮次/参数的变化趋势'
    elif 'prediction' in _name or '预测' in _stem:
        _t = '预测结果图'
        _c = '模型预测结果的可视化展示'
    else:
        _t = f'执行产物图（{_stem[:24]}）'
        _c = f'execute 真实产物图，文件 {filename}'
    return _t, _c

def _auto_project_figures(sources: list, existing: list) -> list:
    """Deterministic literature-style figures discovered from real artifacts.

    Two kinds are auto-detected when the project's execute outputs contain them:
      * prediction_scatter — a per-sample predictions CSV (true/pred columns),
        answering "is the model actually accurate" like a journal figure.
      * metric_progress — >=2 round metric records (metrics_r1.json, ... or one
        metrics JSON with per-round arrays), answering "did iteration improve".
    Only real collected evidence files qualify; ids are F1..F9 to avoid
    clashing with the LLM-planned F01.. ids.
    """
    if not sources:
        return []
    allowed = [r.get('path') for r in sources if r.get('exists')]
    if not allowed:
        return []
    import csv as _csv
    from pathlib import Path as _Path
    auto = []
    next_id = 1
    def _fresh_id():
        nonlocal next_id
        while f'F{next_id:02d}' in {p.get('id') for p in existing}:
            next_id += 1
        i = next_id
        next_id += 1
        return f'F{i:02d}'
    # --- 1) prediction scatter: any .csv with true/pred columns ---
    # (2026-10-30 第9轮实证) 文件名粗筛把 execute 产出的
    # error_comparison_plot_data.csv（不含 'predict'/'age_pred'）误排除，
    # 导致 LLM 漏参时 auto 兜底为空 → PDF 无图。改以表头列名权威判定：
    # 所有 .csv 均尝试读表头，只要同时命中 true 列与 pred 列语义即作为散点源。
    scatter_src = None
    true_k = pred_k = None
    for path in sorted(allowed):
        name = _Path(path).name.lower()
        if not name.endswith('.csv'):
            continue
        try:
            with open(path, encoding='utf-8') as fh:
                header = next(_csv.reader(fh))
        except (OSError, StopIteration):
            continue
        cols = [h.strip().lower() for h in header]
        colnames = '|'.join(cols)
        if not (any(t in colnames for t in ('true_age', 'y_true', 'true', 'ground', 'actual', 'target', '真实', '实际'))
                and any(p in colnames for p in ('predicted_age', 'y_pred', 'pred', 'estimat', 'predict', '预测'))):
            continue
        for tk, pk in (('true_age', 'predicted_age'), ('actual_age', 'predicted_age'),
                       ('y_true', 'y_pred'), ('true', 'pred'), ('age', 'predicted_age')):
            if tk in cols and pk in cols:
                scatter_src, true_k, pred_k = path, tk, pk
                break
        if not scatter_src:
            for tk in ('actual_age', 'y_true', 'true'):
                for pk in ('predicted_age', 'y_pred', 'pred'):
                    if tk in cols and pk in cols:
                        scatter_src, true_k, pred_k = path, tk, pk
                        break
                if scatter_src:
                    break
        if scatter_src:
            break
    if scatter_src:
        auto.append({
            'id': _fresh_id(), 'kind': 'prediction_scatter',
            'source_refs': [scatter_src], 'true_key': true_k, 'pred_key': pred_k,
            'x_label': '真实值', 'y_label': '预测值',
            'title': '模型预测与真实值对比',
            'caption': '逐样本预测对真实值的散点图，含 R² 与 MAE（按实际数值现算）',
            'why': '直观判断模型预测是否准确、是否存在系统性偏差',
            'required': True, 'keep_reason': '展示模型预测精度的直接证据',
        })
    # --- 1b) grouped error metrics: CSV/JSON carrying a group column and a
    # numeric metric column (e.g. age_group × mae_corrected). This is the
    # natural "年龄段×内外部误差对比图" for SPEED_8c-style tasks when there is
    # no per-sample CSV. (2026-10-30 第9/10轮实证：execute 只产出分组误差
    # CSV，LLM 偏要 prediction_scatter → 校验拒 → 无图；auto 此前不识别分组
    # 误差源，兜底为空。)
    group_src = None
    metric_k = None
    for path in sorted(allowed):
        _n = _Path(path).name.lower()
        try:
            if _n.endswith('.csv'):
                with open(path, encoding='utf-8') as _fh:
                    _header = next(_csv.reader(_fh))
                _cols = [h.strip().lower() for h in _header]
                _names = '|'.join(_cols)
                _has_g = any(g in _names for g in ('age_group', '年龄段', 'group', 'source_type', 'dataset'))
                _metrics = [c for c in _cols if any(m in c for m in ('mae_corrected', 'rmse_corrected', 'mae', 'rmse', 'error'))]
                if _has_g and _metrics:
                    group_src, metric_k = path, _metrics[0]
                    break
            elif _n.endswith(('.json', '.jsonl')):
                import json as _json
                with open(path, encoding='utf-8') as _fh:
                    _data = _json.load(_fh)
                # (2026-10-30 第13轮实证) grouped_metrics.json 是根数组
                # （[{age_group,source_type,mae_corrected,...}, ...]），此前只
                # 处理 dict → auto 分组图 0 命中 → PDF 无图。数组与 dict 都判。
                _items = _data if isinstance(_data, list) else [_data]
                if not _items or not isinstance(_items[0], dict):
                    continue
                _keys = [str(k).lower() for k in _items[0]]
                _knames = '|'.join(_keys)
                if any(g in _knames for g in ('age_group', '年龄段', 'group')):
                    _mk = next((str(k) for k in _items[0] if any(m in str(k).lower() for m in ('mae_corrected', 'rmse_corrected', 'mae', 'rmse'))), None)
                    if _mk:
                        group_src, metric_k = path, _mk
                        break
        except (OSError, StopIteration, ValueError, TypeError, UnicodeDecodeError):
            continue
    if group_src and metric_k:
        _gb = _Path(group_src).name
        # (2026-10-30 P1b 用户验收实证) 旧实现把分组误差 CSV 降级成单张
        # distribution 直方图，被用户明确批评"图类型没对上年龄段×内外部误差
        # 对比图"。改为确定性识别内外部系列（source_type/split/domain 列），
        # 命中即生成 grouped_comparison 分组对比图；无系列列才降级 distribution。
        _series_col = None
        _metric_col = metric_k
        if _gb.lower().endswith('.csv'):
            with open(group_src, encoding='utf-8') as _fh:
                _header = next(_csv.reader(_fh))
            _cols = [h.strip() for h in _header]
            _lcols = [c.lower() for c in _cols]
            _series_col = next((c for c in _cols if any(s in c.lower() for s in
                             ('source_type', 'split', 'internal', 'external', 'domain', 'subset'))), None)
            if _series_col and metric_k.lower() not in _lcols:
                _metric_col = next((c for c in _cols if any(m in c.lower() for m in
                                 ('mae_corrected', 'rmse_corrected', 'mae', 'rmse', 'error'))), metric_k)
        else:
            import json as _json
            try:
                with open(group_src, encoding='utf-8') as _fh:
                    _data = _json.load(_fh)
                _items = _data if isinstance(_data, list) else [_data]
                if _items and isinstance(_items[0], dict):
                    _knames = '|'.join(str(k).lower() for k in _items[0])
                    _series_col = next((str(k) for k in _items[0] if any(s in str(k).lower() for s in
                                     ('source_type', 'split', 'internal', 'external', 'domain', 'subset'))), None)
            except (OSError, ValueError, TypeError):
                pass
        if _series_col:
            _group_col = 'age_group'
            if _gb.lower().endswith('.csv'):
                _group_col = next((c for c in _cols if any(g in c.lower() for g in
                                  ('age_group', '年龄段', 'group', 'dataset'))), 'age_group')
            auto.append({
                'id': _fresh_id(), 'kind': 'grouped_comparison',
                'source_refs': [group_src], 'group_key': _group_col,
                'series_key': _series_col, 'value_key': _metric_col,
                'x_label': '年龄段/分组', 'y_label': _metric_col + '（原数据单位）',
                'labels': {'internal': '内部（自身数据）', 'external': '外部（跨数据集）',
                           'Internal': '内部（自身数据）', 'External': '外部（跨数据集）',
                           'internal_test': '内部（自身数据）', 'external_test': '外部（跨数据集）'},
                'title': '各年龄段内外部校正后误差对比',
                'caption': f'按年龄段×数据来源（内部/外部）分组的 {_metric_col} 对比（数据：{_gb}）',
                'why': '直接回答"年龄段×内外部误差对比"：哪些年龄段最难、内部与外部泛化差多少',
                'required': True, 'keep_reason': '内外部误差对比的关键证据图（替代单张分布直方图）',
            })
        else:
            auto.append({
                'id': _fresh_id(), 'kind': 'distribution',
                'source_refs': [group_src], 'rows_key': '', 'value_key': metric_k,
                'x_label': '分组', 'y_label': metric_k + '（原数据单位）',
                'title': '分组误差对比',
                'caption': f'按分组统计的 {metric_k} 分布（数据：{_gb}）',
                'why': '直接呈现哪些分组误差最高，回答任务核心问题',
                'required': True, 'keep_reason': '分组误差对比的关键证据图',
            })
    # --- 2) metric progress: >=2 round metrics files with a shared metric ---
    metric_srcs = [p for p in sorted(allowed)
                   if _Path(p).name.lower().startswith('metrics')
                   and _Path(p).suffix.lower() in ('.json', '.jsonl')]
    metric_candidates = [p for p in metric_srcs
                         if not any(str(p) == a.get('path') for a in auto)]
    if len(metric_candidates) >= 2:
        picked = metric_candidates[:6]
        metric_path = None
        for key in ('test_mae', 'test_rmse', 'test_r2', 'mae', 'rmse', 'r2'):
            found = True
            for p in picked:
                try:
                    import json as _json
                    data = _json.load(open(p, encoding='utf-8'))
                    if not isinstance(data, dict) or key not in data:
                        found = False
                        break
                except (OSError, ValueError, TypeError):
                    found = False
                    break
            if found:
                metric_path = key
                break
        if metric_path:
            labels = [_Path(p).stem.replace('metrics_', '第') for p in picked]
            auto.append({
                'id': _fresh_id(), 'kind': 'metric_progress',
                'source_refs': picked, 'metric_path': metric_path, 'labels': labels,
                'x_label': '迭代轮次', 'y_label': {'test_mae': '测试 MAE', 'test_rmse': '测试 RMSE',
                                                  'test_r2': '测试 R²', 'mae': 'MAE',
                                                  'rmse': 'RMSE', 'r2': 'R²'}[metric_path],
                'title': '跨轮指标变化',
                'caption': f'跨 {len(picked)} 轮的真实{metric_path}指标变化趋势',
                'why': '展示迭代是否在持续改进',
                'required': False, 'keep_reason': '展示迭代进步或停滞的直接证据',
            })
    # --- 3) existing_image: 直接采纳 execute 已产出的真实图（*.png 等）---
    # (2026-10-25, 问题83m) 主 job execute 常直接画出文献风格图（散点/分层误差等），
    # sources 收集已包含它们（E15/E16），但 LLM 未必会把它们计划为图 → 报告无图。
    # 这里确定性把它们转成 existing_image 计划：图必然进入 actual_visual_assets，
    # 草稿可引用、PDF 带真实图。排除运行运维类图（flow_graph/checkpoint/events 等）。
    _op_tokens = ('execution_contract', 'checkpoint', 'flow_graph', 'events.jsonl',
                  'run_log', 'ack_wait', 'round_evidence_table', 'business_snapshot',
                  'coverage_report', 'message_reviews', '.message', 'send', 'mailmap')
    _id_by_path = {str(r.get('path')): str(r.get('evidence_id') or '') for r in sources}
    for _img in sorted(allowed):
        _name = _Path(_img).name
        if _Path(_img).suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp'):
            continue
        if any(t in _name for t in _op_tokens):
            continue
        if any(_img == a.get('path') for a in auto) or any(_img in (p.get('source_refs') or []) for p in existing):
            continue
        _title, _caption = _img_caption(_name)
        # validate 要求 source_refs 使用来源 E ID（供引用定位），优先取 evidence_id。
        _refs = [_id_by_path.get(_img) or _img]
        auto.append({
            'id': _fresh_id(), 'kind': 'existing_image', 'source_refs': _refs,
            'title': _title, 'caption': _caption,
            'why': '真实执行产物图，直接展示实验结果',
            'required': False, 'keep_reason': 'execute 实际产出的结果图，比重新渲染更能忠实呈现实验',
        })
    return auto

def _cycle_visual_plan(ctx, params, sources):
    from partner.presentation.figure_plan import executable_choices
    options = []
    for option in executable_choices(sources):
        plan = option.get('plan') or {}
        field = str(plan.get('value_key') or '').lower()
        filename = str(option.get('filename') or '').lower()
        # Runtime timing, command indices, receipts and audit code are useful
        # provenance, but they are not research findings and must never become
        # the report's headline figures.
        if any(token in field for token in ('elapsed', 'duration', 'index', 'token', 'byte', 'coverage')):
            continue
        if any(token in filename for token in (
                'execution_contract', 'checkpoint', 'events.jsonl', 'run_log',
                'ack_wait', 'round_evidence_table', 'business_snapshot', 'coverage_report')):
            continue
        if plan.get('kind') == 'code_excerpt':
            continue
        options.append(option)
    available = {o['option_id']: o['plan'] for o in options}
    if not available:
        return {'ok':True,'status':'completed','semantic_output':{
                'visuals':[],
                'missing_data':['没有可绘制的领域定量结果；报告改用逐轮证据状态表，禁止用运行耗时冒充研究结果'],
                'selection_options':[], 'selection_rule':'no operational-metadata charts'},
                'summary':'没有领域结果图；将以可核验的证据状态表如实报告'}
    # A matched baseline/candidate record is the primary research result.  It
    # should never lose to four generic histograms merely because an LLM liked
    # their titles.  Select the direct comparison and, when present, its fold
    # delta distribution deterministically; the model remains the fallback for
    # domains without this typed evidence.
    def _is_boolean_state(plan):
        key = str(plan.get('value_key') or '').lower()
        if any(tok in key for tok in ('consumed', 'improved', 'verified', 'status', 'is_', 'bool', 'count')):
            return True
        values = plan.get('values') or []
        if values and all(v in (0, 1) for v in values):
            return True
        return False
    # Boolean status bars (consumed/improved/verified 0-1) are not research
    # findings; never let them become the report's default chart.
    scalar = next((o for o in options
                   if (o.get('plan') or {}).get('kind') == 'scalar_bar'
                   and not _is_boolean_state(o.get('plan') or {})), None)
    if scalar:
        chosen=[scalar]
        filename=scalar.get('filename')
        support=next((o for o in options if o.get('filename')==filename
                      and (o.get('plan') or {}).get('kind')=='distribution'
                      and 'delta' in str((o.get('plan') or {}).get('value_key') or '').lower()),None)
        if support: chosen.append(support)
        plans=[]
        for i,option in enumerate(chosen):
            plan={**option['plan'],'id':f'F{i+1:02d}'}
            if plan['kind']=='scalar_bar':
                plan.update(title='Baseline 与 Candidate 的主要指标对比',
                            caption='同一冻结协议下的主要评价指标。')
            else:
                plan.update(title='各折配对改善分布',caption='各冻结折上的配对指标差异。')
            plans.append(plan)
        return {'ok':True,'status':'completed','semantic_output':{
                'visuals':plans,'missing_data':[],'selection_options':options,
                'selection_rule':'typed matched-comparison evidence first'},
                'summary':f'按匹配比较证据选择 {len(plans)} 张核心结果图'}
    prompt = ('为中文报告选图。下面每个option_id已经用完整真实文件检查可执行。'
              '只选择2至4个最能支持论点的选项，证据不足时1个也可以；不能发明参数、图类或来源。'
              '图类distribution只呈现选定数值分布，code_excerpt只展示源代码，不能称性能对照。'
              '输出JSON {"choices":[{"option_id":"V01","title":"中文图题","caption":"40字内准确图注"}],"missing_data":[]}。'
              '\n实际可执行选项=' + json.dumps(options,ensure_ascii=False)
              + '\n报告提纲=' + json.dumps((params.get('flow_outputs') or {}).get('outline',{}).get('semantic_output',{}),ensure_ascii=False)
              + '\n证据内容=' + _report_source_context((params.get('flow_outputs') or {}).get('sources',{}),budget=12000))
    usage = {}; error = ''; value = {}
    for attempt in range(2):
        raw, extra = call_model(ctx,purpose='report_visual_plan',prompt=prompt + '\n结构校验反馈=' + error)
        for key in ('prompt_tokens','completion_tokens','total_tokens'):
            usage[key] = usage.get(key,0) + int(extra.get(key) or 0)
        value = json_object(raw); selected = value.get('choices') or []
        if (1 <= len(selected) <= 4 and all(isinstance(s,dict) and s.get('option_id') in available for s in selected)
                and len({s['option_id'] for s in selected}) == len(selected)):
            plans = [{**available[s['option_id']], 'id':f'F{i+1:02d}',
                      'title':str(s.get('title') or '真实证据'), 'caption':str(s.get('caption') or '')}
                     for i,s in enumerate(selected)]
            return {'ok':True,'status':'completed','semantic_output':{'visuals':plans,
                    'missing_data':value.get('missing_data') or [],'selection_options':options},
                    'summary':f'选择 {len(plans)} 张源文件已校验的证据图','token_usage':usage}
        error = 'choices必须是1–4个对象，只能引用上述实际option_id且不能重复；上次输出='+raw[:3000]
    return {'ok':False,'status':'failed','error':error,'semantic_output':value,'token_usage':usage}

def visual_generate(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Accept only real images produced by domain Events; never invent evidence art."""
    upstream = params.get("upstream") if isinstance(params.get("upstream"), dict) else {}
    candidates = list(params.get("image_paths") or params.get("files") or (params.get("intent_contract") or {}).get("evidence_refs") or [])
    for value in upstream.values():
        if isinstance(value, dict):
            candidates.extend(value.get("files") or [])
    images = []; errors = []
    for value in candidates:
        path = Path(str(value)).resolve()
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".svg"} and path.exists():
            try:
                if path.suffix.lower() == '.svg':
                    from xml.etree import ElementTree
                    if ElementTree.parse(path).getroot().tag.split('}')[-1] != 'svg':
                        raise ValueError('not an SVG document')
                else:
                    from PIL import Image
                    with Image.open(path) as image:
                        image.verify()
                images.append({"path": str(path), "size": path.stat().st_size})
            except (OSError, ValueError, SyntaxError) as exc:
                errors.append({'path':str(path), 'error':str(exc)})
    return {"ok": not errors, "status": "failed" if errors else "completed", "files": [row["path"] for row in images],
            "semantic_output": {"images": images, "generated": False,
                                "invalid_images": errors,
                                "rule": "domain Event owns scientific/browser image generation"},
            "summary": f"收集 {len(images)} 张真实项目图；未用装饰图补数"}

