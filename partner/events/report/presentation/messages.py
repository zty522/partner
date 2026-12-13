"""messages — presentation layer (split 2026-12-10)."""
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
from .common import (_fallback_result_message, _humanize_internal_terms, _message_dod_inject, _number_fact_inject, _recent_assistant_messages, _sentence_overlap, _verified_benchmark_fallback, _verified_project_benchmark_fallback)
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


def notification_decide(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    summary = dict(params.get("summary") or {})
    contract=params.get('intent_contract') or {}
    if contract.get('report_job_id'):
        from partner.presentation.notifications import with_report_context
        with_report_context(_ctx,params)
        return {'ok':True,'status':'completed','notify':True,'notification_kind':'final','summary':'根据已核验报告更新交付说明'}
    if contract.get('waiting_for_job') or contract.get('failure_for_job'):
        target=Path(_ctx.workspace)/'state/application/jobs'/f"{contract.get('failure_for_job') or contract['waiting_for_job']}.json"
        running=json.loads(target.read_text()) if target.is_file() else {}
        failed=bool(contract.get('failure_for_job'))
        active=running.get('status')=='failed' if failed else running.get('status') in {'running','dispatched'}
        return {'ok':True,'status':'completed','notify':active,'notification_kind':'blocked' if failed else 'waiting',
                'semantic_output':{'actual_job_status':running.get('status'),'current_stage':running.get('current_event_id')},
                'summary':'任务仍在运行' if active else '等待通知已经过时，不再发送'}
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    if not summary and outputs:
        summary = {
            "business_delta": any(bool(row.get("business_delta")) for row in outputs.values() if isinstance(row, dict)),
            "learning_delta": any(bool(row.get("learning_delta")) for row in outputs.values() if isinstance(row, dict)),
            "evolution_delta": any(bool(row.get("evolution_delta")) for row in outputs.values() if isinstance(row, dict)),
            "requires_human": any(bool(row.get("requires_human")) for row in outputs.values() if isinstance(row, dict)),
            "notification_kind": "blocked" if any(
                row.get("status") == "failed" for row in outputs.values() if isinstance(row, dict)
            ) else "final",
        }
    route=(outputs.get('route') or outputs.get('resume') or {}).get('semantic_output') or {}
    if route.get('primary_route') in {'continue', 'continue_project'} and summary.get('notification_kind')=='final':
        summary['notification_kind']='progress'
    # (2026-10-30 P1a 机制门/用户验收实证) R17 静默根因：continue_project 时
    # kind=progress 不在 notify 集合 → notify=false → compose..send 全 skipped，
    # 用户只收到受理回执+PDF，15min 无任何过程消息。progress 是"过程节拍"
    # 的载体，必须可 notify（去重由 message_deduplicate 负责）。
    notify = bool(summary.get("requires_human") or summary.get("business_delta")
                  or summary.get("learning_delta") or summary.get("evolution_delta")
                  or summary.get("notification_kind") in {"milestone", "blocked", "final", "progress"})
    return {"ok": True, "status": "completed", "notify": notify, "notification_kind":summary.get("notification_kind","routine"),
            "summary": "需要用户可见通知" if notify else "仅保留本地 Event Summary"}

def message_compose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.presentation.notifications import waiting_message,with_report_context,with_waiting_context
    params=with_waiting_context(ctx,with_report_context(ctx,params))
    waiting=waiting_message(ctx,params)
    if waiting is not None:
        return {'ok':bool(waiting),'status':'completed' if waiting else 'failed','message':waiting,'summary':waiting,'runtime_projection':True}
    from partner.routing import is_quick
    if is_quick(params):
        _quick_outputs = params.get("flow_outputs") or {}
        _quick_parts: list[str] = []
        for _node in ("execute", "verify"):
            _row = _quick_outputs.get(_node) or {}
            if not isinstance(_row, dict):
                continue
            _text = str(_row.get("outcome") or _row.get("summary") or "").strip()
            if _text:
                _quick_parts.append(_text)
        _quick_message = ("\n\n".join(_quick_parts)[:4000]
                          or str(params.get("request") or "任务已完成").strip())
        _quick_ws = str(getattr(ctx, "workspace", "") or "")
        if _quick_ws:
            _quick_message = _quick_message.replace(_quick_ws, "工作区")
        _quick_message = _quick_message.replace("`", "")
        return {"ok": True, "status": "completed", "message": _quick_message,
                "summary": _quick_message[:500], "evidence_refs": []}
    outputs = params.get("flow_outputs") or {}
    # Structured evidence digest: deterministic extraction of the measured
    # numbers the execution chain produced, so the composed message can quote
    # them instead of sending the user to the report
    # (2026-12-08: receipts were truncated at every hop, the bubble lost them).
    _digest = build_evidence_digest(outputs)
    _digest_block = digest_prompt_block(_digest)
    # Check for explicit PDF format failure to trigger sanitized fallback
    pdf_status = (outputs.get('pdf_format') or {}).get('status')
    report_ack_ok = (outputs.get('report_ack') or {}).get('ok')
    if pdf_status == 'failed' or report_ack_ok is False:
        fallback_msg = "任务已处理，但PDF报告生成/投递失败。详细日志已存档。"
        return {'ok': True, 'status': 'completed', 'message': fallback_msg,
                'summary': fallback_msg[:500], 'evidence_refs': []}
    narrative_output = outputs.get('narrative') or outputs.get('finalize') or {}
    narrative = narrative_output.get('semantic_output') or {}
    if narrative and params.get('node_id') == 'compose':
        message = str(narrative.get('milestone_message') or narrative.get('headline') or '').strip()
        if message:
            message = _humanize_internal_terms(message)
            message = append_missing_numbers(message, _digest)
            return {'ok': True, 'status': 'completed', 'message': message,
                    'summary': message[:500],
                    'evidence_refs': list(narrative_output.get('evidence_refs') or [])}
    assessment = (outputs.get('assess') or {}).get('semantic_output') or {}
    benchmark = assessment.get('benchmark_result') if isinstance(assessment, dict) else {}
    if (params.get('node_id') == 'compose' and isinstance(benchmark, dict)
            and benchmark.get('valid') is True):
        comparison = benchmark.get('comparison') or {}
        baseline = comparison.get('baseline_value')
        candidate = comparison.get('candidate_value')
        message = (
            f'冻结实验已完成：加入预先声明的目标级特征后，RMSE 从 {baseline:.3f} '
            f'降至 {candidate:.3f}，超过预期改善阈值；配对样本、执行一致性和防泄漏护栏均通过。'
            '来源约束的主动学习交接文件已被下一研究轮实际引用；这项学习是否改善指标不由本消息单独归因。'
        ) if isinstance(baseline, (int, float)) and isinstance(candidate, (int, float)) else (
            '冻结实验已由确定性评价器完成并确认有效；前置主动学习交接已被下一研究轮实际消费。'
            '详细方法、结果、图表和限制写入研究报告。')
        message = _humanize_internal_terms(message)
        return {'ok': True, 'status': 'completed', 'message': message,
                'summary': message,
                'evidence_refs': list((outputs.get('assess') or {}).get('evidence_refs') or [])}
    if params.get('node_id') == 'final_compose':
        final = outputs.get('final_summary') or {}
        semantic = final.get('semantic_output') or {}
        final_message = str(semantic.get('message') or final.get('message') or '').strip()
        if (final.get('status') == 'completed'
                and semantic.get('evidence_verified') is True
                and final_message):
            final_message = _humanize_internal_terms(final_message)
            return {'ok':True, 'status':'completed', 'message':final_message,
                    'summary':final_message[:500],
                    'evidence_refs':list(final.get('evidence_refs') or [])}
    direct = str((params.get("flow_outputs") or {}).get("answer", {}).get("answer") or "")
    # 56b: execute 的原始回答可能是"计划文本/待办 JSON/代码片段"而非真实结果。
    # 这类内容不能直接当总结消息发给用户（会让消息变成英文计划+代码），
    # 过滤后落入下方 LLM 人话生成，由业务产出/结算证据驱动真实总结。
    _plan_like = re.search(r'(?i)\b(I will|I will now|Let me|Here is|下一步|计划|```(?:python|bash|sh|shell)|将在|让我|我将)', direct)
    _action_json = re.search(r'\{\s*"action"\s*:\s*"(?:write_file|arxiv_search|bash)', direct)
    if direct and not _plan_like and not _action_json:
        # Keep the real answer intact for independent review. Repeated prose
        # rewrites anchored to an intent summary can amplify its misconceptions.
        direct = _humanize_internal_terms(direct)
        return {"ok":True, "status":"completed", "message":direct,
                "summary":direct[:500], "evidence_refs":[]}
    # Sprint 37: surface the round's real business output at the top of the
    # prompt so the composer cannot miss it and report "no new output" when
    # execute actually produced business_delta artifacts.
    business_note = ""
    try:
        executed = (params.get("flow_outputs") or {}).get("execute") or {}
        exec_sem = executed.get("semantic_output") or {}
        if exec_sem.get("business_delta"):
            art = exec_sem.get("artifacts") or exec_sem.get("files") or []
            art_str = "、".join(str(a) for a in art[:3]) if art else "（见 summary）"
            business_note = ("\n【本轮业务产出（必须优先如实报告，不得说没有产出）】"
                             "execute 已产生业务变更："
                             + str(executed.get("summary") or "")[:260]
                             + "；产物：" + art_str + "\n")
    except Exception:
        business_note = ""
    # v8（断点D）：结算/验证结果披露注入——业务被 falsified 时用户必须知道，
    # 禁止"调研完成"式隐瞒（r7 job_da24b9c1d5184b5a 最终消息即漏报 falsified）。
    settle_note = ""
    try:
        settle_row = (params.get("flow_outputs") or {}).get("core_settlement") or {}
        settle_sem = settle_row.get("semantic_output") if isinstance(settle_row, dict) else {}
        settlement = settle_sem.get("settlement") if isinstance(settle_sem.get("settlement"), dict) else {}
        verify_row = (params.get("flow_outputs") or {}).get("verify") or {}
        verify_sem = verify_row.get("semantic_output") if isinstance(verify_row, dict) else {}
        verdict = verify_sem.get("verdict_report") if isinstance(verify_sem.get("verdict_report"), dict) else {}
        outcome = str(settlement.get("outcome") or "")
        fail = str(verdict.get("fail_layer") or "")
        missing = [str(m) for m in (verdict.get("missing_evidence") or [])]
        parts = []
        if outcome:
            parts.append(f"结算判定={outcome}")
        if fail:
            parts.append(f"未过层={fail}")
        if missing:
            parts.append(f"原因={'；'.join(missing[:3])}")
        if parts:
            settle_note = ("\n【本轮业务结果·必须如实报告】本轮业务执行经验证/结算判定："
                           + "；".join(parts) + "。"
                           + ("用用户语言：这轮的实质改动没有被验收认可，先说清楚卡在哪，"
                              "再报告已完成的部分（如报告/学习）。" if (outcome == 'falsified' or fail) else
                              "本轮业务通过验收，正常汇报结果即可。")
                           + "\n")
    except Exception:
        settle_note = ""
    # A1（2026-10-31）：数字事实表确定性注入——消息正文出现的数字必须来自
    # flow 数值产物（grouped_metrics.json 等），禁止 LLM 自由发挥数字。
    _fact_block, _fact_table = _number_fact_inject(ctx, params)
    _style_hint = str((params.get("intent_contract") or {}).get("response_style_hint") or "").strip()
    _preference_block = (f"\n【用户偏好（仅影响表达方式，不得改变事实/质量结论）】{_style_hint}\n"
                         if _style_hint else "")
    prompt_text = (
        business_note + settle_note + _preference_block +
        "你是用户的长期工作伙伴，刚做完一件事，像朋友发消息一样用网页会话自然汇报。写作要求：\n"
        "1. 说人话：像微信聊天一样自然、口语化，可以用'我'，句子别太长；不要公文腔，不要罗列脚本名、哈希、英文指标和内部代号，不要自我表扬。\n"
        "2. 按需组织、不硬凑：先一句话说做了什么或结果如何；再说这对用户意味着什么（发现了什么/解决了什么/卡在哪）；需要时最后说下一步打算或需要用户做什么。简单情况一两句，重要进展三五句。\n"
        "3. 真实优先：只说自己实际做的；没做的别说'正在做'，计划中的说'打算'，不确定的说'可能'；旧轮结果别当新发现。\n"
        "4. 面向用户：解释结果的意义而不堆细节；精确位置、数字清单和核验细节放报告。"
        "研究/项目汇报不能只说“详见交付物/报告”：必须把主要发现、关键证据和限制写进消息正文，"
        "正文是用户看到的首要内容；篇幅以讲清为准，可以比报告更完整，交付物只是辅助。\n"
        "5. 不自夸：不说'已诚实标记''证据扎实''完整收口'这类评价自己的话，直接说具体做成什么、还缺什么。\n"
        "6. 失败如实说：若本轮业务改动未通过验证/结算（见【本轮业务结果】），先如实说'这轮的改动还没通过验收/被卡在XX'，再说什么完成了（如报告、学习）；"
        "不得用'调研完成/任务完成'掩盖业务未推进，也不得把计划说成已做。\n"
        "7. 硬约束（评审会检查，超了会被打回）：整条消息最多出现四个核心数字；若提供了【实测数据】，"
        "必须至少引用其中两个关键数字（如耗时/数量/状态码/成功率），数值与【实测数据】完全一致，禁止改成近似值；"
        "不要用'第1轮/第2轮/第3轮'或'段落1/段落2'式分段罗列，"
        "需要轮次或顺序感时用'前几轮''最后一轮''先后'等自然说法；不要列文件清单、编号列表和路径；"
        "模型名/版本号等数字用'几个模型''Qwen 系列'这类概括表达，除非用户点名要具体数值。\n"
        "7b. **轮次衔接与整体性（2026-10-25 问题83m）**：消息要让用户清楚知道'这一轮处于整个任务的第几步'。"
        "如果最近已汇报过上一轮结果（见【最近已发消息】），开头用一两句话自然承接上一轮（如'上一轮查了X，结论是Y；"
        "这一轮我做了Z'），再讲本轮的新进展；结尾若有下一步（见事实参考里的 continuation/下一步），说一句'下一步打算…'。"
        "多轮任务的每条消息都要让用户能对上'第几轮、做了什么、现在到哪了'，像连续对话而不是孤立片段。"
        "单轮简单任务不受此约束，保持简短即可。\n"
        "8. 报告状态如实（2026-10-25 问题83k）：只有在事实参考中确实出现 PDF 产物路径/文件时才说'报告已生成/已投递'；"
        "若事实参考里没有 PDF 文件，最多说'会生成报告/将整理成报告'或直接说明本轮结果，禁止凭空说'正式 PDF 报告已经生成'。\n"
        "9. 指标口径纪律（2026-10-26 问题83o）：实验结果同时含 in-distribution（自身/内部）与 OOD（外部数据集）指标时，"
        "核心结论必须先报模型自身能力（如'内部数据平均误差约 6 岁'），再报外部数据集泛化掉点（如'换到外部数据误差升到 20–70 岁，跨数据集不可用'）；"
        "禁止把跨数据集混合的'整体/ALL'口径数字当作模型精度放在首位；若必须提混合口径，明确标注'这是多个数据集合并后的口径，不代表模型本身精度'。\n"
        "10. **认人锚点（2026-10-30 P1a）**：开头必须自然呼应用户原始请求里真正关心的事（见【用户原始请求】），"
        "像接着用户的话说，不许凭空开场；多轮任务先承接上一轮。\n"
        "11. **关键坑如实（2026-10-30 P1a）**：这轮卡过什么（数据拿不到/指标不符/结论被推翻/工具失败）必须说清卡在哪、"
        "怎么绕的或还剩什么没通；没卡过就写'这轮比较顺'，不许略过也不许编。\n"
        "12. **一句话总结（2026-10-30 P1a）**：结尾必须有以'一句话总结：'开头的收束句，一句话讲清这轮达成了什么；"
        "评审会检查这一条，缺了会被打回。\n"
        + _message_dod_inject(params)
        + ("这是简单问答，保持一到两句话，不要扩写。原始回答=" + direct + "\n" if direct else "")
        + "\n消息目的与实际等待状态=" + json.dumps({k:(params.get("intent_contract") or {}).get(k) for k in ("notification_kind","running_snapshot")},ensure_ascii=False)
        + "\n\n【事实参考】（仅帮你判断真实状态，不影响上述人话要求；没有对应字段就略过）\n"
        + "自进化终汇报：release.status=rejected_full_regression 意味着全量回归没过、没进生产；not_applied 意味着本轮无变更建议；applied/production_effective 意味着进了生产；其余为 inconclusive。decision=validated_shadow 隔离实验过、全量未过；no_change_verified 独立验证无改动；promoted 隔离过（是否进生产看 release.status）；inconclusive 证据不足。轮次完成数：flow_type=project_cycle_round 且 completed_node_ids 长度≥6 则该轮完成。禁止编造记录里不存在的术语和数字指标；拿不准就省略。\n"
        + "若本轮 execute/verify 有真实业务产出（新产物/新证据/新指标），必须优先报告它对目标的影响；自进化判定放后面，不得因报告自进化而隐瞒业务结果。若真跑了自进化，用通俗话说：跑到了哪一步、针对什么问题、最后判定是什么（拒绝/未通过/进生产/无修改建议，用'自进化判定'开头）、是否记入了问题清单；'未通过'要说明是候选没修好还是测试本身不合格。\n"
        + "以上事实参考仅在本消息作为最终汇报且记录中确实存在 autoevolution 节点的 decision/governance 输出时才报告自进化；否则完全不要提自进化、回归测试、生产环境、全量验证这些词。记录中没有的判定一律不写。简单问答不受影响。\n"
        + _recent_assistant_messages(ctx, params)
        + event_facts(params, max_chars=20000)
        + _digest_block
        + _fact_block
    )
    raw, usage = call_model(ctx, purpose="message_compose", prompt=prompt_text)
    raw = _humanize_internal_terms(raw)
    # Deduplicate consecutive identical sentences/phrases to improve readability
    # and remove redundant placeholders often generated by LLMs.
    if raw:
        parts = re.split(r'(?<=[。！？；])', raw)
        cleaned_parts = []
        last_part = None
        for part in parts:
            stripped = part.strip()
            if not stripped:
                continue
            if stripped == last_part:
                continue
            cleaned_parts.append(part)
            last_part = stripped
        raw = ''.join(cleaned_parts).strip()
    # (2026-10-30 P1a/机制门2·产物双回读) 与生成路径不同的确定性检查回读
    # 消息正文（机器词/认人锚点/一句话总结/数字节制），结果记入 semantic_output
    # 供监督与复盘取证；不改变正文（DoD 清单已前置注入，此处只审计留痕）。
    try:
        from partner.quality.dod import check_message
        _dod = check_message(raw, str((params.get("intent_contract") or {}).get("original_request")
                                      or params.get("request") or ""))
    except Exception:  # noqa: BLE001
        _dod = {"ok": True, "issues": ["quality.dod 不可用"]}
    # A1（2026-10-31）数字一致性断言：消息正文数字必须 ⊆ 数字事实表。
    # 命中表外数字 → 触发一次重写（带被打回数字清单）；重写仍不过则保留首稿、
    # 审计记录未闭合（监督可据此打回/人工介入）。
    if _fact_table.get("numbers"):
        _num_check = _number_consistency_check(raw, _fact_table)
        if not _num_check["ok"]:
            # (2026-10-31 A15 实机) 组名打回同带，避免重写稿仍留错位组名。
            _group_reject = ""
            _ug = _num_check.get("unmatched_groups") or []
            if _ug:
                _group_reject = ("\n【组名一致性打回】上一稿消息出现不在事实表内的组名："
                                 + "、".join(str(x) for x in _ug[:6])
                                 + "。事实表合法组名为：" + "、".join(
                                     str(x) for x in (_fact_table.get("group_labels") or []))
                                 + "。重写时必须使用事实表组名，不得沿用用户请求里的旧组名。")
            try:
                _retry, _retry_usage = call_model(ctx, purpose="message_compose", prompt=(
                    prompt_text
                    + "\n【数字一致性打回】上一稿出现不在【数字事实表】内的数字："
                    + "、".join(str(x) for x in _num_check["unmatched"][:8])
                    + "。请重写消息：只能引用事实表内数字，删除或替换这些表外数字，其余内容保持。"
                    + _group_reject))
                _retry = _humanize_internal_terms(_retry)
                if _retry:
                    _parts = re.split(r'(?<=[。！？；])', _retry)
                    _cleaned = []
                    _last = None
                    for _p in _parts:
                        _s = _p.strip()
                        if _s and _s != _last:
                            _cleaned.append(_p)
                            _last = _s
                    _retry = ''.join(_cleaned).strip()
                _num_check2 = _number_consistency_check(_retry, _fact_table)
                if _num_check2["ok"]:
                    raw = _retry
                    usage = _retry_usage
                    _num_check = _num_check2
            except Exception:  # noqa: BLE001 —— 重写失败不影响主链，审计留痕
                pass
        _dod["number_consistency"] = _num_check
        if not _num_check.get("ok"):
            _dod.setdefault("issues", []).append("数字/组名一致性未闭合（详见 number_consistency）")
    # Numeric guard: the composed prose dropped the measured numbers -> append
    # the deterministic 「实测数据」 line so the user bubble keeps the facts.
    _digest_missing = missing_facts(raw, _digest)
    if _digest_missing:
        raw = append_missing_numbers(raw, _digest)
        _dod["evidence_digest_appended"] = [f.get("label") for f in _digest_missing[:4]]
    return {"ok": True, "status": "completed", "message": raw,
            "summary": raw[:500], "token_usage": usage,
            "evidence_digest": _digest,
            "quality_audit": _dod}

def _message_limit(params: dict[str, Any]) -> int:
    """Research/project reports need room for findings, not just an artifact pointer."""

    contract = params.get('intent_contract') if isinstance(params.get('intent_contract'), dict) else {}
    flow_type = str(params.get('flow_type') or contract.get('flow_type') or '')
    workstream = str(contract.get('workstream_type') or '')
    research = bool(contract.get('research_intent')) or flow_type in {
        'project_iteration', 'research_brief', 'research_explain', 'project_cycle_round'
    } or workstream in {'project_research', 'research_brief'}
    # No user-visible length cap: the model decides how much is needed to
    # explain the work.  Research/project reports must not be compressed into a
    # short status note; short chat answers simply stay short naturally.
    return 10**9


def message_critic(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.presentation.notifications import waiting_message,with_report_context,with_waiting_context
    params=with_waiting_context(ctx,with_report_context(ctx,params))
    waiting=waiting_message(ctx,params)
    if waiting is not None:
        return {'ok':bool(waiting),'status':'completed' if waiting else 'failed','message':waiting,'summary':'已对照当前任务状态核验等待通知','runtime_projection':True}
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    message = str(params.get("message") or prior.get("message") or "")
    initial_message = message  # Sprint 37: composer's original, used on format degrade
    answer_receipts=((params.get('flow_outputs') or {}).get('answer',{}).get('semantic_output') or {}).get('runtime_status',{})
    if answer_receipts and getattr(ctx,'workspace',None) and getattr(ctx,'job_id',None):
        from partner.runtime.status_context import runtime_status
        current_receipts=runtime_status(ctx,params)
        if current_receipts.get('jobs'):answer_receipts=current_receipts
    facts = (json.dumps({'original_user_request':params.get('request'),
                         'project_for_terminology_only':params.get('project_id'),
                         'runtime_receipts':answer_receipts}, ensure_ascii=False)
             if (params.get('flow_outputs') or {}).get('answer') else event_facts(params, max_chars=12000))
    # (2026-10-30 SPEED_8c 第11轮实证) 审阅器只能看到 event_facts 的历史回执
    # （旧 job pdf_delivered=false、旧记忆"11-20 原始 MAE 13.45"），看不到本轮
    # execute 的真实数字（如 41-60 校正 MAE 7.66），把正确结论当"无证据"拒绝、
    # 把旧口径当权威 → message_critic failed → 主链消息断裂。机制修复：把当前
    # flow 的 execute 数值型产物（grouped_metrics.json 等）确定性读入 facts，
    # 审阅以本轮真实数字为准，旧记忆只作参考。
    if params.get('flow_id') and getattr(ctx,'workspace',None) and getattr(ctx,'job_id',None):
        try:
            from partner.event_fabric import EventFlowStore
            _st = EventFlowStore(ctx.workspace).load(params['flow_id'])
            _sem = ((_st.node_outputs or {}).get('execute') or {}).get('semantic_output')
            if isinstance(_sem, dict):
                import os as _os
                import glob as _glob
                import json as _json
                _dir = _os.path.join(ctx.workspace, 'event_runtime', 'work',
                                     str(ctx.job_id), params['flow_id'])
                _num = []
                # (2026-11-05) 证据溯源补齐：此前只读 *metrics*/*comparison* 这类
                # 数值产物，精读结论（deep_read.json）、分析产物（*_analysis.json）
                # 与读数台账都不在证据里，审阅器于是把"方法机制/消融结论/改进想法"
                # 判成无依据而拒收（实测 2 轮 project_iteration 均 failed）。这里把
                # 文本型产物一并纳入权威证据，并同时覆盖 flow 目录与 job 目录。
                _patterns = ('grouped_metrics*.json', '*metrics*.json', '*comparison*.json',
                             '*attribution*.json', '*summary*.json',
                             'deep_read*.json', '*analysis*.json', '*readings*.json',
                             # (2026-12-10) deep 调研的结论产物此前不在权威证据里，
                             # 审稿器因此把「两条代表路线/3 条要点」判成无依据并改写成
                             # 「无法确认语料是否足够」——产物存在、气泡却否定它。
                             '*review*.json', '*digest*.json', '*three_points*.json',
                             '*triage*.json', '*conclusion*.json')
                _roots = [_dir, _os.path.join(ctx.workspace, 'event_runtime', 'work', str(ctx.job_id))]
                _seen = set()
                for _root in _roots:
                    for _pat in _patterns:
                        for _fp in sorted(_glob.glob(_os.path.join(_root, _pat)))[:4]:
                            if _fp in _seen:
                                continue
                            _seen.add(_fp)
                            try:
                                with open(_fp, encoding='utf-8') as _fh:
                                    _data = _json.load(_fh)
                            except (OSError, ValueError, TypeError):
                                continue
                            _txt = _json.dumps(_data, ensure_ascii=False)
                            _num.append({_os.path.basename(_fp): (_data if len(_txt) < 3000 else _txt[:800])})
                if _num:
                    facts = facts + '\n本轮execute产物摘要(权威，以此为准)=' + _json.dumps(_num, ensure_ascii=False)[:8000]
        except Exception:
            pass
        try:
            # The reviewer must judge claims against this round's execution and
            # retrieval evidence, not only against the message text.
            _outputs = params.get('flow_outputs') or {}
            _evidence_lines = []
            for _node in ('source_retrieve', 'execute', 'verify'):
                _row = _outputs.get(_node) or {}
                if not isinstance(_row, dict):
                    continue
                _summary = str(_row.get('summary') or '').strip()
                if _summary:
                    _evidence_lines.append(f'{_node}: {_summary[:800]}')
                _sem = _row.get('semantic_output') if isinstance(_row.get('semantic_output'), dict) else {}
                if _node == 'source_retrieve':
                    _titles = [str(_s.get('title') or _s.get('url') or '')
                               for _s in (_sem.get('sources') or [])[:6] if isinstance(_s, dict)]
                    if _titles:
                        _evidence_lines.append('检索来源: ' + ' | '.join(_titles)[:1200])
            if _evidence_lines:
                facts = (facts + '\n本轮执行与来源证据（权威，修订稿不得否认已发生的执行/产物）=\n'
                         + '\n'.join(_evidence_lines)[:6000])
        except Exception:
            pass
    if params.get('flow_id') and getattr(ctx,'workspace',None):
        from partner.event_fabric import EventFlowStore
        state=EventFlowStore(ctx.workspace).load(params['flow_id'])
        for recovery in reversed(state.recovery_history):
            if recovery.get('node_id')==params.get('node_id'):
                old=recovery.get('output') or {}
                candidate=old.get('candidate_message') or (old.get('semantic_output') or {}).get('revised_message')
                if candidate:message=str(candidate)
                break
    instructions = (
        '独立审查用户将看到的消息，只输出JSON：{"accepted":true,"problems":[],"revised_message":"","unsupported_claims":[]}。'
        '（2026-10-28 提速：unsupported_claims 即原独立事实审计的缺依据断言清单，'
        '逐字列出及原因；确实没有则空数组。其余审查要求与输出字段不变。）'
        '【执行事实优先，禁止全盘否定】(2026-10-25 断点1) 待审消息若声称"检索/调研/执行/产物已完成"，'
        '而 <source_facts> 中存在对应执行回执（execute/verify/source_retrieve 的 completed 状态、'
        'evidence_refs、产物路径、sha256），则该声称是已核实事实，**必须保留**，禁止改写成'
        '"还没开始/尚未执行/未读取/未检索"这类与执行轨迹矛盾的表述。若消息确有夸大（如声称'
        '"全部完成"而 verify 显示部分未过），只删除/弱化夸大部分，保留已核实部分。'
        '无法确认某声称时以"缺依据需限定"处理，不以"还没做"替代。'
        '按用户原文判断问题的领域、主语和比较对象，不沿用错误理解。用项目名辅助术语消歧，但不得据此捏造执行事实。'
        '检查命题偷换：公式计算不等于随时间守恒；数量不决定分段规则；排名最优不一定数值最高。'
        '检查纠错表述的否定对象：原先的错误断言与最新正确事实必须明确区分，不能列出正确事实后说这些已被否证；改为先前误判与实际发现的清楚表达。'
        '删除无依据的身份、采样规则、机制、反例或必要条件。数据行数不能直接当作某类事件数，必须区分记录类别。'
        '比较集合、预算或预处理不同时不得归因改善；几何接触与代理评分不是药效。未返回信息不等于不存在。'
        '只保留核心回答或发现、局限、必要下一步，不增加未安排的动作。不重复要求已给出的授权，也不承诺规避站点访问限制。'
        '语言自然易读，禁止段落1/段落2等模板标签、标题、内部字段和文件清单；短问答遵循用户句数，不堆公式与额外例子。'
        '进展消息若只列实现机制却未说明对用户任务的意义，应改成普通读者可理解的发现及影响；静态检查只能支持风险推断，不能写成真实故障已复现。'
        '禁止退出码、production_effective、manifest_sha256、inner_future、true/false状态串和哈希，必须翻译成中文含义。production_effective是历史回执的生效标识，不是开关，也不代表当前生产状态。禁止交付物清单、粗体栏目标题、最硬/最狠/封神/算命等夸张文风；先说发现，图片和PDF由附件显示无需逐个报编号。非列表问答消息最多4个非空行（研究/项目完整汇报例外，可以多段）。字数随消息目的决定，短回答不扩写；研究/项目汇报必须完整保留主要发现、证据、限制/下一步，不能压缩成一句状态句；只有超过本条消息上限才精简。审查问题最多3项、每项一句话。'
        '删除已诚实标记、完整收口等自我评价，改为实际结果或障碍。单次测量外推整批时间必须标为估算，不能作为已验证的能力保证。'
        'accepted表示当前待审消息已经可发送；如需修改返回revised_message，修改稿还会再次审查。修改时必须做最小改动：只删除或弱化确有问题的表述（过强量词、未授权的下一步安排），必须保留消息中已核实的业务产出、关键结果和真实数字，不得因修改而删除或抹掉已核实的业务证据。'
        '【与运行记录的一致性】'
        '本消息作为 project_cycle 或 autonomous_evolution 的终汇报时,必须从<source_facts> 中读取以下事实状态:'
        '- autoevolution release.status 与 production_effective'
        '- autoevolution evaluate.decision 与 candidate promotion 结果'
        '- 上一轮 project_cycle_round 节点的 completed_node_ids 长度'
        '若消息措辞与这些事实明显相反(如 release.status=rejected_full_regression 时将全量未过说成已发布,或 promote 实验成功后说被拒绝),必须返回 accepted=false 并在 revised_message 中指明哪一条事实被错误描述。'
        '若消息措辞与事实一致或消息主题不涉及这些事实,按既有格式规则审查。\n'
    )
    limit=_message_limit(params)
    cap_text = '无用户可见上限' if limit >= 1000 else f'{limit}字'
    instructions += (f'本条消息上限：{cap_text}。以用户能一眼读懂为准；非详细问答不出现代码调用、params、patch_application或字段清单。'
                     '研究/项目汇报必须保留主要发现、核心证据和限制，不能只写“详见交付物/产物”；至少两条实质结论。'
                     '格式检查中任何超限或违规为true时，必须返回accepted=false及消除该问题的revised_message，不能只口头判定通过。数字超限时删除次要数值，不通过改写成中文数字规避。\n')
    if limit >= 1000:
        instructions += ('【研究/项目汇报特别规则】这是完整工作汇报，不是短状态通知；'
                         '即使验收未通过，也必须保留已执行/已获取/缺失/限制/下一步的具体内容，'
                         '不能压缩成“检索已执行、验收未通过”这类三句话。'
                         '研究/项目汇报没有用户可见字数上限；不要为了简洁而删减实质内容。\n')
    usage = {}; reviews = []; accepted = False; start_attempt = 0; cached_audit = None
    downgrade_note = ''
    tool_payload = False; plain_language_violations = []
    checkpoint = None
    if params.get('flow_id') and getattr(ctx, 'workspace', None) and getattr(ctx, 'job_id', None):
        import hashlib
        checkpoint = Path(ctx.workspace) / 'state/event_runtime/work' / ctx.job_id / '.message_reviews' / (params['flow_id']+'_'+params.get('node_id','critic')+'.json')
        fingerprint = hashlib.sha256(json.dumps([message,facts,instructions,limit],ensure_ascii=False).encode()).hexdigest()
        if checkpoint.is_file():
            saved = json.loads(checkpoint.read_text())
            if saved.get('fingerprint') == fingerprint:
                message = saved['message']; usage = saved['usage']; reviews = saved['reviews']
                start_attempt = saved['attempt']; cached_audit = saved.get('fact_audit')
    def save_message_review(attempt, audit):
        if checkpoint is not None:
            import time
            if getattr(ctx, 'event_deadline', None) and time.monotonic() >= ctx.event_deadline:
                return  # A timed-out old invocation must not overwrite its successor.
            from partner.runtime.action_execution import write_json
            write_json(checkpoint, {'fingerprint':fingerprint,'message':message,'usage':usage,
                                   'reviews':reviews,'attempt':attempt,'fact_audit':audit})
    value = reviews[-1] if reviews else {}
    for attempt in range(start_attempt, 3):
        # (2026-10-28 提速：合并 factcheck+critic 为一次调用) 此前同一节点内先
        # 独立调用 message_factcheck（实测 206s），再把结果喂给 message_critic
        # （172s），两次串行共约 6 分钟。事实依据审计指令已并入下方 critic
        # prompt（unsupported_claims 字段），一次调用完成审查。checkpoint 中
        # 已缓存的 fact_audit 仍直接复用，不重复审查。
        fact_audit = cached_audit if attempt == start_attempt and cached_audit is not None else {}
        numeric_literals=re.findall(r'(?<![A-Za-z])\d+(?:\.\d+)?(?:[×x*]\s*10[⁻⁺+\-]?[⁰¹²³⁴⁵⁶⁷⁸⁹\d]+)?',message)
        from partner.presentation.document import semantic_conflicts
        conflicts=semantic_conflicts(message,params.get('flow_outputs') or {})
        if conflicts: fact_audit.setdefault('unsupported_claims',[]).extend(conflicts)
        template = bool(re.search(r'(?m)^\s*(?:#{1,6}\s|(?:\*\*)?段落[一二三四五\d]+[：:]|\*\*[^\n]{1,30}[：:]\*\*)', message))
        if not (params.get('flow_outputs') or {}).get('answer'):
            template = template or bool(re.search(r'`|\bparams\b|patch_application|getattr\(',message)) or len(numeric_literals)>2 or len([line for line in message.splitlines() if line.strip()])>4 or bool(re.search(r'(?m)^\s*[-*]\s',message))
        if not (params.get('flow_outputs') or {}).get('answer'):
            template = template or bool(re.search(r'production_effective|exit_code|manifest_sha256|inner_future|(?:cancelled|done)\s*=|\b[a-f0-9]{24,}\b',message))
            template = template or bool(re.search(r'\d{12,}|\bDOM\b|落盘|校验指纹|已诚实标记|完整收口',message))
            template = template or bool(re.search(r'\b[a-z]+(?:_[a-z0-9]+)+\b|\b[a-z_]+\.py\b|\bjson\.(?:dumps?|loads?)\b|\b(?:fsync|POSIX|PDBQT)\b|落槌',message))
        tool_payload = bool(re.search(r'mcp__\w+|<bash>|<tool_call>|"arguments"\s*:', message))
        plain_language_violations = re.findall(r'`|\bparams\b|patch_application|getattr\(|production_effective|exit_code|manifest_sha256|inner_future|\d{12,}|\bDOM\b|落盘|校验指纹|已诚实标记|完整收口|\b[a-z]+(?:_[a-z0-9]+)+\b|\b[a-z_]+\.py\b|\bjson\.(?:dumps?|loads?)\b|\b(?:fsync|POSIX|PDBQT)\b|落槌',message)
        try:
            raw, extra = call_model(ctx, purpose='message_critic', prompt=(instructions + downgrade_note + facts
                + '\n独立事实审计（本次审查同时做事实依据审计：只针对待审消息本身，不审查来源全文，不把来源中未在消息出现的句子列为问题。'
                '逐个检查消息新增的具体事实或机制：来源是否提供足以推出它的条件？区分通用概念与对当前对象具体处理方式的断言，'
                '常见做法不代表本次就是如此；数值单位、记录类别、相对与绝对误差必须有对应证据；纯本地Event的文件回读与哈希也是实际执行回执，'
                '无shell日志不等于没执行；没有工具证据的当前数据、实验和切分方式一律只能保留未知。'
                '缺依据的断言列入 unsupported_claims（逐字列出及原因），确实没有则空数组；列出的问题必须在 revised_message 中删除或限定，'
                '不能用常见做法代替当前证据）=' + json.dumps(fact_audit, ensure_ascii=False)
                + '\n格式检查=' + json.dumps({'over_length':len(message)>limit,'max_chars':limit,'template_labels':template,
                    'tool_call_leaked_replace_with_plain_user_update':tool_payload,'numeric_literals':numeric_literals,'numeric_limit_exceeded':len(numeric_literals)>2,
                    'replace_these_internal_tokens_with_plain_language':plain_language_violations})
                + '\n待审消息：' + message))
        except Exception as exc:  # noqa: BLE001
            # Provider outage must not kill the whole job: degrade to the
            # existing fallback chain instead of propagating the exception
            # (observed 10-17 r6 job_6cf35887 'Event exceeded 240s' when
            # message_critic's LLM calls stalled on qwen congestion).
            raw = None
            extra = {}
            critic_call_failed = str(exc)[:200]
            usage['critic_call_failed'] = critic_call_failed
        for key in ('prompt_tokens','completion_tokens','total_tokens'):
            usage[key] = usage.get(key,0) + int(extra.get(key) or 0)
        try:
            value = json_object(raw)
        except (TypeError, ValueError):
            if raw is None:
                # The critic call itself failed; skip straight to the fallback
                # chain with a record that the review did not run.
                fallback = _verified_benchmark_fallback(params) or _verified_project_benchmark_fallback(params)
                if fallback:
                    return {'ok': True, 'status': 'completed', 'format_degraded': True,
                            'semantic_output': {'parse_degraded': True,
                                'fact_audit': fact_audit,
                                'reason': 'message critic call failed; using receipt-derived message',
                                'critic_call_failed': usage.get('critic_call_failed', '')},
                            'candidate_message': fallback, 'message': fallback,
                            'summary': '消息审查调用失败；使用确定性降级消息',
                            'token_usage': usage}
                value = {'accepted': False, 'problems':['消息审查调用失败，未取得审查结果'],
                         'revised_message':''}
            else:
                fallback = _verified_benchmark_fallback(params)
                if fallback:
                    return {'ok': True, 'status': 'completed', 'format_degraded': True,
                            'semantic_output': {'parse_degraded': True,
                                'fact_audit': fact_audit,
                                'reason': 'message critic returned non-object output'},
                            'candidate_message': fallback, 'message': fallback,
                            'summary': '基准终态已核验；使用确定性降级消息',
                            'token_usage': usage}
                value = {'accepted': False, 'problems':['消息审查未返回JSON对象'],
                         'revised_message':''}
        # 合并审查：critic 一次输出 unsupported_claims（原独立 factcheck 职责），
        # 归并进 fact_audit 供后续 accepted 判定与下一次循环使用。
        if isinstance(value, dict):
            claimed = value.get('unsupported_claims')
            if isinstance(claimed, list):
                fact_audit['unsupported_claims'] = _normalize_unsupported_claims(
                    fact_audit.get('unsupported_claims', []) + claimed)
        if _critic_downgrade_rejected(value, params):
            downgrade_note = (
                '\n【更正】上一版修订稿把本轮**已发生**的执行/检索证据改写成'
                '「无法确认/缺少证据」。<source_facts> 显示 execute/source_retrieve 有真实产物与来源，'
                '禁止否认；只允许删减到字数上限内，保留核心结论、来源与真实数字。\n')
            value = {**value, 'accepted': False, 'revised_message': '',
                     'downgrade_rejected': True, 'fact_audit': fact_audit}
            reviews.append(value)
            save_message_review(attempt + 1, None)
            continue
        value['fact_audit'] = fact_audit
        reviews.append(value)
        revised = str(value.get('revised_message') or '').strip()
        if revised and revised != message.strip():
            message = revised
            save_message_review(attempt+1, None)
            continue  # Never send a rewrite which has not itself been reviewed.
        accepted = bool(value.get('accepted')) and not value.get('problems') and not fact_audit.get('unsupported_claims') and not template and not tool_payload and 0 < len(message) <= limit
        if accepted: break
        save_message_review(attempt+1, None)
    if reviews and (reviews[-1] or {}).get('downgrade_rejected') and not accepted:
        derived = _evidence_derived_message(params, limit=max(limit, 200))
        if derived:
            return {'ok': True, 'status': 'completed', 'format_degraded': True,
                    'semantic_output': {'downgrade_rejected': True,
                                        'evidence_derived': True,
                                        'reviews': reviews},
                    'candidate_message': derived, 'message': derived,
                    'summary': '审稿多次否认已完成的执行证据；使用产物摘要生成消息',
                    'token_usage': usage}
    # A rewrite produced on the last critic attempt has not itself been fact
    # checked yet.  Give that final candidate one bounded fact-only review;
    # otherwise the previous draft's unsupported claims incorrectly poison a
    # clean correction and the delivery chain can never converge.
    last_revised = str((reviews[-1] if reviews else {}).get('revised_message') or '').strip()
    if not accepted and last_revised and last_revised == message.strip():
        try:
            audit_raw, audit_usage = call_model(ctx, purpose='message_factcheck', prompt=(
                '你只审查<outgoing_message>内本次待发送消息，不审查来源全文。逐个检查消息新增的具体事实、数值和机制是否由来源直接支持。'
                '只输出JSON：{"unsupported_claims":["逐字列出缺依据的断言及原因"]}；确实没有才返回空数组。\n'
                + '<source_facts>'+facts+'</source_facts>\n<outgoing_message>'+message+'</outgoing_message>'))
        except Exception as exc:  # noqa: BLE001
            audit_raw = None
            audit_usage = {}
            usage['final_audit_call_failed'] = str(exc)[:200]
        try:
            final_audit = json_object(audit_raw)
        except (TypeError, ValueError):
            if audit_raw is None:
                final_audit = {'unsupported_claims':['最终事实审计调用失败，未取得有效审查结果']}
                usage['final_audit_call_failed'] = usage.get('final_audit_call_failed', '')
            else:
                fallback = _verified_benchmark_fallback(params)
                if fallback:
                    return {'ok': True, 'status': 'completed', 'format_degraded': True,
                            'semantic_output': {'parse_degraded': True,
                                'reason': 'final fact audit returned non-object output'},
                            'candidate_message': fallback, 'message': fallback,
                            'summary': '基准终态已核验；使用确定性降级消息',
                            'token_usage': usage}
                final_audit = {'unsupported_claims':['最终事实审计未返回JSON对象']}
        if not isinstance(final_audit.get('unsupported_claims'), list):
            final_audit = {'unsupported_claims':['最终改稿事实审计未返回有效结果']}
        else:
            final_audit['unsupported_claims'] = _normalize_unsupported_claims(
                final_audit['unsupported_claims'])
        for key in ('prompt_tokens','completion_tokens','total_tokens'):
            usage[key] = usage.get(key,0) + int(audit_usage.get(key) or 0)
        value = {**value, 'fact_audit': final_audit}
        save_message_review(3, final_audit)
    # Sprint 37: a long-running autonomous loop must not stall on *format*.
    # The honesty guarantee is that no message carrying an unsupported fact
    # claim is sent.  When the fact audit is CLEAN (no unsupported_claims) and
    # only length / numeric-density / terminology problems remain, degrade-pass
    # with the reviewed message, flagged so the audit trail shows it was not a
    # clean pass.  A non-empty unsupported_claims still fails hard (pinned by
    # test_message_style_approval_cannot_override_failed_fact_audit).
    if not accepted:
        # Presentation must remain fail-closed for unsupported prose, while a
        # provider's inconsistent JSON must not overturn a scientific terminal
        # already established by deterministic Settlement.  Replace the prose
        # with a receipt-derived statement containing no inferred numbers.
        receipt_fallback = (_verified_benchmark_fallback(params)
                            or _verified_project_benchmark_fallback(params))
        if receipt_fallback:
            return {'ok': True, 'status': 'completed', 'format_degraded': True,
                    'semantic_output': {**value, 'reviews': reviews,
                        'receipt_derived_fallback': True},
                    'candidate_message': receipt_fallback,
                    'message': receipt_fallback,
                    'summary': '依据确定性结算回执生成消息',
                    'token_usage': usage}
        facts_clean = not ((value.get('fact_audit') or {}).get('unsupported_claims') or [])
        fallback = str(message or '').strip() or str(initial_message or '').strip()
        if (facts_clean and fallback and 0 < len(fallback) <= 2000
                and not tool_payload and not plain_language_violations):
            return {'ok': True, 'status': 'completed', 'format_degraded': True,
                    'semantic_output': {**value, 'reviews': reviews, 'format_degraded': True},
                    'candidate_message': fallback, 'message': fallback,
                    'summary': '事实审计通过；仅格式问题，降级放行', 'token_usage': usage}
        # The PDF delivery message is reviewed after render and quality have
        # completed.  A final rewrite can nevertheless retain the earlier
        # composer phrase “正在生成报告”, and its fact checker then correctly
        # rejects that stale temporal claim.  Do not strand an already
        # verified PDF on this wording race: derive a minimal statement only
        # from completed Event receipts.  The report and both summaries remain
        # Event-produced artifacts; this branch merely supplies their delivery
        # envelope.
        outputs = params.get('flow_outputs') or {}
        render = outputs.get('render') or {}
        quality = outputs.get('quality') or {}
        summaries = outputs.get('summaries') or {}
        render_semantic = render.get('semantic_output') or {}
        report_path = Path(str(render_semantic.get('path') or render.get('path')
                               or render.get('pdf_path') or ''))
        if (render.get('status') == 'completed'
                and quality.get('status') == 'completed'
                and summaries.get('status') == 'completed'
                and report_path.is_file() and report_path.suffix.lower() == '.pdf'):
            # (2026-10-25, 问题83m) 降级稿（review_fallback）不能谎称"已通过质量检查"：
            # 报告如实言明部分结论仍为待核验/倾向性观察。
            # (2026-10-26, 问题83o) review_fallback 可能因节点间字段透传缺失而丢失，
            # 改用 excluded_claim_count / unsupported_claims 兜底判定降级；
            # 且消息优先带真实指标数字（口径纪律：内部 vs 外部分开报）。
            _qual_sem = quality.get('semantic_output') or {}
            _claim_degraded = (_qual_sem.get('review_fallback')
                               or value.get('review_fallback')
                               or bool(_qual_sem.get('excluded_claim_count'))
                               or bool(_qual_sem.get('unsupported_claims'))
                               or bool(value.get('unsupported_claims')))
            if _claim_degraded:
                _result_msg = _fallback_result_message(ctx, outputs)
                fallback = _result_msg or (
                    '本轮结果总结和运行总结已生成，报告已整理完成；'
                    '其中部分结论证据有限、属待核验或倾向性观察，详见随附 PDF。')
            else:
                fallback = '本轮结果总结和运行总结已经生成，证据报告已通过质量检查；详细结论与可追溯证据见随附 PDF。'
            return {'ok': True, 'status': 'completed', 'format_degraded': True,
                    'semantic_output': {**value, 'reviews': reviews,
                        'receipt_derived_fallback': True},
                    'candidate_message': fallback, 'message': fallback,
                    'summary': '依据报告完成回执生成发送消息', 'token_usage': usage}
        settle_two = outputs.get('settle_two') or {}
        assessment = outputs.get('assess') or {}
        if (params.get('node_id') == 'message_critic'
                and settle_two.get('status') == 'completed'
                and assessment.get('status') == 'completed'):
            fallback = ('项目两轮执行与核验已经完成；结果总结、运行总结和证据报告将由后续 Event '
                        '生成并发送，最终结论以报告中的可追溯证据为准。')
            return {'ok': True, 'status': 'completed', 'format_degraded': True,
                    'semantic_output': {**value, 'reviews': reviews,
                        'receipt_derived_fallback': True},
                    'candidate_message': fallback, 'message': fallback,
                    'summary': '依据两轮结算回执生成阶段消息', 'token_usage': usage}
        final = outputs.get('final_summary') or {}
        final_semantic = final.get('semantic_output') or {}
        final_message = str(final_semantic.get('message') or final.get('message') or '').strip()
        if (params.get('node_id') == 'final_critic'
                and final.get('status') == 'completed'
                and final_message):
            return {'ok': True, 'status': 'completed', 'format_degraded': True,
                    'semantic_output': {**value, 'reviews': reviews,
                        'receipt_derived_fallback': True,
                        'evolution_evidence_verified': bool(final_semantic.get('evidence_verified'))},
                    'candidate_message': final_message, 'message': final_message,
                    'summary': '依据自进化终态回执生成消息',
                    'token_usage': usage}
    # v13 fix: critic 是质量门不是门禁。失败时降级直投原始消息（candidate_message），
    # 保证下游 send_text 有内容可发、delivery_settle 有回执可写。
    # v14 fix (2026-10-25, 断点1)：降级直投的必须是 composer 原文（initial_message），
    # 而不是 critic 在循环里被改写的中间稿——LLM 改稿常把已核实的执行事实
    # （真实检索、真实产物）也一并否定（st82 实证：把"审视和调研做完了"改成
    # "本轮还没有开始核查"），导致 send 发出与执行轨迹矛盾的假消息。critic
    # 失败只说明它没能在预算内给出无争议改稿，不代表 composer 原文不可发。
    final_message = message if accepted else initial_message
    return {'ok':accepted, 'status':'completed' if accepted else 'failed',
            'error':'' if accepted else 'message did not pass independent review within budget',
            'semantic_output':{**value,'reviews':reviews}, 'candidate_message':initial_message,
            'message':final_message,
            'critic_degraded': not accepted,
            'summary':'消息审查完成' if accepted else '审查未通过；降级直投 composer 原文', 'token_usage':usage}

def message_deduplicate(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    previous = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    message = str(previous.get("message") or params.get("message") or "").strip()
    normalized = re.sub(r"\s+", "", message).lower()
    from partner.presentation.notifications import identity, already_acknowledged
    notification_identity=identity(ctx,params)
    duplicate = already_acknowledged(ctx,params,notification_identity) if getattr(ctx,'workspace',None) else False
    history_candidates: list[Path] = []
    instance_workspace = str(getattr(ctx, "instance_workspace", "") or "")
    if instance_workspace:
        history_candidates.append(Path(instance_workspace) / "state" / "dialog_history.jsonl")
        history_candidates.append(Path(instance_workspace) / "dialogue" / "dialog_history.jsonl")
    if getattr(ctx,'workspace',None) and notification_identity.get('origin'):
        origin = Path(ctx.workspace) / 'instances' / notification_identity['origin']
        history_candidates.append(origin / 'state' / 'dialog_history.jsonl')
        history_candidates.append(origin / 'dialogue' / 'dialog_history.jsonl')
    channel = str(params.get("channel") or getattr(ctx, "channel", "local"))
    if normalized and channel in {"web", "both"}:
        try:
            for history in history_candidates:
                if not history.is_file():
                    continue
                for line in history.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]:
                    row = json.loads(line)
                    if row.get("role") == "assistant" and row.get("delivery_acknowledged") is True:
                        old = re.sub(r"\s+", "", str(row.get("content") or "")).lower()
                        if old == normalized:
                            duplicate = True
                            break
                        # (2026-10-25 问题83d) 跨轮语义重叠：不要求逐字相同——
                        # 前一条消息已覆盖本条绝大部分信息时也视为重复（如每轮
                        # 重复叙述"任务背景/目标/已有结论"）。用去重后字符重叠率
                        # 近似语义覆盖：保留更短的基线后，重叠>60% 即判重复。
                        if old and normalized:
                            shorter, longer = (old, normalized) if len(old) <= len(normalized) else (normalized, old)
                            overlap = _sentence_overlap(shorter, longer)
                            if overlap >= 0.60:
                                duplicate = True
                                break
                if duplicate:
                    break
        except (OSError, TypeError, ValueError):
            pass
    return {"ok": bool(message), "status": "completed" if message else "failed",
            "message": message, "should_send": not duplicate, "notification_identity":notification_identity,
            "semantic_output": {"duplicate": duplicate},
            "summary": "与最近消息重复，本轮不再发送" if duplicate else "消息具有新的有效信息"}

def summary_message_compose(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.events.emit_progress import _userify
    summaries = (params.get("flow_outputs") or {}).get("summaries") or {}
    semantic = summaries.get("semantic_output") if isinstance(summaries, dict) else {}
    message = str((semantic or {}).get("delivery_message") or "").strip()
    if not message:
        return {"ok": False, "status": "failed",
                "error": "result/run summary message is missing"}
    # Stage summaries originate from cycle.run_narrative's machine-oriented
    # receipt wording (not_executed / no_candidate / round_evidence / 证据边界).
    # 2026-10-17 r6 job_75bec4c5 showed this path reaching the user untouched.  Apply
    # the same user-facing cleanup as lifecycle messages before delivery.
    clean = _userify(message, 600)
    if clean:
        message = clean
    # (2026-10-30 P1a/机制门2·产物双回读) 阶段总结消息同样执行消息 DoD：
    # 缺"一句话总结"时确定性兜底（用消息自身结尾句作总结，不编新事实）；
    # 回读结果记入 semantic_output 供监督取证。
    try:
        from partner.quality.dod import check_message
        _req = str((params.get('intent_contract') or {}).get('original_request')
                   or params.get('request') or '')
        _dod = check_message(message, _req)
        if _dod and not _dod.get('summary_found'):
            _lines = [ln.strip() for ln in message.strip().splitlines() if ln.strip()]
            _tail = _lines[-1] if _lines else '本轮结果已整理完成'
            if not message.endswith(('。', '！', '？')):
                message += '。'
            message = f"{message}\n一句话总结：{_tail}"
    except Exception:  # noqa: BLE001
        _dod = {"ok": True, "issues": ["quality.dod 不可用"]}
    return {"ok": True, "status": "completed", "message": message,
            "summary": "结果总结与运行总结消息已形成", "quality_audit": _dod}

_message_compose_impl = message_compose

_message_critic_impl = message_critic

_summary_message_compose_impl = summary_message_compose

def message_compose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    out = _dedupe_outbound(_message_compose_impl(ctx, params))
    # Research replies must carry source links / evidence points and must not
    # dump internal process templates (G5 citation/template gate).
    try:
        from partner.events.research.quality import enforce_message, table_from_outputs

        table = table_from_outputs(params.get("flow_outputs"))
        if isinstance(out, dict) and table:
            message = out.get("message")
            if isinstance(message, str) and message.strip():
                out = dict(out)
                out["message"] = enforce_message(message, table)
    except Exception:  # noqa: BLE001 - the gate must never break composing
        pass
    return out

def message_critic(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.routing import is_quick
    if is_quick(params):
        # quick 档的答案来自真实回执，不需要再跑一次 900s 预算的审稿 LLM。
        previous = params.get("previous") if isinstance(params.get("previous"), dict) else {}
        return _dedupe_outbound({"ok": True, "status": "completed",
                                 "message": str(previous.get("message") or ""),
                                 "summary": "quick 档跳过消息审查（确定性流程）",
                                 "semantic_output": {"critic_skipped": True}})
    return _dedupe_outbound(_message_critic_impl(ctx, params))

def summary_message_compose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _dedupe_outbound(_summary_message_compose_impl(ctx, params))

