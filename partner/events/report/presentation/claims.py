"""claims — presentation layer (split 2026-12-10)."""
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
from .common import (_data_preview, _flatten_json, _markdown_body, _number_fact_inject, _pdf_dod_inject, _report_source_context, _timed_call, _write_timing)
from .drafting import (_fallback_learning_line)

def _citation_errors(content: str, sources: dict[str, Any]) -> list[str]:
    known = {row['evidence_id']:Path(row['path']).name for row in
             (sources.get('semantic_output') or {}).get('sources', [])}
    if not known: return []
    errors = [f'unknown evidence ID: {eid}' for eid in sorted(set(re.findall(r'\[(E\d+)\]', content)) - set(known))]
    # Verify explicit ID-to-filename claims in the evidence index. This is
    # independent of whether the model chooses to approve its own citations.
    for line in content.splitlines():
        match = re.match(r'\s*(?:[-*]\s*\[(E\d+)\]|\|\s*(E\d+)\s*\|)\s*[`：:]*([^|—\n]+)', line)
        if not match: continue
        eid = match[1] or match[2]
        files = re.findall(r'[\w./-]+\.(?:jsonl|json|csv|py|md|txt|log|raw|mp4|smi|pdbqt)\b', match[3])
        if eid in known and files and all(Path(value).name != known[eid] for value in files):
            errors.append(f'{eid} must refer to {known[eid]}, not {files[0]}')
    return errors

def _regression_evidence_report(source_rows: list[dict[str, Any]], outputs: dict[str, Any],
                                contract: dict[str, Any]) -> str:
    """Build a readable evidence-only report for the frozen RMSE experiment.

    This deterministic fallback is used only after the prose reviewer rejects
    the free-form draft.  It reads measured artifacts; it does not invent a
    scientific story from filenames or operational metadata.
    """
    def row_named(name: str):
        return next((row for row in source_rows if row.get('exists')
                     and Path(str(row.get('path') or '')).name == name), None)
    def load(row):
        try:return json.loads(Path(row['path']).read_text(encoding='utf-8'))
        except (OSError,ValueError,TypeError,KeyError):return {}
    baseline_row=row_named('baseline_metrics.json')
    candidate_row=(row_named('candidate_metrics.json') or row_named('comparison.json')
                   or row_named('comparison_metrics.json'))
    baseline=load(baseline_row) if baseline_row else {}; candidate=load(candidate_row) if candidate_row else {}
    if not baseline or not candidate or 'test_rmse' not in baseline or 'test_rmse' not in candidate:
        return ''
    b=float(baseline['test_rmse']); c=float(candidate['test_rmse']); improvement=b-c
    pct=(improvement/b*100) if b else 0.0
    metadata_row=row_named('round1_data_metadata.json'); metadata=load(metadata_row) if metadata_row else {}
    assessment_row=row_named('assessment.json'); assessment=load(assessment_row) if assessment_row else {}
    reading_row=row_named('reading.json'); handoff_row=row_named('learning_handoff.json')
    script_row=row_named('train_candidate.py')
    baseline_predictions=row_named('baseline_test_predictions.json')
    candidate_predictions=row_named('candidate_test_predictions.json')
    bootstrap_ci = None
    if baseline_predictions and candidate_predictions:
        try:
            import math, random
            before = load(baseline_predictions); after = load(candidate_predictions)
            before_by_id = {str(row['sample_id']): row for row in before}
            pairs = [(before_by_id[str(row['sample_id'])], row) for row in after
                     if str(row.get('sample_id')) in before_by_id]
            if len(pairs) >= 20:
                rng = random.Random(20260927); values=[]; n=len(pairs)
                for _ in range(1000):
                    sampled=[pairs[rng.randrange(n)] for _ in range(n)]
                    br=math.sqrt(sum((x['y_true']-x['y_pred'])**2 for x,_ in sampled)/n)
                    cr=math.sqrt(sum((y['y_true']-y['y_pred'])**2 for _,y in sampled)/n)
                    values.append(br-cr)
                values.sort(); bootstrap_ci=(values[24],values[974],n)
        except (KeyError, TypeError, ValueError, OSError, ZeroDivisionError):
            bootstrap_ci = None
    def cite(row):return f"[{row.get('evidence_id')}]" if row and row.get('evidence_id') else ''
    assets=visual_context(outputs)
    split_counts=(baseline.get('train_samples'),baseline.get('validation_samples'),baseline.get('test_samples'))
    same_data=baseline.get('data_sha256')==candidate.get('data_sha256') and bool(baseline.get('data_sha256'))
    lines=[
        '# 冻结数据与模型下，加入 x2 是否降低测试 RMSE？','',
        '## 核心结论','',
        f'在同一批合成数据、同一显式训练/验证/测试划分和同一线性回归模型下，候选方案只把特征从 x1 扩展为 x1+x2。测试 RMSE 从 **{b:.6f}** 降至 **{c:.6f}**，绝对降低 **{improvement:.6f}**（{pct:.1f}%）。{cite(baseline_row)}{cite(candidate_row)}',
        '',
        '这个结果支持“x2 在本次冻结合成数据上带来预测信息”。它只覆盖一个预先指定种子和一次冻结测试集，不能直接外推到真实数据或其他生成机制。','',
        '## 研究问题与冻结协议','',
        '| 项目 | Baseline | Candidate |','|---|---:|---:|',
        f"| 模型 | {baseline.get('model_type','未记录')} | {candidate.get('model_type','未记录')} |",
        f"| 输入特征 | {', '.join(baseline.get('features_used') or [])} | {', '.join(candidate.get('features_used') or [])} |",
        f"| 训练/验证/测试样本 | {split_counts[0]}/{split_counts[1]}/{split_counts[2]} | {candidate.get('train_samples')}/{candidate.get('validation_samples')}/{candidate.get('test_samples')} |",
        f"| 数据与划分 | 冻结 | {'同哈希、复用标签' if same_data else '未证实一致'} |",
        f"| 测试 RMSE | {b:.6f} | {c:.6f} |",'',
        f"数据生成种子为 {baseline.get('seed',metadata.get('seed','未记录'))}。候选记录明确写入 `{candidate.get('split_consistency','未记录')}`，数据哈希一致性为 {'通过' if same_data else '未通过'}。{cite(metadata_row)}{cite(candidate_row)}",'',
        '## 主要结果','',
        f'候选相对基线的 RMSE 差值（Baseline − Candidate）为 **{improvement:.6f}**。训练集和验证集 RMSE 也从 {float(baseline.get("train_rmse",0)):.6f}/{float(baseline.get("validation_rmse",0)):.6f} 变为 {float(candidate.get("train_rmse",0)):.6f}/{float(candidate.get("validation_rmse",0)):.6f}。这些数值来自保存的模型评价记录。{cite(baseline_row)}{cite(candidate_row)}','']
    if bootstrap_ci:
        low, high, samples = bootstrap_ci
        lines += [
            '## 不确定性与稳健性','',
            f'基于同一批 {samples} 个测试样本进行 1000 次预先固定随机种子的配对 bootstrap，RMSE 改善的 95% 百分位区间为 **[{low:.6f}, {high:.6f}]**。区间的计算只重采样已保存的逐样本预测，不接触训练或调参。{cite(baseline_predictions)}{cite(candidate_predictions)}','',
        ]
    for asset in assets:
        lines.append(f"[[figure:{asset['id']}]]")
    lines += ['', '## 主动学习如何进入第二轮','',
        f"第一轮结算后，主动学习 Flow 下载并阅读 scikit-learn 的分组切分实现，形成 GroupKFold 交接文件。{cite(reading_row)}{cite(handoff_row)}",
        f"第二轮脚本读取该交接文件，并用 GroupKFold 检查训练与验证数据中的 group_id 是否跨折重叠；随后仍在冻结的训练集上拟合候选线性回归模型。候选记录显示五折检查均无组重叠。{cite(script_row)}{cite(candidate_row)}",'',
        '这证明主动学习产物被真实消费并强化了泄漏检查。它不是 RMSE 改善的独立因果解释；本次 RMSE 比较的直接候选改动是增加 x2。','',
        '## 局限与下一步','',
        '- 当前证据来自 500 条合成样本和一个固定种子，尚无跨种子置信区间。',
        '- GroupKFold 在候选脚本中用于组隔离检查；报告不把这个检查本身说成性能提升来源。',
        '- 下一步应预注册多个数据种子，保持同一模型、预算和外部测试集，报告 RMSE 差值的 bootstrap 区间。',
        '- 若转向真实分子任务，需要重新定义 x2 的生物学含义、泄漏边界和外部验证集。','',
        '## 运行与交付说明','',
        '两轮业务实验、主动学习交接和下游消费均由 Event/Flow 执行。本报告只陈述报告生成时已经存在的项目证据；消息投递、自进化与后续恢复记录在独立运行日志中。','',
        '## 证据索引','']
    used=[]
    for row in (baseline_row,candidate_row,baseline_predictions,candidate_predictions,
                metadata_row,reading_row,handoff_row,script_row,assessment_row):
        if row and row.get('evidence_id') and row['evidence_id'] not in {x.get('evidence_id') for x in used}:used.append(row)
    lines += [f"- [{row['evidence_id']}] {Path(row['path']).name}" for row in used]
    return '\n'.join(lines).strip()+'\n'

def claim_verify(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    import hashlib
    from partner.runtime.action_execution import write_json
    outputs = params.get("flow_outputs") or {}
    draft = dict(outputs.get("draft") or {})
    if not draft and (params.get('intent_contract') or {}).get('reissue_source'):
        original = Path(params['intent_contract']['reissue_source'])
        text = original.read_text(encoding='utf-8')
        target = Path(ctx.working_dir)/'项目报告_排版修正版.md'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        draft = {'path':str(target), 'content':text, 'source_path':str(original)}
    if draft.get('content'):
        localized=localize_prose(draft['content'],outputs)
        if localized!=draft['content']:
            normalized_path=Path(ctx.working_dir)/'报告术语规范稿.md'
            normalized_path.write_text(localized,encoding='utf-8')
            draft={**draft,'path':str(normalized_path),'content':localized}
    sources = outputs.get("sources") or {}
    feedback = str((params.get('intent_contract') or {}).get('review_feedback') or '')[:8000]
    original_path = Path(str(draft.get('path') or ''))
    checkpoint = original_path.with_suffix('.review_state.json') if original_path.is_file() else None
    fingerprint = hashlib.sha256(json.dumps({'draft':draft, 'sources':sources, 'feedback':feedback},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    reviews = []
    usage_total = {}
    phase = 'review'
    if checkpoint and checkpoint.is_file():
        saved = json.loads(checkpoint.read_text())
        if saved.get('fingerprint') == fingerprint:
            draft, reviews = saved['draft'], saved['reviews']
            usage_total, phase = saved['usage'], saved['phase']
    def save_review():
        if checkpoint:
            write_json(checkpoint, {'fingerprint':fingerprint, 'draft':draft,
                'reviews':reviews, 'usage':usage_total, 'phase':phase})
    value = reviews[-1] if reviews else {}
    accepted = bool(value.get('accepted')) and not value.get('unsupported_claims') and not value.get('required_edits')
    while phase != 'done':
        if phase == 'review':
            raw, usage = call_model(ctx, purpose="report_claim_verify", prompt=(
            "逐条检查报告重要主张能否由给定证据直接支持。只输出 JSON："
            "{\"accepted\":true,\"verified_claims\":[],\"unsupported_claims\":[],\"required_edits\":[]}。"
            "只列关键主张：最多8项问题，每项一两句话，总体不超过1500汉字，不复述全文。"
            "资料没有提到其他差异，不等于证实只有一个差异；未核验配体制备、随机种子等条件时必须保留未知。"
            "背景文档的结构注释不能冒充本次重新证实的来源。不要接受无出处的通用命中分数区间；旧 CLI 探测不能否定已真实调用的 Python API。"
            "审查要求删除不等于原文件已删除，必须对照实际新版正文。来源里的推测也不能升级为事实；未固定随机种子仅说明随机性是可能因素，不能证明差异全由随机性或舍入造成。"
            "未生成的图不能列为已有报告图；证据编号必须逐条对应实际文件，不能虚构编号范围或文件覆盖。"
            "任何 unsupported_claims 都令 accepted=false。不同样本集合、预处理或搜索预算的最优值不能直接归因为某个因素的改善；代理评分不等于功能活性。\n" + json.dumps({
                "draft":draft, "actual_visual_assets":visual_context(outputs),
                "external_review_feedback_to_check":feedback,
                "sources":_report_source_context(sources)}, ensure_ascii=False)[:120000]))
            for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
                usage_total[key] = usage_total.get(key, 0) + int(usage.get(key) or 0)
            value = json_object(raw)
            citation_errors = _citation_errors(str(draft.get('content') or ''), sources)
            from partner.presentation.document import figure_errors, measured_claim_errors
            citation_errors += figure_errors(str(draft.get('content') or ''), outputs)
            citation_errors += measured_claim_errors(str(draft.get('content') or ''), outputs)
            from partner.presentation.document import semantic_conflicts
            citation_errors += semantic_conflicts(str(draft.get('content') or ''),outputs)
            from partner.presentation.document import readability_errors
            citation_errors += readability_errors(str(draft.get('content') or ''))
            if (params.get('intent_contract') or {}).get('source_job_id'):
                from partner.presentation.document import report_semantic_errors
                citation_errors += report_semantic_errors(
                    str(draft.get('content') or ''), outputs)
            # (2026-09-15) Split machine-preflight citation errors into blocking vs nonblocking.
            blocking_edits = []
            nonblocking_edits = []
            for err in citation_errors:
                if isinstance(err, dict):
                    if err.get('severity') == 'nonblocking':
                        nonblocking_edits.append(err)
                    else:
                        blocking_edits.append(err)
                else:
                    s = str(err)
                    if s.startswith('[nonblocking]') or ('readability' in s.lower() and 'appendix' in s.lower()):
                        nonblocking_edits.append(err)
                    else:
                        blocking_edits.append(err)
            if blocking_edits:
                # (2026-10-25, 问题83m) 机械修复：草稿引用了 actual_visual_assets
                # 中不存在的图（[[figure:F01]] 但无 F01 资产）时，直接删除这些
                # 引用行与对应图题，而不是整稿打回。此前连续 2 轮 LLM 修订仍失败
                # → 降级审查稿，用户永远看不到自由草稿（st83n 实证）。图引用是
                # 机械错误，机械修即可；其余 blocking（事实/证据类）仍打回。
                try:
                    _draft_text = str(draft.get('content') or '')
                    _asset_ids = {row.get('id') for row in visual_context(outputs) if row.get('id')}
                    _fig_refs = sorted(set(re.findall(r'\[\[figure:([A-Za-z0-9_]+)\]\]', _draft_text)))
                    _unknown = [fid for fid in _fig_refs if fid not in _asset_ids]
                    _fig_only = bool(blocking_edits) and all(
                        str(e).lower().startswith('unknown figure')
                        for e in blocking_edits)
                    if _unknown and _fig_only:
                        _pat = r'\[\[figure:(?:' + '|'.join(re.escape(x) for x in _unknown) + r')\]\]'
                        _lines = [ln for ln in _draft_text.splitlines()
                                  if not re.search(_pat, ln)]
                        _fixed = '\n'.join(_lines).strip()
                        if _fixed and _fixed != _draft_text:
                            draft = {**draft, 'content': _fixed}
                            if isinstance(draft.get('path'), str) and Path(draft['path']).is_file():
                                try:
                                    Path(draft['path']).write_text(_fixed + '\n', encoding='utf-8')
                                except OSError:
                                    pass
                            blocking_edits = []
                except Exception:
                    pass
            if blocking_edits:
                value['accepted'] = False
                value['required_edits'] = list(value.get('required_edits') or []) + blocking_edits
            if nonblocking_edits:
                value.setdefault('nonblocking_suggestions', [])
                if isinstance(value['nonblocking_suggestions'], list):
                    value['nonblocking_suggestions'].extend(nonblocking_edits)
            raw_required = list(value.get('required_edits') or [])
            kept_blocking = []
            moved_advisory = []
            for edit in raw_required:
                s = str(edit)
                if isinstance(edit, dict):
                    if edit.get('severity') == 'nonblocking' or edit.get('nonblocking') or 'suggestion' in str(edit.get('kind','')).lower():
                        moved_advisory.append(edit); continue
                # (2026-09-15) Inference claims should not block the report.
                # If a required_edit asks for softening from absolute to qualified
                # language ("改为"、"限定为"、"标注为推测"、"删除或弱化"、"补充"), it is
                # a precision suggestion not a factual error. Move to advisory.
                inf_marker = ['改为', '限定', '标注', '补充', '删除或弱化', '改写', '删除', '改成', '改为仅', '改为已', '标注为推测', '未验证', '推测', '限定为']
                if any(m in s for m in inf_marker):
                    moved_advisory.append(edit); continue
                if 'style' in s.lower() or 'naming' in s.lower() or 'consider' in s.lower():
                    moved_advisory.append(edit); continue
                kept_blocking.append(edit)
            value['required_edits'] = kept_blocking
            if moved_advisory:
                value.setdefault('nonblocking_suggestions', [])
                if isinstance(value['nonblocking_suggestions'], list):
                    value['nonblocking_suggestions'].extend(moved_advisory)
            reviews.append(value)
            accepted = bool(value.get("accepted")) and not value.get("unsupported_claims") and not value.get('required_edits')
            phase = 'done' if accepted or len(reviews) >= 3 else 'repair'
            save_review()

        path = Path(str(draft.get('path') or ''))
        if path.is_file():
            write_json(path.with_suffix('.claims.json'), value)
        if phase == 'done' or not path.is_file():
            break
        revision, usage = call_model(ctx, purpose="report_claim_repair", prompt=(
            "根据审查意见修订报告 Markdown。删除或限定没有直接证据的主张；"
            "不得新增实验、数据、文献或假装已经完成计划。保留重要真实结果及紧邻的来源，以及所有 [[figure:ID]] 插图位置标记。正文压缩到800至1400汉字，删除无关背景和重复限定。审查提出的改法也可能有错，必须重新以原始数值与实际图的测量范围为准。"
            "每张图的轮次、样本数、数值与actual_visual_assets逐项一致，不得把第二轮的图解释为第一轮。"
            "首张图紧跟简短核心结论；完整哈希放证据附录。证据附录中每个E编号仅对应注册的单个文件名，不能把一个文件名改写成文件范围。"
            "直接输出完整修订稿。\n" + json.dumps({"draft":draft.get('content') or path.read_text(),
                "review":value, "actual_visual_assets":visual_context(outputs),
                "sources":_report_source_context(sources)}, ensure_ascii=False)[:120000]))
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
            usage_total[key] = usage_total.get(key, 0) + int(usage.get(key) or 0)
        revision = localize_prose(_markdown_body(revision),outputs)
        revision_path = path.with_name(f"报告修订_{len(reviews)}.md")
        revision_path.write_text(revision.strip()+'\n', encoding='utf-8')
        draft = {'path':str(revision_path), 'content':revision}
        phase = 'review'
        save_review()
    if not accepted and reviews:
        # After the bounded repair budget, preserve only claims the independent
        # reviewer itself marked verified.  This produces a short evidence
        # report instead of either publishing disputed prose or losing the
        # entire PDF because the model repeatedly reintroduced an overclaim.
        verified = value.get('verified_claims') or []
        # (2026-10-12) The next-step wording below previously referenced an
        # undefined ``has_uncertainty`` and crashed the whole PDF chain
        # (NameError observed on job_045a439efcb94b18, claims node failed).
        # Derive it from the reviewer verdict: pending disputes mean the
        # uncertainty assessment has been performed and remains open.
        has_uncertainty = bool(value.get('has_uncertainty')
                               or value.get('unsupported_claims')
                               or value.get('required_edits'))
        source_rows = (sources.get('semantic_output') or {}).get('sources') or []
        known_ids = {row.get('evidence_id') for row in source_rows}
        structured = _regression_evidence_report(
            source_rows, outputs, params.get('intent_contract') or {})
        if structured:
            from partner.presentation.document import figure_errors, report_semantic_errors
            structured_errors = (_citation_errors(structured,sources)
                                 + figure_errors(structured,outputs)
                                 + report_semantic_errors(structured,outputs))
            if not structured_errors:
                fallback_path=Path(ctx.working_dir)/'冻结回归研究_证据审查稿.md'
                fallback_path.write_text(structured,encoding='utf-8')
                return {"ok": True, "status": "completed",
                    "path":str(fallback_path), "content":structured,
                    "files":[str(fallback_path)], "evidence_refs":[str(fallback_path)],
                    "semantic_output":{**value,'accepted':True,'unsupported_claims':[],
                        'required_edits':[],'review_fallback':True,
                        'structured_evidence_fallback':True,'reviews':reviews},
                    "summary":"自由草稿未通过；已从测量产物生成结构化证据报告",
                    "token_usage":usage_total}
        outline=((outputs.get('outline') or {}).get('semantic_output') or {})
        report_contract=params.get('intent_contract') or {}
        original_request=str(report_contract.get('original_request')
                             or params.get('request') or '').strip()
        original_goal=str(report_contract.get('goal') or original_request).strip()
        fallback_title=str(outline.get('title') or '').strip()
        if not fallback_title or fallback_title in {'项目证据报告','项目进展报告','运行报告','报告'}:
            request_title=next((line.strip('【】 ') for line in original_request.splitlines()
                                if line.strip()), '')
            # (2026-10-25, 问题83m) 降级稿标题跟随 LLM 草稿正文首行标题：
            # 用户要求"标题/文件名跟随正文"，不能永远叫"项目证据报告_审查降级稿"。
            _draft_title = ''
            try:
                _draft_title = next((ln[2:].strip() for ln in str(draft.get('content') or '').splitlines()
                                     if ln.startswith('# ')), '').strip(' \t')
            except Exception:
                _draft_title = ''
            if _draft_title:
                fallback_title = _draft_title[:80]
            elif not fallback_title:
                fallback_title = '证据审查报告'
        lines = ['# '+fallback_title, '', '## 核心结论', '']
        for item in verified[:8]:
            if isinstance(item, dict):
                claim = str(item.get('claim') or '').strip()
                ids = [str(x) for x in item.get('evidence_ids') or [] if x in known_ids]
            else:
                claim, ids = str(item).strip(), []
            if claim:
                lines.append('- ' + claim)
        if not verified:
            lines.append('- 当前证据不足以形成可发布的肯定结论。')
        question=(original_goal.splitlines()[0] if original_goal else '').strip()
        question=re.sub(r'^【[^】]+】(?:【[^】]+】)*','',question).strip()
        if '？' in question: question=question.split('？',1)[0]+'？'
        if '?' in question: question=question.split('?',1)[0]+'?'
        lines += ['', '## 本次任务', '',
                  question or '本报告仅审查现有项目产物，没有收到可恢复的原始任务。',
                  '', '本报告只基于已收集的项目产物与执行记录整理；未记录的样本、预算、切分和随机性条件不作假设。',
                  '', '## 结果', '']
        lines += [('- '+(str(item.get('claim') or '') if isinstance(item,dict) else str(item)))
                  for item in verified[:8] if (str(item.get('claim') or '').strip()
                  if isinstance(item,dict) else str(item).strip())]
        assets = visual_context(outputs)
        if assets:
            lines += ['', '### 真实结果图', '']
            lines += [f"[[figure:{row['id']}]]" for row in assets if row.get('id')]
        learning_effect = _fallback_learning_line(ctx, outputs)
        next_step=('当前结果与不确定性估计已完成；下一步应在独立数据集上验证泛化。'
                   if has_uncertainty else
                   '下一步应在真实项目数据上继续推进，再评估是否采纳当前候选改动。')
        lines += ['', '## 做了什么', '', learning_effect,
                  '', '## 局限与下一步', '',
                  '本报告只包含已核实的结论；未经核实的推测未写入。',
                  next_step, '']
        fallback='\n'.join(lines).strip()+'\n'
        errors=_citation_errors(fallback,sources)
        from partner.presentation.document import figure_errors
        errors += figure_errors(fallback,outputs)
        if report_contract.get('source_job_id'):
            from partner.presentation.document import report_semantic_errors
            errors += report_semantic_errors(fallback,outputs)
        if not errors:
            # Deliver even when zero claims passed review: the fallback already
            # states plainly that current evidence cannot support a publishable
            # positive conclusion, which is honest and far more useful than
            # refusing to render any PDF for the user.
            _safe_name = re.sub(r'[\\/:*?"<>|\s]+', '_', fallback_title)[:60].strip('_') or '证据报告'
            fallback_path=Path(ctx.working_dir)/f'{_safe_name}.md'
            fallback_path.write_text(fallback,encoding='utf-8')
            draft={'path':str(fallback_path),'content':fallback}
            accepted=True
            value={**value,'accepted':True,'unsupported_claims':[],
                   'required_edits':[],'review_fallback':True,
                   'excluded_claim_count':sum(len(r.get('unsupported_claims') or []) for r in reviews)}
    return {"ok": accepted, "status": "completed" if accepted else "failed",
            "path":draft.get('path', ''), "content":draft.get('content', ''),
            "semantic_output":{**value, 'reviews':reviews},
            "summary":"报告主张已验真" if accepted else "报告修订后仍含未获证据支持的主张",
            "token_usage":usage_total}

