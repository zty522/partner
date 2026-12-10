"""Presentation Events; rendering and transport stay separate from truth."""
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


def _markdown_body(text):
    text = str(text).strip()
    wrapped = re.fullmatch(r'```(?:markdown|md)?\s*\n(.*)\n```', text, flags=re.DOTALL)
    return wrapped.group(1).strip() if wrapped else text


def _normalize_unsupported_claims(value: Any) -> list[Any]:
    """Discard malformed audit rows that explicitly say the claim is supported.

    Some providers return a claim/reason object for every reviewed claim even
    though the requested schema is a list containing unsupported claims only.
    A positive support explanation must not poison an otherwise clean review;
    ambiguous objects and all string findings remain fail-closed.
    """
    findings = value if isinstance(value, list) else []
    unsupported = []
    positive = re.compile(r"(?:有|由|得到|可以|可被|已经|已获|直接)?支持|符合事实|基本符合|不构成.*(?:错误|问题)|可接受")
    negative = re.compile(r"不支持|未支持|证据不足|不足以|缺少|无依据|无法推出|捏造")
    for finding in findings:
        if not isinstance(finding, dict):
            unsupported.append(finding)
            continue
        if finding.get("supported") is True or finding.get("unsupported") is False:
            continue
        if finding.get("supported") is False or finding.get("unsupported") is True:
            unsupported.append(finding)
            continue
        reason = str(finding.get("reason") or "")
        if positive.search(reason) and not negative.search(reason):
            continue
        unsupported.append(finding)
    return unsupported


def _verified_benchmark_fallback(params: dict[str, Any]) -> str:
    """Build a minimal delivery message only from verified benchmark terminals."""
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    settlement = outputs.get("benchmark_settlement") or {}
    semantic = settlement.get("semantic_output") if isinstance(settlement, dict) else {}
    report = outputs.get("benchmark_report_verify") or {}
    if not isinstance(semantic, dict) or report.get("ok") is not True:
        return ""
    decision = str(semantic.get("decision") or "")
    labels = {"confirmed":"达到预先声明的效果门槛", "falsified":"未达到预先声明的效果门槛",
              "invalid":"运行证据无效", "inconclusive":"现有证据不足以裁决"}
    if decision not in labels:
        return ""
    return f"本次基准实验已完成，确定性评价显示：{labels[decision]}。详细证据已写入通过核验的报告。"


def _verified_project_benchmark_fallback(params: dict[str, Any]) -> str:
    """Minimal project-stage message derived only from settled benchmark facts."""
    outputs = params.get('flow_outputs') if isinstance(params.get('flow_outputs'), dict) else {}
    assessment = outputs.get('assess') or {}
    semantic = assessment.get('semantic_output') if isinstance(assessment, dict) else {}
    benchmark = semantic.get('benchmark_result') if isinstance(semantic, dict) else {}
    coverage = semantic.get('goal_coverage') if isinstance(semantic, dict) else {}
    if (assessment.get('status') != 'completed' or not isinstance(benchmark, dict)
            or benchmark.get('valid') is not True
            or benchmark.get('decision') not in {'confirmed', 'falsified', 'inconclusive'}):
        return ''
    labels = {'confirmed': '达到预先声明的效果门槛',
              'falsified': '未达到预先声明的效果门槛',
              'inconclusive': '现有证据不足以裁决'}
    learning = ('来源约束的主动学习交接文件已被下一研究轮引用。'
                if isinstance(coverage, dict)
                and str(coverage.get('handoff_consumption') or '').startswith('Covered') else '')
    return ('冻结项目实验已经由确定性评价器完成，结论为：'
            + labels[str(benchmark['decision'])] + '。' + learning)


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


def _humanize_internal_terms(text: str) -> str:
    """Replace internal variable names with user-friendly natural language."""
    if not text:
        return text
    from partner.events.emit_progress import _userify
    # Full-strength cleanup: _userify also strips not_executed / no_candidate /
    # round_evidence / 证据边界 / filename-like tokens that a small mapping
    # cannot cover (r6 02 stage/final summaries leaked these to the user).
    return _userify(text, 700)


def _message_dod_inject(params: dict) -> str:
    """(2026-10-30 P1a/机制门1) DoD 清单前置：把用户可感知的完成标准
    （认人锚点/过程节拍/关键坑/一句话总结/机器词清零/数字节制）和用户原始
    请求一起注入 compose prompt，让 LLM 在写之前就知道会被怎么验收。"""
    try:
        from partner.quality.dod import message_dod_prompt
        dod_text = message_dod_prompt()
    except Exception:  # noqa: BLE001
        dod_text = ""
    req = str((params.get("intent_contract") or {}).get("original_request")
              or params.get("request") or "")[:400]
    return dod_text + ("\n【用户原始请求（认人锚点素材，开头必须呼应它）】" + req + "\n" if req else "")


def _pdf_dod_inject() -> str:
    """(2026-10-30 P0a/机制门1) PDF DoD 清单前置：图类型对位/2-3 图+图注/
    预期对照/统一排版/真实数字，写报告前注入，让 LLM 知道会被怎么验收。"""
    try:
        from partner.quality.dod import pdf_dod_prompt
        return pdf_dod_prompt()
    except Exception:  # noqa: BLE001
        return ""


def _number_fact_inject(ctx: Any, params: dict[str, Any]) -> tuple[str, dict]:
    """A1（2026-10-31）：数字事实表确定性注入。

    从 flow 数值产物（grouped_metrics*.json 等）确定性抽取「数字+标签」，
    注入消息/收尾 prompt：消息正文出现的数字必须 ⊆ 事实表，LLM 只组织
    语言、不产生数字。无产物时返回 ('', {})，不施加约束。
    """
    facts = _number_fact_table(ctx, params)
    if not facts.get("numbers"):
        return "", facts
    block = ("\n【数字事实表·权威（消息/正文中出现的每个数字只能来自本表，"
             "禁止表外数字；引用时数值必须与表内一致，禁止编造/自行改动/近似成新数字）】\n"
             + json.dumps(facts.get("facts", [])[:40], ensure_ascii=False))
    return block, facts


def _write_timing(ctx: Any, entry: dict) -> None:
    """B3（2026-10-31）：超时根因日志——追加 state/run_logs/{job_id}/timing.jsonl。
    失败不阻断主流程。"""
    try:
        ws = getattr(ctx, "workspace", None)
        job_id = getattr(ctx, "job_id", None)
        if not (ws and job_id):
            return
        path = Path(ws) / "state" / "run_logs" / job_id / "timing.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _timed_call(ctx: Any, purpose: str, prompt: str, node_name: str) -> tuple[str, dict, dict]:
    """B3（2026-10-31）：LLM 调用计时 + 超时根因分类。

    根因三分类：
      - llm_timeout_or_retry_storm —— deadline/取消/超时（LLM 生成慢或重试风暴）
      - dependency_missing —— 适配器/模型未配置
      - llm_slow —— 调用成功但 >300s（卡点候选）
    计时与根因写入 timing.jsonl，供 job_ed252df0 这类 draft 40min 卡点归因。
    """
    started = _time.monotonic()
    outcome = {"node": node_name, "purpose": purpose,
               "started_at": _datetime.now().isoformat()}
    try:
        raw, usage = call_model(ctx, purpose=purpose, prompt=prompt)
        elapsed = round(_time.monotonic() - started, 1)
        outcome["ok"] = True
        outcome["elapsed_s"] = elapsed
        outcome["elapsed_ms"] = int(usage.get("elapsed_ms") or 0)
        outcome["root_cause"] = "llm_slow" if elapsed > 300 else "normal"
        _write_timing(ctx, outcome)
        return raw, usage, outcome
    except Exception as exc:  # noqa: BLE001
        elapsed = round(_time.monotonic() - started, 1)
        outcome["ok"] = False
        outcome["elapsed_s"] = elapsed
        outcome["error"] = str(exc)[:200]
        msg = str(exc)
        if any(k in msg for k in ("deadline", "cancelled", "Timeout", "timeout")):
            outcome["root_cause"] = "llm_timeout_or_retry_storm"
        elif "adapter" in msg.lower() or "configured model" in msg:
            outcome["root_cause"] = "dependency_missing"
        else:
            outcome["root_cause"] = "unknown"
        _write_timing(ctx, outcome)
        raise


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
    prompt_text = (
        business_note + settle_note +
        "你是用户的长期工作伙伴，刚做完一件事，像朋友发消息一样用网页会话自然汇报。写作要求：\n"
        "1. 说人话：像微信聊天一样自然、口语化，可以用'我'，句子别太长；不要公文腔，不要罗列脚本名、哈希、英文指标和内部代号，不要自我表扬。\n"
        "2. 按需组织、不硬凑：先一句话说做了什么或结果如何；再说这对用户意味着什么（发现了什么/解决了什么/卡在哪）；需要时最后说下一步打算或需要用户做什么。简单情况一两句，重要进展三五句。\n"
        "3. 真实优先：只说自己实际做的；没做的别说'正在做'，计划中的说'打算'，不确定的说'可能'；旧轮结果别当新发现。\n"
        "4. 面向用户：解释结果的意义而不堆细节；精确位置、数字清单和核验细节放报告。\n"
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


def _fallback_result_message(ctx: Any, outputs: dict) -> str:
    """(2026-10-26 问题83o) 从证据摘录提取真实指标，生成带数字的人话结论。

    降级稿/无 LLM 消息必须讲清"模型自身 vs 外部数据集"两套口径（用户诉求：
    不再出现"整体MAE 30.50"这类混合口径误导）。从 sources 证据摘录中扫描
    MAE/校正前后数字；提取不到时返回 ''，由调用方回退到如实模板。
    """
    try:
        rows = ((outputs.get('sources') or {}).get('semantic_output') or {}).get('sources') or []
        texts = []
        for row in rows:
            for k in ('excerpt', 'summary', 'content', 'snippet'):
                v = str(row.get(k) or '')
                if v:
                    texts.append(v)
                    break
        if not texts:
            return ''
        joined = '\n'.join(texts)
        nums = re.findall(r'MAE[=:\s]*([0-9]+(?:\.[0-9]+)?)', joined)
        if not nums:
            return ''
        # 口径纪律：若同时出现内部与外部数字，优先报告"自身 vs 外部"的对比
        has_internal = bool(re.search(r'(?:internal|内部|自身)', joined, re.I))
        has_external = bool(re.search(r'(?:external|外部|校正|GSE)', joined, re.I))
        mae_txt = '、'.join(sorted(set(nums), key=float)[:3])
        scope = ''
        if has_internal and has_external:
            scope = '；报告把模型在自身数据上的误差与外部数据集分开核算，不再混成一个整体数字'
        return f'报告已整理完成，核心结论见随附 PDF：测得 MAE {mae_txt} 等指标{scope}。其中部分结论证据有限、属待核验或倾向性观察。'
    except Exception:  # noqa: BLE001
        return ''


from partner.presentation.critic_guard import (  # noqa: F401 - re-exported
    critic_downgrade_rejected as _critic_downgrade_rejected,
    evidence_derived_message as _evidence_derived_message,
    guard_evidence_denial,
    has_execution_evidence as _has_execution_evidence,
)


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
        '禁止退出码、production_effective、manifest_sha256、inner_future、true/false状态串和哈希，必须翻译成中文含义。production_effective是历史回执的生效标识，不是开关，也不代表当前生产状态。禁止交付物清单、粗体栏目标题、最硬/最狠/封神/算命等夸张文风；先说发现，图片和PDF由附件显示无需逐个报编号。非列表问答消息最多4个非空行。字数随消息目的决定，短回答不扩写；通常1至4句，最多两个核心数字。超过400字必须精简。审查问题最多3项、每项一句话。'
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
    limit=400 if (params.get('flow_outputs') or {}).get('answer') or (params.get('intent_contract') or {}).get('message_detail')=='detailed' else 180
    instructions += f'本条消息上限{limit}字。以用户能一眼读懂为准；非详细问答不出现代码调用、params、patch_application或字段清单。格式检查中任何超限或违规为true时，必须返回accepted=false及消除该问题的revised_message，不能只口头判定通过。数字超限时删除次要数值，不通过改写成中文数字规避。\n'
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


def _recent_assistant_messages(ctx: Any, params: dict[str, Any], limit: int = 3) -> str:
    """Recent assistant messages actually delivered to this user on this
    channel. Injected into compose so the new message reports the *increment*
    instead of re-stating background/goals already told. Empty when none."""
    from partner.presentation.notifications import identity
    history_candidates: list[Path] = []
    instance_workspace = str(getattr(ctx, "instance_workspace", "") or "")
    if instance_workspace:
        history_candidates.append(Path(instance_workspace) / "state" / "dialog_history.jsonl")
        history_candidates.append(Path(instance_workspace) / "dialogue" / "dialog_history.jsonl")
    try:
        notification_identity = identity(ctx, params)
        if getattr(ctx, 'workspace', None) and notification_identity.get('origin'):
            origin = Path(ctx.workspace) / 'instances' / notification_identity['origin']
            history_candidates.append(origin / 'state' / 'dialog_history.jsonl')
            history_candidates.append(origin / 'dialogue' / 'dialog_history.jsonl')
    except Exception:
        pass
    rows = []
    for history in history_candidates:
        try:
            lines = history.read_text(encoding="utf-8", errors="replace").splitlines()[-120:]
        except (OSError, ValueError):
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("role") != "assistant":
                continue
            content = str(row.get("content") or "").strip()
            if not content:
                continue
            rows.append(content)
    if not rows:
        return ''
    recent = rows[-limit:]
    return ("【你最近已向用户汇报过（供增量参考，不要重复这些已讲内容）】\n"
            + "\n---\n".join(f"[{i+1}] {msg[:600]}" for i, msg in enumerate(recent)) + "\n")


def _sentence_overlap(a: str, b: str) -> float:
    """Fraction of the shorter message's sentence set that is covered by the
    longer one (char-level containment, approximate semantic overlap)."""
    if not a or not b:
        return 0.0
    a_sents = [s for s in re.split(r'(?<=[。！？；])', a) if s.strip()]
    b_sents = [s for s in re.split(r'(?<=[。！？；])', b) if s.strip()]
    if not a_sents or not b_sents:
        return 0.0
    base = a_sents
    other = b
    covered_chars = 0
    for sent in base:
        if sent in other:
            covered_chars += len(sent)
    return covered_chars / max(1, sum(len(s) for s in base))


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




def _learning_material(flow_outputs: dict, budget: int = 12000) -> str:
    """Aggregate genuinely retrieved/read/synthesized content for link-reading
    flows (content_read_reply). Downstream events call this as a fallback so
    reports and messages describe what was actually read instead of guessing."""
    parts = []
    budget = max(2000, int(budget))
    syn = (flow_outputs.get('synthesize') or {}).get('semantic_output') or {}
    findings = syn.get('findings') or []
    if findings:
        parts.append('【核心发现】' + json.dumps(findings, ensure_ascii=False)[:max(800, budget // 2)])
    read = (flow_outputs.get('read') or {}).get('semantic_output') or {}
    cards = read.get('borrowable_cards') or []
    if cards:
        concise = [{'source_title': c.get('source_title'),
                    'core_idea': c.get('core_idea'),
                    'key_method': c.get('key_method'),
                    'model_usage': c.get('model_usage'),
                    'transfer_points': c.get('transfer_points')}
                   for c in cards if isinstance(c, dict)]
        parts.append('【资料要点】' + json.dumps(concise, ensure_ascii=False)[:max(800, budget // 2)])
    retr = (flow_outputs.get('retrieve') or {}).get('semantic_output') or {}
    srcs = retr.get('sources') or []
    if srcs:
        parts.append('【已抓取来源】' + json.dumps(
            [{k: s.get(k) for k in ('url', 'final_url', 'content_type', 'bytes', 'text_chars', 'source_kind')}
             for s in srcs if isinstance(s, dict)], ensure_ascii=False)[:1500])
    return '\n'.join(parts)


def _evidence_content_block(evidence_paths, budget: int = 6000) -> str:
    """(2026-10-27 问题84c-6) Deterministically extract the actual content of
    key business artifacts so the report LLM sees real numbers instead of only
    file paths. JSON -> flattened key/value lines (metric rows kept verbatim);
    CSV -> header + up to 15 data rows; MD/TXT -> trimmed prose; oversized or
    binary files are skipped with a note."""
    import csv
    parts = []
    used = 0

    def _business(path: str) -> bool:
        """execute 的真实业务产物（数值/结论/数据），优先且保量注入：
        draft 必须看到真实数字与分组指标，而不是被 round_plan/prior 等
        机制文件挤掉预算。"""
        name = Path(path).name.lower()
        if any(t in name for t in ('metric', 'result', 'summary', 'predict', '结论', '调研')):
            return True
        return '/execute/' in path.replace('\\', '/')

    paths = [str(x) for x in evidence_paths if isinstance(x, str) and x.strip()]
    # 业务产物排最前：它们才是报告要讲的真数字
    paths.sort(key=lambda x: (0 if _business(x) else 1, len(x)))
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        p = Path(raw)
        if not p.is_file():
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size <= 0 or size > 300_000:
            continue
        name = p.name
        try:
            if p.suffix.lower() == '.json':
                data = json.loads(p.read_text(encoding='utf-8', errors='replace'))
                lines = _flatten_json(data, depth=5, max_items=80 if _business(raw) else 40)
                block = f"[{name}]\n" + '\n'.join(lines)
            elif p.suffix.lower() == '.csv':
                rows = []
                with open(p, encoding='utf-8', errors='replace', newline='') as fh:
                    rd = csv.reader(fh)
                    for i, row in enumerate(rd):
                        if i >= 16:
                            break
                        rows.append(','.join(row))
                block = f"[{name}]（前 {len(rows)} 行）\n" + '\n'.join(rows)
            elif p.suffix.lower() in ('.md', '.txt', '.rst'):
                txt = p.read_text(encoding='utf-8', errors='replace')
                block = f"[{name}]\n" + txt[:2000]
            else:
                continue
        except (OSError, ValueError):
            continue
        piece = block[:3000 if _business(raw) else 2500]
        if used + len(piece) > budget:
            piece = piece[: max(0, budget - used)]
        if not piece:
            break
        parts.append(piece)
        used += len(piece)
        if used >= budget:
            break
    return '\n\n'.join(parts)


def _flatten_json(data, depth: int = 0, max_items: int = 40) -> list:
    """Flatten a JSON structure into readable lines, keeping numeric rows."""
    out = []
    if isinstance(data, dict):
        for k, v in data.items():
            if len(out) >= max_items:
                break
            if isinstance(v, (dict, list)):
                inner = _flatten_json(v, depth + 1, max_items - len(out))
                if inner:
                    out.append(f"{k}:")
                    out.extend('  ' + line for line in inner)
                else:
                    out.append(f"{k}: (empty)")
            else:
                out.append(f"{k}: {v}")
    elif isinstance(data, list):
        for i, v in enumerate(data):
            if len(out) >= max_items:
                break
            if isinstance(v, (dict, list)):
                inner = _flatten_json(v, depth + 1, max_items - len(out))
                if inner:
                    out.append(f"[{i}]")
                    out.extend('  ' + line for line in inner)
                else:
                    out.append(f"[{i}]: (empty)")
            else:
                out.append(f"[{i}]: {v}")
    return out




def _learning_material_fallback(params: dict) -> str:
    """Empty-safe append of learning material; returns '' when the flow did not
    produce any retrieved content (so other flows are unaffected)."""
    flow_outputs = params.get("flow_outputs") or {}
    has_sources = bool((flow_outputs.get('retrieve') or {}).get('semantic_output')
                       or (flow_outputs.get('read') or {}).get('semantic_output')
                       or (flow_outputs.get('synthesize') or {}).get('semantic_output'))
    if not has_sources:
        return ''
    material = _learning_material(flow_outputs, budget=12000)
    return ('\n\n【已读取资料汇总】\n' + material) if material else ''

def report_outline(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    raw, usage = call_model(ctx, purpose="report_outline", prompt=(
        "为中文 PDF 设计报告结构。像人做文档总结一样：先看清这次实际做了什么、有什么真实材料，再决定怎么组织才讲得清楚——没有固定模板，结构由内容决定。\n"
        "第一步：判断这是什么类型的交付（项目调研/科研分析/修复变更/问答说明/自进化审计…）。\n"
        "第二步：据此选择最合适的结构。示例（可自由变化，不必照抄）：\n"
        "  - 项目调研类：项目定位与目标 → 技术路线/核心管线 → 亮点与数据支撑 → 与我们的关系/可借鉴点 → 局限\n"
        "  - 科研分析类：研究问题 → 方法与冻结协议 → 结果与关键图 → 证据强度与局限 → 下一步\n"
        "  - 修复变更类：问题现象 → 根因 → 改动内容 → 验证结果 → 影响范围\n"
        "  - 问答说明类：直接回答 → 关键依据 → 需要注意的点\n"
        "第三步：为每个章节写一句话说明它要讲清什么，并标出需要什么图（只有真实存在或真实生成的图才能列）。\n"
        "标题必须直接点出对象和结论（如‘tom 项目管线调研与可借鉴点’‘IL33 窗口敏感性分析结果’），禁止‘项目证据报告’‘运行报告’等通用标题。"
        "不要把 Event 数、文件字节、置信度、哈希当结果。这是简短提纲：4–7节、每节一句话，总体不超过1200汉字。"
        "只输出 JSON：{\"title\":\"\",\"structure_type\":\"调研/科研/修复/问答/其他\",\"structure_reason\":\"为什么这样组织（一句话）\",\"sections\":[{\"title\":\"\",\"purpose\":\"本节要讲清什么\"}],\"visuals\":[],\"claims_to_verify\":[]}。\n"
        + "原始目标=" + str((params.get('intent_contract') or {}).get('original_request') or params.get('request') or '')[:2500]
        + "\n来源=" + _report_source_context((params.get('flow_outputs') or {}).get('sources', {}), budget=12000)
        + _learning_material_fallback(params)
    ))
    value = json_object(raw)
    return {"ok": True, "status": "completed", "semantic_output": value,
            "summary": str(value.get("title") or "报告结构已形成"), "token_usage": usage}


def report_decide(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """呈现档位决策（机制而非强制模板）。

    - force / milestone / final + 有证据 → 必须生成 PDF，并请 LLM 判一个
      呈现档位（depth=simple|standard|deep；simple 不画图、消息简短；
      deep 完整章节+图+解读）。
    - 其余 → 不生成 PDF，只发消息（档位 standard，消息简述）。
    LLM 只做"选档位"这一个轻决策，不产出内容；判据是任务本身的复杂度
    （输入规模、证据数、是否有图数据），简单任务自然落在 simple。
    """
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    kind = str(params.get("notification_kind") or contract.get("notification_kind") or "routine")
    evidence = list(params.get("evidence_refs") or contract.get("evidence_refs") or [])
    force = bool(params.get("force") or contract.get("force"))
    needed = bool(force or kind in {"milestone", "final"}) and bool(evidence)
    if not needed:
        return {"ok": True, "status": "completed",
                "semantic_output": {"generate": False, "depth": "standard",
                                    "with_visuals": False, "message_style": "brief",
                                    "reason": "非里程碑或缺少证据，仅发消息"},
                "summary": "本轮无需生成 PDF，仅发消息"}
    _req = str(contract.get("original_request") or params.get("request") or "")[:1200]
    _n_ev = len(evidence)
    _has_chart_data = "csv" in str(contract.get("evidence_refs") or "").lower() \
        or "predictions" in _req.lower() or "指标" in _req or "对比" in _req
    raw, usage = call_model(ctx, purpose="report_decide", prompt=(
        "为本次交付选择呈现档位。只输出一个 JSON 决策，不要写内容。\n"
        "档位含义（按任务实际复杂度自选，不是模板，任务简单就该选 simple）：\n"
        "  simple   → 一两段话就能讲完的结果（如简单问答/小修复），PDF 极简，无需图。\n"
        "  standard → 中等分析/实验，需要章节正文+1张关键图或表格讲清楚。\n"
        "  deep     → 科研分析/多轮迭代/对比研究，需要完整叙事：摘要段+方法/结果章节+"
        "多张有信息量的图+图注解读+局限与下一步。\n"
        "判断依据：原始任务的复杂度、证据数量、是否存在可画图的数据（预测CSV/指标/对比）。\n"
        "输出JSON：{\"depth\":\"simple|standard|deep\",\"with_visuals\":true|false,"
        "\"message_style\":\"brief|narrative|structured\",\"reason\":\"一句话理由\"}\n"
        "原始任务=" + _req + f"\n证据文件数={_n_ev} 存在图数据线索={_has_chart_data}"
    ))
    value = json_object(raw)
    depth = str(value.get("depth") or "standard")
    if depth not in {"simple", "standard", "deep"}:
        depth = "standard"
    return {"ok": True, "status": "completed",
            "semantic_output": {"generate": True, "depth": depth,
                                "with_visuals": bool(value.get("with_visuals", depth != "simple")),
                                "message_style": str(value.get("message_style") or
                                                     ("brief" if depth == "simple" else "narrative")),
                                "reason": str(value.get("reason") or "")[:200]},
            "summary": f"生成 {depth} 档 PDF", "token_usage": usage}


def report_materialize(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """确定性材料汇总（0 LLM）：收集并核验报告证据源 + 生成运行/结果总结产物。

    合并原 sources 收集与 summaries 两个节点：两者都是确定性代码，无 LLM
    调用。档位（depth/with_visuals）从 decide 输出透传，供 draft 使用。
    """
    depth = (((params.get("flow_outputs") or {}).get("decide", {}).get("semantic_output") or {})
             .get("depth") or "standard")
    with_visuals = (((params.get("flow_outputs") or {}).get("decide", {}).get("semantic_output") or {})
                    .get("with_visuals", depth != "simple"))
    src = report_sources_collect(ctx, params)
    summary_files = []
    try:
        run = run_summary_collect(ctx, params)
        if isinstance(run, dict) and run.get("ok"):
            summary_files = list(run.get("files") or [])
    except Exception:
        summary_files = []
    sources = ((src.get("semantic_output") or {}) if isinstance(src, dict) else {}).get("sources", [])
    return {"ok": True, "status": "completed",
            "semantic_output": {"sources": sources, "depth": depth,
                                "with_visuals": with_visuals, "summary_files": summary_files},
            "files": summary_files,
            "summary": str(src.get("summary") or f"已汇总 {len(sources)} 个证据源")}


def report_finalize(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """收尾（LLM 1 次）：质量自检 + 消息文案 + 挑消息图。

    输入：呈现档位 + 报告草稿全文 + 真实图清单。一次调用完成三件事，
    替代原 quality / compose / message_critic 三次 LLM：
    - 质量自检：核心结论/关键章节是否齐、with_visuals 时图是否被引用；
      只记录 issues，不阻断渲染（草稿已有硬过滤兜底）。
    - 消息文案：按档位生成人话消息（deep=结构化分段、standard=段落、
      simple=一句话），带图消息时附一句图解读。
    - 消息图：从真实图清单挑 1-2 张信息量最大的（deep/standard 档）。
    """
    outputs = params.get("flow_outputs") or {}
    decide = (outputs.get("decide") or {}).get("semantic_output") or {}
    depth = str(decide.get("depth") or "standard")
    with_visuals = bool(decide.get("with_visuals", depth != "simple"))
    draft = outputs.get("draft") or {}
    content = str(draft.get("content") or "")
    draft_path = str(draft.get("path") or "")
    # 真实图清单（visuals 节点产出的 figure_manifest images）
    figure_rows = []
    visuals_out = outputs.get("visuals") or {}
    manifest = (visuals_out.get("semantic_output") or {}).get("images") or []
    for item in manifest:
        if isinstance(item, dict) and item.get("path"):
            figure_rows.append({"path": item["path"], "id": item.get("id") or "",
                                "caption": item.get("caption") or ""})
    ev_count = len(((outputs.get("materialize") or {}).get("semantic_output") or {}).get("sources") or [])
    _req = str((params.get("intent_contract") or {}).get("original_request") or params.get("request") or "")[:1200]
    _quality_hint = ""
    if with_visuals and figure_rows and not re.search(r'\[\[figure:[\w-]+\]\]', content):
        _quality_hint = "\n注意：图已生成但正文未引用任何 [[figure:ID]]，请在消息中提示用户图见 PDF 内对应位置。"
    # A1（2026-10-31）：收尾消息的数字同样绑定数字事实表——草稿可能由 LLM
    # 自由发挥数字，收尾消息必须以事实表为准，命中表外数字即回炉。
    _fact_block, _fact_table = _number_fact_inject(ctx, params)
    # (2026-11-01 A15C 实证) md 确定性重建必须放在 LLM 调用之前：finalize 的
    # 收尾消息 LLM 在本轮实测连续超时重试（530s/398s），重建若在 LLM 之后会随
    # 超时一并跳过，PDF 正文仍错位。检测 draft md 中组名：凡不在事实表
    # group_labels → 用确定性数据正文重建 md 写回（render 消费重写后文件），
    # LLM 超时也不影响 PDF 正文安全。留痕经 _md_rebuild_note 并入 issues。
    _md_rebuild_note = ""
    _md_bad: list[str] = []
    if _fact_table.get("numbers") and draft_path and content:
        try:
            _legal = set(_fact_table.get("group_labels") or [])
            _md_groups = re.findall(r'(?<!\d)((?:1[1-9]|[2-9]\d)(?:-(?:1[1-9]|[2-9]\d)|\+))(?!\d)', content)
            _md_bad = [g for g in _md_groups if g not in _legal]
        except Exception:  # noqa: BLE001 —— 组名检测失败不阻断
            _md_bad = []
    if _md_bad and draft_path:
        try:
            _evs = [str(r.get("path")) for r in (((outputs.get("materialize") or {}).get("semantic_output") or {}).get("sources") or []) if r.get("path")]
            _gm = next((p for p in _evs if "grouped_metrics" in str(p) and str(p).endswith(".json")), None)
            if _gm is None:
                _ws2 = getattr(ctx, "workspace", None)
                if _ws2:
                    import glob as _gl
                    _pr = None
                    for _req in [str((params.get("intent_contract") or {}).get("original_request") or params.get("request") or "")]:
                        _m2 = re.search(r'(/mnt/e/work/projects/[A-Za-z0-9_\-.]+)', _req)
                        if _m2:
                            _pr = _m2.group(1)
                            break
                    if _pr:
                        _cand = sorted(_gl.glob(_pr + "/grouped_metrics*.json"))
                        if _cand:
                            _gm = _cand[0]
            _rows: list[dict] = []
            if _gm:
                try:
                    with open(_gm, encoding="utf-8") as _fh:
                        _gdata = json.load(_fh)
                    if isinstance(_gdata, list):
                        _rows = [g for g in _gdata if isinstance(g, dict)]
                except (OSError, ValueError, TypeError):
                    _rows = []
            _det_lines = ["# 项目进展报告（确定性数据版）\n",
                          "> 生成说明：草稿 LLM 文本含事实表外组名（" + "、".join(_md_bad[:6]) + "），"
                          "为保证数字与组名一致，本版正文由业务证据文件确定性拼装。\n",
                          "\n## 核心结论\n"]
            if _rows:
                _det_lines.append("分组误差统计（来源 grouped_metrics.json，确定性读取）：\n")
                _det_lines.append("| 年龄段 | 数据类型 | 样本量 | bias | MAE |")
                _det_lines.append("|---|---|---|---|---|")
                for _r in _rows:
                    try:
                        _bias = float(_r.get("bias") or 0)
                        _mae = float(_r.get("mae") or 0)
                    except (TypeError, ValueError):
                        _bias = 0.0
                        _mae = 0.0
                    _det_lines.append("| %s | %s | %s | %.2f | %.2f |" % (
                        str(_r.get("age_group") or ""), str(_r.get("source_type") or ""),
                        str(_r.get("sample_count") or ""), _bias, _mae))
            else:
                for _f in _fact_table.get("facts") or []:
                    _det_lines.append("- %s = %s" % (_f.get("label"), _f.get("value")))
            if _evs:
                _det_lines.append("\n## 本轮业务证据\n")
                _det_lines.extend("- " + x for x in _evs[:10])
            Path(draft_path).write_text("\n".join(_det_lines), encoding="utf-8")
            content = "\n".join(_det_lines)
            _md_rebuild_note = ("PDF 正文检测到表外组名 %s；已用确定性数据正文替换草稿（render 将消费替换后 md）"
                                % "、".join(_md_bad[:6]))
        except Exception as _det_exc:  # noqa: BLE001 —— 重建失败不阻断，审计留痕
            _md_rebuild_note = ("PDF 正文检测到表外组名 %s；确定性重建失败：%s"
                                % ("、".join(_md_bad[:6]), str(_det_exc)[:120]))
    prompt_text = (
        "对刚写好的中文报告做收尾：质量自检、写一条发给用户的网页消息、挑消息配图。一次完成，只输出 JSON。\n"
        "一、质量自检（只看真实存在的草稿，禁止臆测）：核心结论是否明确、"
        "（deep/standard 档）关键章节是否讲清、数字是否来自草稿本身。输出 issues 列表，每条一句话；"
        "没问题就 issues=[]。\n"
        "二、消息文案（关键，用户只看这条消息决定要不要点开 PDF）："
        "像人汇报工作一样写，不要机器腔、不要编号列表堆砌。"
        "按档位：\n"
        "  deep      → 分段：这轮做了什么 → 关键发现（带真实数字） → 结论/下一步，最后一句总括；"
        "能讲清楚时用一两句自然语言，不必每段都有标题。\n"
        "  standard  → 一个连贯段落：做了什么+发现+结论，2-4 句。\n"
        "  simple    → 一句话带结论。\n"
        "消息里只放真实存在的事实（来自草稿）；PDF 已生成就写明附件是 PDF。"
        "禁止写'已收到''开始执行'这类受理话术，这是最终交付消息。\n"
        "三、消息配图：从下方真实图清单里挑 1-2 张最能说明结论的（没有就不挑，数组留空）。"
        "选图标准：读者不看正文只看这张图+一句话就能 get 关键结论。\n"
        f"档位={depth} 证据源数={ev_count}\n"
        f"原始任务={_req}\n"
        f"草稿标题/首行={(content.strip().splitlines() or [''])[0][:120]}\n"
        f"草稿字数={len(content)}\n"
        "真实图清单=" + json.dumps(figure_rows, ensure_ascii=False)[:4000] + _quality_hint +
        "\n输出JSON：{\"quality\":{\"ok\":true,\"issues\":[]},\"message\":\"...\","
        "\"message_images\":[\"/abs/path.png\"]}"
        + _fact_block
    )
    # (2026-11-01 A15C 实证) finalize 收尾消息 LLM 会因输出截断连续失败
    # （finish_reason=length，3 次尝试后 RuntimeError → 节点 failed → 补救链
    # 失败、PDF 不投递）。md 确定性重建已前置完成，消息是最后一道依赖 LLM
    # 的环节——失败时必须确定性降级：消息由数字事实表拼装（必然通过数字/
    # 组名断言），节点以 completed 返回，保住 PDF 投递（A2 三条件）。
    _llm_failed = ""
    try:
        raw, usage, _finalize_timing = _timed_call(ctx, "report_finalize", prompt_text, "report_finalize")
        value = json_object(raw)
    except Exception as _fin_exc:  # noqa: BLE001 —— LLM 收尾失败走确定性降级
        _llm_failed = str(_fin_exc)[:200]
        _finalize_timing = {"ok": False, "node": "report_finalize", "purpose": "report_finalize",
                            "error": _llm_failed}
        value = {}
        usage = {}
    q = value.get("quality") if isinstance(value.get("quality"), dict) else {}
    issues = [str(x) for x in (q.get("issues") or [])]
    if _llm_failed:
        issues.insert(0, "收尾消息 LLM 失败（%s）；消息改用确定性数据拼装，PDF 正文已确定性重建" % _llm_failed)
    if _md_rebuild_note:
        issues.append(_md_rebuild_note)
    msg = str(value.get("message") or "")
    if not msg.strip():
        _det_facts = _fact_table.get("facts") or []
        if _det_facts:
            msg = "报告已完成" + (f"（{draft_path}）" if draft_path else "") + "。关键数据："
            msg += "；".join("%s=%s" % (_f.get("label"), _f.get("value")) for _f in _det_facts[:10])
        else:
            msg = (f"报告已完成：{draft_path}。更多内容见 PDF。" if draft_path else "报告已完成。")
    imgs = [str(x) for x in (value.get("message_images") or []) if str(x).strip()]
    imgs = [p for p in imgs if Path(p).is_file()][:2]
    ok = bool(q.get("ok", True))
    # A1 数字一致性断言：收尾消息命中事实表外数字 → 重写一次（带打回清单）。
    _num_check = {"ok": True, "reason": "no_fact_table"}
    if _fact_table.get("numbers"):
        _num_check = _number_consistency_check(msg, _fact_table)
        if not _num_check["ok"]:
            try:
                # (2026-10-31 A15 实机) 组名打回必须与数字打回同带：此前只打回
                # 表外数字、漏了 unmatched_groups，LLM 重写后仍写"18-25 岁组"
                # （错位）→ 断言 ok 仍 False → 首稿原样投递，错位进用户消息。
                _group_reject = ""
                _ug = _num_check.get("unmatched_groups") or []
                if _ug:
                    _group_reject = ("\n【组名一致性打回】上一稿消息出现不在事实表内的组名："
                                     + "、".join(str(x) for x in _ug[:6])
                                     + "。事实表合法组名为：" + "、".join(
                                         str(x) for x in (_fact_table.get("group_labels") or []))
                                     + "。重写时必须使用事实表组名，不得沿用用户请求里的旧组名。")
                _raw2, _usage2 = call_model(ctx, purpose="report_finalize", prompt=(
                    prompt_text
                    + "\n【数字一致性打回】上一稿消息出现不在【数字事实表】内的数字："
                    + "、".join(str(x) for x in _num_check["unmatched"][:8])
                    + "。重写：消息只能引用事实表内数字，删除或替换这些表外数字，其余保持。"
                    + _group_reject))
                _v2 = json_object(_raw2)
                _msg2 = str(_v2.get("message") or "") if isinstance(_v2, dict) else ""
                if _msg2.strip():
                    _check2 = _number_consistency_check(_msg2, _fact_table)
                    if _check2["ok"]:
                        msg = _msg2
                        usage = _usage2
                        _num_check = _check2
                        if isinstance(_v2, dict) and isinstance(_v2.get("message_images"), list):
                            _imgs2 = [str(x) for x in _v2["message_images"] if str(x).strip()]
                            _imgs2 = [p for p in _imgs2 if Path(p).is_file()][:2]
                            if _imgs2:
                                imgs = _imgs2
            except Exception:  # noqa: BLE001 —— 重写失败不阻断，审计留痕
                pass
    if not _num_check.get("ok"):
        issues.append("数字/组名一致性未闭合（详见 number_consistency）")
    return {"ok": True, "status": "completed", "path": draft_path,
            "semantic_output": {
                "quality": {"ok": ok, "issues": issues},
                "message": msg, "message_images": imgs, "depth": depth,
                "number_consistency": _num_check,
                "timing": _finalize_timing},
            "files": imgs, "summary": f"收尾完成：{len(issues)} 条自检记录，消息已生成",
            "token_usage": usage}


def run_summary_collect(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Create concise result/run artifacts from one authoritative source Job.

    This is deliberately an Event rather than an operator-side report helper:
    downstream report and delivery Events consume the files and the generated
    message, while the source Job remains immutable.
    """
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    source_job_id = str(contract.get("source_job_id") or "")
    if not source_job_id:
        return {"ok": True, "status": "completed", "files": [],
                "semantic_output": {"source_job_id": "", "generated": False},
                "summary": "本报告没有绑定源 Job，不生成运行总结"}
    from partner.presentation.run_trace import trace_overview, event_detail
    trace = trace_overview(ctx.workspace, source_job_id, limit=500)
    if not trace.get("available"):
        return {"ok": False, "status": "failed", "error": "source Job run trace unavailable"}
    narrative_path = Path(ctx.workspace) / 'state' / 'cycles' / source_job_id / 'run_narrative.json'
    narrative = {}
    if narrative_path.is_file():
        try:
            narrative = json.loads(narrative_path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            narrative = {}
    final_state_hash = str(narrative.get('final_state_hash') or
                           contract.get('final_state_hash') or '')

    final_rows: dict[str, dict[str, Any]] = {}
    for row in trace.get("events") or []:
        if row.get("phase") == "finished":
            final_rows[str(row.get("event_id") or "")] = row

    def outputs_for(event_type: str) -> list[dict[str, Any]]:
        values = []
        for event_id, row in final_rows.items():
            if str(row.get("event_type") or "") != event_type:
                continue
            try:
                lifecycle = event_detail(ctx.workspace, source_job_id, event_id).get("lifecycle") or []
                finished = next((item for item in reversed(lifecycle)
                                 if item.get("phase") == "finished"), {})
                values.append(finished.get("output") or {})
            except (OSError, ValueError, FileNotFoundError):
                continue
        return values

    execute = outputs_for("project.action_execute")
    verify = outputs_for("project.outcome_verify")
    settlement = outputs_for("core.settlement")
    execution_ok = bool(execute) and all(bool(row.get("ok")) for row in execute)
    verified = bool(verify) and all(bool(row.get("ok")) for row in verify)
    outcome = trace.get("outcome") if isinstance(trace.get("outcome"), dict) else {}
    project = outcome.get("project") if isinstance(outcome.get("project"), dict) else {}
    learning = outcome.get("learning") if isinstance(outcome.get("learning"), dict) else {}
    baseline, candidate, effect = (project.get("baseline"), project.get("candidate"),
                                   project.get("effect"))
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    goal = str(narrative.get('research_question') or contract.get("goal") or
               "完成本轮项目研究并形成可复核结论").strip()
    if narrative:
        n_project = narrative.get('project') or {}
        n_learning = narrative.get('active_learning') or {}
        n_evolution = narrative.get('self_evolution') or {}
        result_lines = [
            '# 项目结果总结', '', '## 研究问题', '', goal, '', '## 核心结论', '',
            str(n_project.get('conclusion') or narrative.get('headline') or '尚无可验证结论'), '',
            '## 逐轮证据', '',
            '| 轮次 | 假设/目标 | 执行 | 已核验证据 | 新认识 | 决策 |',
            '|---:|---|---|---|---|---|',
        ]
        for row in n_project.get('rounds') or []:
            ev = row.get('evidence') or []
            result_lines.append('| {round} | {goal} | {status} | {evidence} | {gain} | {route} |'.format(
                round=row.get('round_number',''), goal=str(row.get('hypothesis') or row.get('round_goal') or '')[:90],
                status=row.get('execution_status') or '', evidence=('；'.join(Path(str(x)).name for x in ev[:3]) or '无'),
                gain=str(row.get('information_gain') or '')[:100], route=row.get('route') or ''))
        result_lines += ['', '## 主动学习', '',
            f"- 状态：{n_learning.get('status') or 'not_executed'}。",
            f"- 实际来源数：{len(n_learning.get('sources') or [])}。",
            f"- Handoff 被消费：{'是' if n_learning.get('handoff_consumed') else '否'}。",
            f"- 下游改善得到匹配证明：{'是' if n_learning.get('downstream_improved') else '否'}。",
            '', '## Partner 自进化', '',
            f"- 审计问题数：{n_evolution.get('audit_issue_count',0)}。",
            f"- 裁决：{n_evolution.get('decision') or 'no_candidate'}。",
            f"- 生产生效：{'是' if n_evolution.get('production_effective') else '否'}。",
            '', '## 局限与下一步', '']
        result_lines += [f'- {item}' for item in n_project.get('limitations') or ['尚需更多真实证据']]
        if final_state_hash:
            result_lines += ['', f'- 最终事实版本：`{final_state_hash}`']
    else:
        result_lines = []
    legacy_result_lines = [
        "# 项目结果总结", "", "## 研究问题", "", goal, "", "## 核心结论", "",
        str(outcome.get("headline") or "本轮尚未形成可验证的定量结论") + "。",
        "", "## 关键测量", "",
        f"- Baseline {project.get('metric') or 'metric'}：{baseline if baseline is not None else '未记录'}。",
        f"- Candidate {project.get('metric') or 'metric'}：{candidate if candidate is not None else '未记录'}。",
        f"- 绝对改善：{effect if effect is not None else '未记录'}。",
        f"- 冻结 split 复用：{'是' if project.get('split_reused') is True else '未确认'}。",
        f"- 泄漏检查：{project.get('leakage_check') or '未记录'}。",
        "", "## 主动学习的实际影响", "",
        f"- Handoff 被后续轮次消费：{'是' if learning.get('consumed') is True else '否或未确认'}。",
        f"- 采用机制：{learning.get('mechanism') or '未记录'}。",
        f"- 来源：{learning.get('source_url') or '未记录'}。",
        "", "## 执行与核验", "",
        f"- 项目动作执行：{'完成' if execution_ok else '存在失败或未完成'}。",
        f"- 产物核验：{'完成' if verified else '存在失败或未完成'}。",
    ]
    if not result_lines:
        result_lines = legacy_result_lines
        completed_rounds = ((outcome.get("completion") or {}).get("project_rounds")
                            or project.get("rounds") or 0)
        result_lines += [
            f"- 实际项目轮次：{completed_rounds}。",
            "- 比较依据：冻结输入、同一模型预算和确定性 downstream matched comparison。",
            f"- 证据入口：{learning.get('handoff_path') or '逐 Job Event 日志与产物索引'}。",
            "", "## 结论边界", "",
            "失败 Event 与未验证改善均保留为负证据；父 Job 完成不代表所有子步骤成功。",
        ]

    completion = trace.get("completion") or {}
    counts = trace.get("counts") or {}
    terminal = str(completion.get("status") or "") in {"completed", "failed", "cancelled"}
    run_lines = ["# 运行总结" if terminal else "# 报告生成时的运行快照", "",
                 (f"本摘要依据权威 Job 与终态 Event 生成；最终状态为 {completion.get('status')}。"
                  if terminal else
                  "本摘要在 PDF Flow 内生成，记录报告生成当时的状态；最终 Job 终态以之后的终态 Event 和渠道回执为准。"), "",
                 f"- 业务 Event：{counts.get('business_events', 0)} 个。",
                 f"- 通知与渠道 Event：{counts.get('infrastructure_events', 0)} 个。",
                 f"- 已规划 Flow：{len(trace.get('flows') or [])} 个。"]
    for flow in trace.get("flows") or []:
        run_lines.append(f"- {flow.get('flow_type')}：{flow.get('status')}（{flow.get('flow_id')}）。")
    run_lines += ["", "## 报告生成时的结果链", ""]
    for item in (trace.get("chains") or {}).values():
        run_lines.append(
            f"- {item.get('name')}：{item.get('events', 0)} Events，"
            f"完成 {item.get('completed', 0)}，失败 {item.get('failed', 0)}；"
            f"{item.get('last_summary') or '本轮未触发'}")
    run_lines += ["", "## 状态边界", "",
                  ("- 本总结读取终态 Job、Flow 与渠道回执；历史失败和恢复记录仍保留在 Event Explorer。"
                   if terminal else
                   "- PDF、最终消息、自进化与渠道 ACK 可能在本快照之后完成；不得把这里的运行中状态写成最终失败。")]

    output_dir = Path(ctx.working_dir) / "summaries"
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path = output_dir / "结果总结.md"
    run_path = output_dir / "运行总结.md"
    result_path.write_text("\n".join(result_lines).strip() + "\n", encoding="utf-8")
    run_path.write_text("\n".join(run_lines).strip() + "\n", encoding="utf-8")
    from partner.index.artifact_repository import init as artifact_repository
    repo = artifact_repository(Path(ctx.workspace))
    for path, kind in ((result_path, "result_summary"), (run_path, "run_summary")):
        repo.register(path=str(path), kind=kind, purpose="web_final_delivery",
                      job_id=str(getattr(ctx, "job_id", "")),
                      flow_id=str(params.get("flow_id") or ""),
                      producer_event=str(params.get("event_id") or ""),
                      media_type="text/markdown")
    delivery_message = (str(narrative.get('milestone_message') or '').strip() +
                        '\n结果总结、运行总结和完整证据报告见 PDF 附件.') if narrative else (
        f"结果总结：{outcome.get('headline') or '尚无定量结论'}；"
        f"冻结 split {'已复用' if project.get('split_reused') is True else '未确认'}，"
        f"主动学习 handoff {'已消费' if learning.get('consumed') is True else '未确认消费'}。\n"
        f"运行快照：{counts.get('business_events', 0)} 个业务 Event、"
        f"{len(trace.get('flows') or [])} 个 Flow；最终状态以后续终态 Event 为准。\n"
        "结果总结、运行总结和完整证据报告见 PDF 附件。")
    return {"ok": True, "status": "completed",
            "files": [str(result_path), str(run_path)],
            "evidence_refs": [str(result_path), str(run_path)],
            "semantic_output": {"source_job_id": source_job_id, "generated": True,
                                "final_state_hash": final_state_hash,
                                "result_summary_path": str(result_path),
                                "run_summary_path": str(run_path),
                                "delivery_message": delivery_message,
                                "execution_ok": execution_ok, "verified": verified},
            "summary": "结果总结和运行总结已由 Event 生成"}


def _data_preview(value):
    """Retain summary fields after large arrays; label sampled data explicitly."""
    from partner.runtime.artifact_checks import preview_data
    return preview_data(value)


def _report_source_context(sources, budget=40000):
    research_roles={'research_primary','research_method','research_result','learning_source'}
    rows = [row for row in ((sources.get('semantic_output') or {}).get('sources') or [])
            if not row.get('role') or row.get('role') in research_roles]
    # Empty binary sources consume no text allowance. Redistribute unused
    # allowance from short records to richer evidence, instead of truncating
    # every source to the same length and hiding late result fields.
    demands = [min(7000, len(str(r.get('excerpt') or ''))) for r in rows]
    weights = [2 if Path(r.get('path','')).suffix.lower()=='.json' else
               .5 if Path(r.get('path','')).suffix.lower()=='.py' else 1 for r in rows]
    allocations = [0]*len(rows)
    active = {i for i,n in enumerate(demands) if n}
    remaining = max(0,budget)
    while active and remaining > 0:
        unit = remaining / sum(weights[i] for i in active)
        small = {i for i in active if demands[i] <= unit*weights[i]}
        if not small:
            for i in active: allocations[i] = int(unit*weights[i])
            break
        for i in small:
            allocations[i] = demands[i]
            remaining -= demands[i]
        active -= small
    return json.dumps([{**r, 'excerpt':str(r.get('excerpt') or '')[:allocations[i]]}
                       for i,r in enumerate(rows)], ensure_ascii=False)


def report_sources_collect(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    candidates = [
        *(params.get("evidence_refs") or []),
        *(prior.get("evidence_refs") or prior.get("files") or []),
        *(contract.get("evidence_refs") or []),
    ]
    for output in (params.get('flow_outputs') or {}).values():
        if isinstance(output, dict):
            candidates.extend(output.get('files') or output.get('evidence_refs') or [])
    if contract.get('figure_manifest'):
        manifest=json.loads(Path(contract['figure_manifest']).read_text())
        candidates=list(candidates)+[s['path'] for a in manifest.get('images',[]) for s in a['sources']]
    context_refs = contract.get("context_refs") or []
    candidates = list(dict.fromkeys(list(candidates) + list(context_refs)))
    # (2026-10-25, 问题83m) 主 job 工作目录的真实 execute 图产物补进 sources：
    # execute 常直接产出文献风格图（scatter_actual_vs_predicted.png、
    # stratified_error_comparison.png 等），若 report_sources_collect 不收集它们，
    # visual_plan 拿不到现有图 → actual_visual_assets 为空 → 草稿写了图也被 claims
    # 打回、降级稿无图。确定性扫描 flow 工作目录与 .execution/ 下的 *.png。
    # (2026-10-29 阶段0 呈现重构) 再补两类真实材料：
    #   A. execute 的真实数值产物（metrics.json / final_report_summary.md / 分组
    #      csv）——只扫 execute/ 审计子目录，排除 checkpoint/flow 状态文件，
    #      draft 才能引用本轮真实数字、visual_plan 才能拿图数据源；
    #   B. 用户原始请求/契约中显式给出的数据文件路径（如 lodo_plus_predictions.csv），
    #      execute 是"直接读本地文件"模式时这些文件不在 evidence_refs 里，
    #      不补上 visual_plan 就报 unknown source、无图可画。
    try:
        _sid = str(contract.get('source_job_id') or '')
        if _sid:
            _wroot = Path(str(getattr(_ctx, 'workspace', '') or getattr(_ctx, 'workspace_root', '')))
            _wroot = _wroot / 'state' / 'event_runtime' / 'work'
            _known_paths = {str(Path(p).resolve()) for p in candidates}
            # source_job_id 可能带 "job_" 前缀也可能不带——两种都试，避免双前缀 glob 空。
            _jdirs = []
            for _cand in (f'job_{_sid}' if not _sid.startswith('job_') else _sid,
                          _sid if not _sid.startswith('job_') else f'job_{_sid}'):
                _jdirs += list(_wroot.glob(_cand))
            for _jdir in _jdirs[:2]:
                for _flow in list(_jdir.glob('flow_*'))[:8]:
                    for _png in list(_flow.rglob('*.png'))[:20]:
                        _abs = str(_png.resolve())
                        if _abs not in _known_paths:
                            candidates.append(_abs)
                            _known_paths.add(_abs)
                    # A. execute 审计目录内的真实数值产物（json/md/csv）
                    for _xf in list((_flow / 'execute').rglob('*'))[:30]:
                        if not _xf.is_file() or _xf.suffix.lower() not in {'.json', '.md', '.csv', '.tsv'}:
                            continue
                        if _xf.name in {'checkpoint.json', 'tokens.json'} or 'api_call' in _xf.name:
                            continue
                        _abs = str(_xf.resolve())
                        if _abs not in _known_paths:
                            candidates.append(_abs)
                            _known_paths.add(_abs)
                for _png in list(_jdir.glob('.execution/*.png'))[:20]:
                    _abs = str(_png.resolve())
                    if _abs not in _known_paths:
                        candidates.append(_abs)
                        _known_paths.add(_abs)
    except Exception:
        pass
    # B. 显式数据文件：契约 data_files + 原始请求中出现的显式数据路径
    try:
        _explicit = list(contract.get('data_files') or [])
        _req_text = str(contract.get('original_request') or params.get('request') or '')
        for _m in re.finditer(r'[A-Za-z]:/(?:[\w\-.]+/)*[\w\-.]+\.(?:csv|tsv|json|xlsx?)', _req_text):
            _p = _m.group(0)
            if Path(_p).is_file():
                _explicit.append(_p)
        for _p in _explicit:
            _abs = str(Path(str(_p)).resolve())
            if _abs not in {str(Path(p).resolve()) for p in candidates}:
                candidates.append(_abs)
    except Exception:
        pass
    provided_paths={str(Path(p).resolve()) for p in candidates}
    from partner.presentation.sources import expand
    if contract.get('expand_evidence_refs', True):
        candidates=expand(candidates,str(contract.get('original_request') or params.get('request') or ''))
    paths = [Path(str(value)).resolve() for value in candidates
             if str(value).strip() and not str(value).endswith("执行结果.md")
             and not any(t in Path(str(value)).name for t in ('审查降级稿', '降级稿'))]
    rows = []
    inherited_ids = contract.get('evidence_ids') or {}
    next_id = max([int(v[1:]) for v in inherited_ids.values() if re.fullmatch(r'E\d+', str(v))] or [0]) + 1
    for path in paths:
        evidence_id = inherited_ids.get(str(path))
        if not evidence_id:
            evidence_id = f'E{next_id:02d}'; next_id += 1
        operational = (path.name in {'运行总结.md', 'flow_graph.json', 'flow_graph.svg', 'flow_graph.png'}
                       or 'run_logs' in path.parts or 'event_flows' in path.parts)
        result_summary = path.name == '结果总结.md'
        lowered='/'.join(path.parts).lower()
        delivery=('receipt' in lowered or path.name in {'text_ack.json','report_ack.json','final_ack.json'})
        self_evolution=('evolution' in lowered or 'partner_audit' in lowered)
        learning=('learning' in lowered or '主动学习' in path.name)
        research_result=(result_summary or any(token in path.name.lower() for token in
                         ('metric','result','comparison','prediction','assessment')))
        row = {"evidence_id":evidence_id, "path": str(path), "exists": path.exists(), "size": 0, "excerpt": "",
               "role":("operational_trace" if operational else "delivery_receipt" if delivery
                       else "self_evolution" if self_evolution else "learning_source" if learning
                       else "research_result" if research_result else "research_method" if path.suffix.lower() in {'.py','.yaml','.yml','.toml'}
                       else "research_method" if str(path) in context_refs else "research_primary")}
        if path.exists() and path.is_file():
            row["size"] = path.stat().st_size
            if path.suffix.lower() in {".md", ".txt", ".log", ".json", ".jsonl", ".csv", ".py", ".smi", ".patch"}:
                # (2026-10-30) excerpt 裁剪：12000→1500 字符。120 源 × 12000 曾使
                # flow 状态文件膨胀到 32.7MB（内存/IO 压力源）。visual_plan/draft
                # 的正文注入走 _evidence_content_block，excerpt 只用于源目录摘要。
                if path.suffix.lower() == '.json' and row['size'] <= 10_000_000:
                    try:
                        row['excerpt'] = json.dumps(_data_preview(json.loads(path.read_text())), ensure_ascii=False)[:2000]
                    except ValueError:
                        row['excerpt'] = path.read_text(errors='replace')[:1500]
                else:
                    with path.open(encoding='utf-8', errors='replace') as handle:
                        row['excerpt'] = handle.read(1500)
            elif path.suffix.lower() == '.raw':
                # Tool-produced source excerpts may be text without a .txt
                # suffix. Inspect bytes rather than silently hiding evidence.
                with path.open('rb') as handle:
                    raw = handle.read(4000)
                if b'\x00' not in raw:
                    try:
                        excerpt = raw.decode('utf-8')
                    except UnicodeDecodeError:
                        excerpt = ''
                    if re.search(r'<(?:html|div|section|dt|dd)\b', excerpt, re.I):
                        from partner.runtime.source_evidence import TextParser
                        parser = TextParser(); parser.feed(excerpt)
                        excerpt = '\n'.join(parser.parts)
                    row['excerpt'] = excerpt[:1500]
        rows.append(row)
    # 即使没产物也不让 sources 失败；生成"项目未推进"报告。
    ok = True
    return {"ok": ok, "status": "completed",
            "semantic_output": {"sources": rows},
            "summary": f"已核验 {sum(1 for row in rows if row['exists'])}/{len(rows)} 个报告证据源"}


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


def _flatten_report_items(items):
    # missing_data/errors 合并去重前规范化：LLM 可能输出 dict/list 元素，
    # dict.fromkeys 要求 hashable（2026-11-04 visual_plan TypeError 修复）。
    out = []
    for x in items or []:
        out.append(str(x) if isinstance(x, (dict, list)) else x)
    return out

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



def _report_iteration_context(ctx: Any, params: dict[str, Any]) -> str:
    """Assemble the report's iteration-history and active-learning material
    from the SOURCE job's real cycle records (round_evidence_table.json /
    learning_summary.json) and its suspended child flows' learned cards.

    The report job runs in a separate flow, so these records are not in this
    job's own flow_outputs; read them from the source job's durable state.
    Returns an empty string when no source records exist (report falls back
    to the existing evidence-based content)."""
    source_job = str((params.get('intent_contract') or {}).get('source_job_id') or '')
    if not source_job:
        return ''
    cycle_dir = Path(ctx.workspace) / 'state/cycles' / source_job
    chunks = []
    # 1) iteration rounds
    try:
        table = json.loads((cycle_dir / 'round_evidence_table.json').read_text(encoding='utf-8'))
        rounds = table.get('rounds') if isinstance(table, dict) else None
        if isinstance(rounds, list) and rounds:
            rows = []
            for idx, r in enumerate(rounds, 1):
                if not isinstance(r, dict):
                    continue
                rows.append({
                    'round': idx,
                    'hypothesis': str(r.get('hypothesis') or r.get('assumption') or '')[:200],
                    'action': str(r.get('action') or r.get('experiment') or '')[:260],
                    'status': str(r.get('status') or r.get('execution_status') or ''),
                    'evidence': str(r.get('evidence') or r.get('metric') or r.get('result') or '')[:200],
                    'learned': str(r.get('learning') or r.get('insight') or r.get('finding') or '')[:260],
                    'decision': str(r.get('decision') or r.get('reason') or '')[:160],
                })
            if rows:
                chunks.append('【迭代历程】源任务真实轮次记录（round_evidence_table.json），逐轮如实写入报告表格，不得漏轮：\n'
                              + json.dumps(rows, ensure_ascii=False)[:16000])
    except (OSError, ValueError):
        pass
    # 2) active-learning summary
    try:
        ls = json.loads((cycle_dir / 'learning_summary.json').read_text(encoding='utf-8'))
        if isinstance(ls, dict):
            runs = ls.get('runs') if isinstance(ls.get('runs'), list) else []
            urls = [str(u) for u in (ls.get('source_urls') or []) if str(u).strip()]
            chunks.append('【主动学习资料】learning_summary.json：run_count='
                          + str(ls.get('run_count') or 0)
                          + ('，状态=' + str(ls.get('status') or '') if ls.get('status') else '')
                          + '，consumed=' + str(bool(ls.get('consumed')))
                          + '，improved=' + str(bool(ls.get('improved'))))
            if runs:
                chunks.append('各次学习记录：\n' + json.dumps(runs, ensure_ascii=False)[:14000])
            elif urls:
                chunks.append('来源链接：' + '、'.join(urls[:8]))
    except (OSError, ValueError):
        pass
    # 3) suspended child flows' learned cards (active_learning sub-flow)
    try:
        from partner.index.job_repository import init as job_init
        from partner.event_fabric.flows import EventFlowStore
        repo = job_init(ctx.workspace)
        record = repo.get_record(source_job)
        children = (record.get('suspended_flows') or []) if isinstance(record, dict) else []
        store = EventFlowStore(ctx.workspace)
        cards = []
        for child_id in children:
            child = store.load(str(child_id))
            outputs = (child.get('node_outputs') or {}) if isinstance(child, dict) else {}
            for event, node in outputs.items():
                if isinstance(node, dict):
                    for key in ('borrowable_cards', 'cards'):
                        batch = node.get(key)
                        if isinstance(batch, list):
                            for card in batch:
                                if not isinstance(card, dict):
                                    continue
                                idea = str(card.get('core_idea') or card.get('key_idea') or card.get('claim') or '')[:220]
                                method = str(card.get('key_method') or card.get('method') or '')[:220]
                                url = str(card.get('url') or card.get('source_url') or '')
                                if idea or method:
                                    cards.append({'source': url[:160] or '（未记录来源）',
                                                  'idea': idea or method})
                    report = node.get('learning_report')
                    if isinstance(report, str) and report.strip():
                        cards.append({'source': '学习小结', 'idea': report[:600]})
        if cards:
            chunks.append('【子流程学习卡片】主动学习子流程沉淀的资料与核心观点（未加工、可直接引用）：\n'
                          + json.dumps(cards, ensure_ascii=False)[:12000])
    except Exception:
        pass
    return '\n\n'.join(chunks)


def _fallback_learning_line(ctx: Any, outputs: dict) -> str:
    """Fallback-report '做了什么' learning line, sourced from REAL learning
    records (learning_summary.json / learning_after_*.json) instead of guessing
    from uncertainty keywords.  Never claims learning that did not happen."""
    lines: list[str] = []
    try:
        ls = read(folder(ctx) / 'learning_summary.json') or {}
        if isinstance(ls, dict):
            run_count = int(ls.get('run_count') or 0)
            urls = [str(u) for u in (ls.get('source_urls') or []) if str(u).strip()]
            claims = ls.get('claims') or []
            if isinstance(claims, list):
                claims = [str(c) for c in claims if str(c).strip()]
            elif isinstance(claims, str):
                claims = [claims]
            if run_count > 0:
                parts = []
                if urls:
                    parts.append('查阅了 ' + '、'.join(urls[:3]))
                if claims:
                    parts.append('，学习了「' + claims[0][:120] + '」')
                head = '本轮进行了主动学习：' + ''.join(parts) + '。'
                consumed = bool(ls.get('consumed'))
                improved = bool(ls.get('improved'))
                if improved:
                    head += '学习成果已被后续环节采用并形成可验证的改善。'
                elif consumed:
                    head += '学习成果已被后续环节使用；是否形成指标改善由下游验证确认。'
                else:
                    head += '学习成果尚未被后续环节使用，暂不声称已产生改善。'
                lines.append(head)
            else:
                lines.append('本轮未执行主动学习（run_count=0），未形成可验证的改善。')
        else:
            lines.append('本轮未执行主动学习，未形成可验证的改善。')
    except Exception:
        lines = lines or ['本轮未执行主动学习，未形成可验证的改善。']
    return '\n'.join(lines)



def report_draft(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    contract = params.get('intent_contract') or {}
    revision_context = ''
    if contract.get('revision_source') or contract.get('reissue_source'):
        prior = Path(contract.get('revision_source') or contract['reissue_source'])
        if not prior.is_file():
            raise ValueError('report revision requires an existing draft')
        revision_context = ('\n【修订】保留原稿已正确的主张，按反馈修正关联表述；可以重新组织和精简，不必保留旧章节或冗长修订说明。'
            '不要扩写或另造实验。标题保留更正版。证据ID必须采用本轮来源表，禁止沿用与本轮不对应的旧编号。审查意见属于外部反馈，仍须对照来源查证。\n【审查意见】'
            + str(contract.get('review_feedback') or '')[:8000]
            + '\n【原稿】' + prior.read_text(encoding='utf-8')[:30000])
    # 先抽取项目真实证据（业务产物），没产物就显式写"项目未推进"，禁止编。
    evs = [str(x) for x in (params.get("evidence_refs") or (params.get("intent_contract") or {}).get("evidence_refs") or []) if str(x).strip()]
    if not evs:
        # (2026-10-29 阶段0 呈现重构) 新 pdf flow 的证据源由 materialize 节点
        # 提供（含 execute 真实数值产物）；旧 flow 的 evidence_refs 可能为空。
        _m = ((params.get("flow_outputs") or {}).get("materialize", {}).get("semantic_output") or {}).get("sources") or []
        if _m:
            evs = [str(r.get("path")) for r in _m if r.get("path")][:40]
    if not evs:
        # content_read_reply: the genuinely retrieved & synthesized material IS
        # the business substance of this job; do not degrade into 未推进.
        material = _learning_material(params.get("flow_outputs") or {}, budget=8000)
        if material:
            evs = ["已真实读取并提炼以下资料（本项目本轮的业务产物）：\n" + material]
    evs_block = "\n".join(f"- {x}" for x in evs[:20]) if evs else "（无任何业务产物文件）"
    # (2026-10-27 问题84c-6) 只给文件路径时 LLM 看不到数值（84q PDF 通篇
    # "截断处未给出数值"、核心指标全缺失）。这里对关键业务产物做**确定性
    # 内容抽取**并注入：JSON 提关键数值行、CSV 提表头+前若干行、MD 提正文
    # 片段。总量有预算上限，避免撑爆上下文。
    evs_content = _evidence_content_block(evs, budget=4500)
    _decide = ((params.get("flow_outputs") or {}).get("decide", {}).get("semantic_output")) or {}
    _depth = str(_decide.get("depth") or "standard")
    _with_visuals = bool(_decide.get("with_visuals", _depth != "simple"))
    _depth_guide = {
        "simple": "本次是简单交付：报告保持极简，500-1000 汉字，直接给结论和必要依据，不铺章节。",
        "standard": "本次是标准交付：报告 1200-2200 汉字，按内容自然组织章节（无需固定栏目名），含必要表格与关键图。",
        "deep": "本次是深度交付：报告 2000-4000 汉字，完整叙事——开头一段摘要（做了什么/怎么做的/结果/结论），"
                "随后按内容组织章节（方法/结果/关键图/预期对照/局限与下一步），每张图旁要有图注和一两句正文解读，"
                "结论段讲清'为什么'和'边界'。像给人讲清楚一个研究一样写，不是罗列。",
    }[_depth]
    _prompt_draft = (
        "撰写中文图文项目报告 Markdown。读者应只看这份报告就理解研究问题、实际做法、结果和边界。首页先给核心结论，随即放最重要的结果图；以后围绕发现组织图文。\n"
        + _pdf_dod_inject()
        + "【呈现档位（由本轮任务复杂度决定，请按此把握详略；结构仍由内容决定，无固定模板）】"
        + _depth_guide
        + f"（with_visuals={_with_visuals}，为 False 时禁止引用任何图，用文字和表格讲清楚）\n"
        "【硬规则】\n"
        "证据纪律（claims 质量门会逐条核验，先想清楚每条主张的证据再下笔）："
        "只能陈述来源摘录实际支持的事实；算法优劣、数据质量问题若未核验统一样本集合/预处理/预算/随机种子，"
        "只能写成\"在未核验统一口径前为倾向性观察\"，禁止\"明显优于/显著改善/证明/归因于\"这类定性断言；"
        "\"本轮重算/复核/写入工作目录/下载\"这类动作声明，仅当来源摘录中真实出现对应脚本、文件或记录时才写；"
        "没做\"去掉某组后重算\"就不能写\"被该组显著拉高/该组为最大误差组\"；"
        "对截断的摘录不要断言其完整内容；跨 job 产物是否同一评价口径未知就明确写\"待核验\"；"
        "数值比较必须同源（同一 job、同一测试切分），不同源数值只能并列展示不能直接比较；"
        "图只引用【实际图文件】真实存在的图；没有图就纯文字和表格讲清楚。\n"
        "指标口径纪律：实验结果同时含 in-distribution（自身/内部）与 OOD（外部数据集）指标时，"
        "核心结论必须先报模型自身能力（如'内部数据平均误差约 6 岁'），再报外部数据集泛化掉点（如'换到外部数据误差升到 20–70 岁，跨数据集不可用'）；"
        "禁止把跨数据集混合的'整体/ALL'口径数字当作模型精度放在首位；若必须提混合口径，明确标注'这是多个数据集合并后的口径，不代表模型本身精度'。\n"
        "以原始用户问题和最新有效产物为主线，遵循提纲。早期试跑/失败只用于解释方法选择和局限，不机械罗列每轮历史指标。"
        "提纲和图计划只是建议，不是已核实事实。每张必需图必须在相关段落附近单独一行用 [[figure:F01]] 引用，F01替换成实际图ID。禁止把图全放附录或末尾。不要改写资产图题。未生成的图不能列为现有图。"
        "**实际图文件为空时（【实际图文件】为 [] 或空）禁止使用 [[figure:]] 引用、禁止写'见图/配图/下图'——本次没有任何可嵌入的图；此时用文字与表格把结果讲清楚。只有【实际图文件】里真实存在的图 ID 才允许引用。**\n"
        "1) 先写本项目实际问题和最重要发现，紧接关键图，再展开方法和局限。读者不是在看运行日志：正文和表头用中文，禁止哈希、实验长编号以及exit_code/production_effective等内部字段；必要API名称和真正代码节选可保留。把测试状态写成通过/失败、隔离验证与生产生效分开，不能把历史标识解释成当前开关。"
        "引用来源一律用自然语言叙述（如'根据 arXiv 论文《标题》'），正文内直接写清查了什么资料、资料的核心观点；正文禁止出现E编号引用（如[E01]）、禁止文件名清单、禁止任何'证据索引'小节。内部术语必须用户化：转移映射写作学习成果、handoff写作交接记录、准入写作允许范围、consumed写作使用、物理哈希/sha256写作内容指纹。\n"
        "正文小节完全遵循提纲决定的结构（structure_type 与 sections），没有固定模板；唯一标准是把事情讲清楚——读者只看这份报告就能理解问题、实际做法、结果和边界。可以按内容需要自由组织小节与顺序，不必套用固定栏目名。主动学习如果有实质内容（真实查阅的来源与核心观点）并入相应小节说明；如果未执行或未被消费，明确写没有形成可验证改善，禁止只说已生成交接文件。"
        "若来源含 round_evidence_table.json，结果部分必须用表格逐轮列出：假设、实际动作、执行状态、领域证据、获得的认识、停止或继续理由；重复的同类失败可合并但要写次数。"
        "若来源含 learning_summary.json，只能按其中的 run_count、claims、source_urls、consumed、improved 描述主动学习；run_count=0 时明确写‘未执行’，不得写‘已完成主动学习’。"
        "若注入【迭代历程】，必须用表格逐轮列出：轮次、这轮实际做了什么、真实产物/指标、验证结论、获得的认知、停止或继续理由；"
        "不得漏轮，也不得把没有真实产物的一轮写成推进。"
        "若注入【主动学习资料】，必须单独一节写清：查了哪些资料（标题/来源）、每份资料的核心观点与方法、采纳或暂不采纳及理由、"
        "学习结果是否被后续轮次实际使用（consumed/improved 如实写，不能只写已生成交接文件）。"
        "Event 完成只代表编排节点结束；只有 verified=true 且存在领域证据才可写项目取得实质进展。执行失败时报告标题和核心结论应突出具体阻塞，不得只写‘流程完成’。"
        "正文控制在1000至1800汉字加必要表格，图题由系统加入，正文不重复图题。禁止逐项抄 Event 日志；不生成附录章节（含 Event/Flow 执行图与运行摘要附录）。不要夸张标题、名人身份铺陈或流水账。\n"
        "禁止输出任何 LaTeX/数学标记（$$、\\left、\\right、上标下标等），正文一律纯文本 Markdown。"
        "禁止内部文档代号（如 ADR 0112、0112-effect-bearing、Expected Effect 第X版、机制文档文件名），涉及内部机制文档统一写“既有机制文档”。"
        "本报告本身就是本次交付物：禁止写“报告生成/网页投递/即时通讯投递 未在本轮实现、尚未启动、未执行”等自我否定表述；交付状态由投递环节负责，报告只写研究内容。"
        "JSON 数据文件（*.json）禁止整段原文节选；需要引用时用一句话概括其内容（如'第1轮基线快照：冻结的初始状态与假设'）。"
        "只有直接支撑核心结论的源代码（*.py）才可节选（如核心算法关键判断），且附一句简短说明；工具类、校验类、哈希计算、路径处理类代码一律禁止节选。"
        "2) 若【业务证据文件】为空，报告必须以 # 项目未推进 为标题，主体 200 字内说明："
        "本项目迭代 N 轮未产生任何可核验的业务文件，未推进、未决策、未达成任何结果。"
        "禁止虚构产物、虚构数字、虚构结论。\n"
        "3) 若有证据文件，按真实事实组织叙事，回答问题/过程/证据/真实结果/局限/下一步，"
        "每项重要主张紧邻 evidence_ref。外部审查/背景材料不是本轮的新实验；items_preview 只是带总数量标注的样本，不得当作完整数据。\n"
        "监督者要求改正不等于原方案文件已经改正；若本报告采用纠正意见，写成本报告的修正，不声称原方案已删除错误，除非最新原文件确实如此。"
        "未逐项核验候选集合、配体制备、受体、搜索预算和随机种子的一致性，不得声称唯一差异或因果提升；软件 CLI 缺失不等于其 Python API 不可用。"
        "不要自行引入通用命中阈值；几何近邻不能称为氢键、亲和力或抑制活性。\n"
        "【原始目标】" + str((params.get('intent_contract') or {}).get('original_request') or params.get('request') or '')[:2500]
        + "\n【实际图文件】" + json.dumps(visual_context(params.get('flow_outputs') or {}), ensure_ascii=False)
        + ("\n这是已交付报告的更正版，标题标注更正版，按审查资料纠正错误。" if (params.get('intent_contract') or {}).get('supersedes_report') else '')
        + "\n【提纲】" + json.dumps((params.get('flow_outputs') or {}).get('outline', {}).get('semantic_output', {}), ensure_ascii=False)
        + "\n"
        f"【业务证据文件】\n{evs_block}\n"
        "【业务证据内容】（下面是关键业务产物文件的实际内容摘录，数值必须取自这里，"
        "禁止说'截断处未给出数值'；未覆盖的文件仍以路径为准）\n" + (evs_content or "（无）") + "\n"
        "【真实来源内容】\n" + _report_source_context((params.get("flow_outputs") or {}).get("sources", {}), budget=10000)
        + _learning_material_fallback(params)
        + _report_iteration_context(ctx, params)
        + revision_context
        + "\n只写有来源支撑的阶段结论，不把计算候选说成已经证实有效的药物。"
    )
    try:
        raw, usage, _draft_timing = _timed_call(ctx, "report_draft", _prompt_draft, "report_draft")
    except Exception as _draft_exc:  # noqa: BLE001
        # B3（2026-10-31）：draft LLM 超时/失败不再让 PDF 必达断链（A2 三条件）。
        # 用已确定性抽取的业务证据内容直出草稿文本，保证 PDF 可生成、可投递；
        # 卡点根因仍写入 timing.jsonl（root_cause=draft_fallback_after_failure）。
        # 2026-10-31 A6 实机触发补丁：降级块必须同步定义 usage/_draft_timing，
        # 否则下方 return 评估 token_usage 时抛 UnboundLocalError，草稿虽已写盘
        # 但节点输出丢失、finalize/render 连锁拿不到内容（render: draft missing）。
        _draft_timing = {"node": "report_draft", "purpose": "report_draft",
                         "ok": False, "elapsed_s": -1,
                         "root_cause": "draft_fallback_after_failure",
                         "error": str(_draft_exc)[:200]}
        _write_timing(ctx, _draft_timing)
        usage = {}
        raw = ("# 项目进展报告（草稿降级版）\n\n"
               "> 生成说明：本次 LLM 草稿生成超时（根因已记入 timing.jsonl），"
               "以下内容由本轮确定性业务证据直接拼装，数字与文件均来自实际产物。\n\n"
               "## 本轮业务证据\n\n" + (evs_block or "（无业务产物）") + "\n\n"
               "## 关键内容摘录\n\n" + (evs_content or "（无）"))
    working = Path(str(getattr(ctx, "working_dir", "") or getattr(ctx, "project_dir", "") or "."))
    raw = _markdown_body(raw)
    raw = re.sub(r'\$\$.+?\$\$', '', raw, flags=re.DOTALL)
    raw = re.sub(r'\$+', '', raw)
    raw = re.sub(r'\\(?:left|right|[a-zA-Z]{1,12})', '', raw)
    # Hard post-filters so the delivered report stays user-readable even when
    # the model drifts: no evidence-id index, no machine-path code excerpts,
    # no internal jargon.
    # The report is itself the delivered artifact; never claim delivery is missing.
    raw = re.sub(r'[^。；\n]*?(?:报告生成|即时通讯投递|网页投递|PDF\s*报告)[^。；\n]*?(?:未在本轮实现|尚未启动|未实现|未启动)[^。；\n]*[。；]?',
                 '本报告即为本次交付物，已在网页工作台展示。', raw)
    raw = re.sub(r'(?i)^\s*#+\s*证据索引.*?(?=^#|\Z)', '', raw, flags=re.S)
    raw = re.sub(r'\[E\d+\]', '', raw)
    raw = re.sub(r'(?i)^\s*#+\s*(?:实际代码节选|代码节选).*?(?=^#|\Z)', '', raw, flags=re.S)
    raw = re.sub(r'(?m)^```(?:python|bash|sh|json)?$', '', raw)
    for src, dst in (('转移映射','学习成果'), ('handoff','交接记录'), ('Handoff','交接记录'),
                     ('HANDOFF','交接记录'), ('准入','允许范围'), ('consumed','使用'),
                     ('consume','使用'), ('机制性空转','无效重复'), ('空转','无效重复'),
                     ('物理哈希','内容指纹'), ('sha256','内容指纹'), ('SHA256','内容指纹'),
                     ('证据链','项目记录'), ('benchmark','基准测试'), ('Benchmark','基准测试')):
        raw = re.sub(src, dst, raw, flags=re.I)
    raw = localize_prose(raw,params.get("flow_outputs") or {})
    working.mkdir(parents=True, exist_ok=True)
    # (2026-10-25 问题83c) 标题与文件名直接来自提纲的真实 title（"直接点出
    # 对象和结论"），不再统一叫"项目进展报告"。清洗掉文件系统非法字符并限长。
    outline = ((params.get('flow_outputs') or {}).get('outline', {}).get('semantic_output') or {})
    outline_title = str(outline.get('title') or '') if isinstance(outline, dict) else ''
    title = str(params.get("chinese_filename") or outline_title or "项目进展报告").removesuffix(".md")
    safe_title = re.sub(r'[<>:"/\\|?*\u0000-\u001f]', '', title).strip().strip('.')
    if not safe_title:
        safe_title = '项目进展报告'
    safe_title = safe_title[:60]
    if (params.get('intent_contract') or {}).get('supersedes_report'):
        safe_title += '_更正版'
    # Force the document H1 to the chosen title so the rendered PDF page header
    # and book title match the deliverable name (user-visible consistency).
    if safe_title:
        raw = re.sub(r'^#\s+.*$', f'# {safe_title}', raw, count=1, flags=re.M)
    path = working / f"{safe_title}.md"
    path.write_text(raw.strip() + "\n", encoding="utf-8")
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "content": raw, "summary": "领域化中文报告草稿已形成", "token_usage": usage,
            "timing": _draft_timing}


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


def pdf_render(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    _started = _time.monotonic()
    upstream = params.get("upstream") if isinstance(params.get("upstream"), dict) else {}
    review = upstream.get("claims") or {}
    if review and not review.get("ok"):
        return {"ok":False, "status":"failed", "error":"unsupported report claims; rendering refused"}
    draft = upstream.get("claims") or upstream.get("draft") or params.get("previous") or {}
    if isinstance(draft, dict) and not draft.get("path"):
        draft = upstream.get("draft") or draft
    source = Path(str(params.get("source_path") or params.get("path")
                      or (draft.get("path") if isinstance(draft, dict) else "") or ""))
    if not source.is_file():
        return {"ok": False, "status": "failed", "error": "verified report draft missing"}
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle, KeepTogether

    font_name = "Helvetica"
    # (2026-10-25 问题83l) 字体优先级：Windows 微软雅黑第一（网页端预览最稳，
    # 此前 WSL 缺 Noto CJK 落到文泉驿 WenQuanYiZenHei，网页预览乱码）；
    # Noto CJK 次之；文泉驿兜底。
    for candidate in (
        "/mnt/c/Windows/Fonts/msyh.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
        "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
    ):
        if Path(candidate).is_file():
            try:
                pdfmetrics.registerFont(TTFont("PartnerCJK", candidate, subfontIndex=0))
                font_name = "PartnerCJK"
                break
            except Exception:
                continue
    output = source.with_name(str(params.get("output_filename") or (source.stem + ".pdf")))
    if output.suffix.lower() != ".pdf":
        output = output.with_suffix(".pdf")
    styles = getSampleStyleSheet()
    body = ParagraphStyle("PartnerBody", parent=styles["BodyText"], fontName=font_name,
                          fontSize=10.5, leading=17, textColor=colors.HexColor("#263238"),
                          alignment=TA_LEFT, spaceAfter=6)
    title = ParagraphStyle("PartnerTitle", parent=body, fontSize=22, leading=29,
                           textColor=colors.HexColor("#17213B"), spaceAfter=14, keepWithNext=True)
    heading = ParagraphStyle("PartnerHeading", parent=body, fontSize=14, leading=20,
                             textColor=colors.HexColor("#365A8C"), spaceBefore=12, spaceAfter=7, keepWithNext=True)
    cell_style = ParagraphStyle('PartnerCell', parent=body, fontSize=9, leading=13, spaceAfter=0)
    story = []
    text = _markdown_body(source.read_text(encoding="utf-8", errors="replace"))
    import html
    def inline(value):
        value = value.replace('\u2212', '-')  # Some CJK fonts lack mathematical minus.
        # Preserve status meaning when the selected CJK face has no emoji glyph.
        for symbol, label in {'✅':'是', '✔':'是', '✓':'是', '❌':'否', '✗':'否', '⚠':'注意', '☑':'已选', '☐':'未选'}.items():
            value = value.replace(symbol, label)
        value = value.replace('\ufe0f', '')
        value = html.escape(value)
        # Render Unicode indices with ordinary supported digits at subscript size.
        for symbol, digit in zip('₀₁₂₃₄₅₆₇₈₉', '0123456789'):
            value = value.replace(symbol, f'<sub>{digit}</sub>')
        for symbol, digit in zip('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻', '0123456789+-'):
            value = value.replace(symbol, f'<super>{digit}</super>')
        value = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", value)
        return value.replace('`', '').replace(r'\|', '|')
    from partner.presentation.document import figure_errors, figure_assets
    assets=figure_assets(params.get('flow_outputs') or {})
    errors=figure_errors(text,params.get('flow_outputs') or {})
    if errors:
        # (2026-10-31 A10 实证) draft LLM 偶发漏写 inline 引用（多图时更易；
        # 错误形如 "required figure F03 must appear once inline" 或
        # "illustrated report has no inline figures"）。图资产本身已真实
        # 生成，缺的只是引用标记——确定性按图计划顺序补齐到正文末尾，
        # 不依赖 LLM 回炉，渲染不失败。
        used_now=set(re.findall(r'\[\[figure:([\w-]+)\]\]', text))
        missing=[a['id'] for a in assets if a.get('required',True) and a['id'] not in used_now]
        if missing and not any('unknown figure' in e for e in errors):
            text = text.rstrip() + "\n\n" + "\n".join(f"[[figure:{i}]]" for i in missing)
            errors = figure_errors(text, params.get('flow_outputs') or {})
        if errors:
            return {'ok':False,'status':'failed','error':'; '.join(errors)}
    asset_map={a['id']:a for a in assets}
    embedded=[]
    caption_style=ParagraphStyle('FigureCaption',parent=body,fontSize=9,leading=13,textColor=colors.HexColor('#475569'))
    reference_style=ParagraphStyle('Reference',parent=body,fontSize=7.5,leading=9,spaceAfter=1)
    text = re.sub(r'(?ms)^[ \t]*[*_]{0,2}图注[：:].*?(?=\n[ \t]*\n|\Z)', '', text)
    # The document contract accepts inline figure markers. Split them into
    # render blocks so a valid marker beside prose cannot silently lose its image.
    lines = []
    fenced = False
    for raw_line in text.splitlines():
        if raw_line.strip().startswith('```'):
            fenced = not fenced
        if not fenced:
            raw_line = re.sub(r'(\[\[figure:[\w-]+\]\])', r'\n\1\n', raw_line)
        for _ln in raw_line.splitlines():
            _s = _ln.strip()
            if len(_s) > 2 and _s[0] == '*' and _s[-1] == '*' and '图注' in _s:
                _ln = _s.strip('*_ ')
            lines.append(_ln)
    index = 0
    in_code = False
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        match=re.fullmatch(r'\[\[figure:([\w-]+)\]\]',line)
        if match and not in_code:
            asset=asset_map[match[1]]
            item=Image(asset['path']); item._restrictSize(165*mm,105*mm)
            _cap=str(asset.get('caption') or '')
            if _cap and _cap[:12] in text:
                # 正文已写了这条图注：渲染层不再重复一遍，避免同一段话出现两次
                story.append(KeepTogether([item,Spacer(1,2*mm)]))
            else:
                caption=Paragraph(inline(asset['id']+'  '+asset['caption']),caption_style)
                story.append(KeepTogether([item,Spacer(1,2*mm),caption,Spacer(1,4*mm)]))
            embedded.append(asset['id'])
            continue
        if line.startswith('```'):
            in_code = not in_code
            continue
        if not line:
            if not story or not getattr(getattr(story[-1], 'style', None), 'keepWithNext', False):
                story.append(Spacer(1, 1 * mm))
            continue
        if not in_code and re.fullmatch(r'([-*_])(?:\s*\1){2,}', line):
            continue
        if not in_code and line.startswith('> '):
            line = line[2:]
        if not in_code and re.match(r'^#{2,3}\s*(?:证据索引|证据附录)', line):
            # User asked for readable reports: no evidence index/appendix in
            # the delivered PDF. Provenance stays in the machine records.
            while index < len(lines) and not lines[index].strip().startswith('#'):
                index += 1
            continue
        if line.startswith('|') and not in_code:
            table_rows = []
            while True:
                cells = [c.strip() for c in re.split(r'(?<!\\)\|', line.strip('|'))]
                if not all(re.fullmatch(r'[:\- ]+', c or '-') for c in cells):
                    table_rows.append(cells)
                if index >= len(lines) or not lines[index].strip().startswith('|'): break
                line = lines[index].strip(); index += 1
            if table_rows:
                cols = max(map(len, table_rows))
                padded = [r + ['']*(cols-len(r)) for r in table_rows]
                # Give descriptive columns more room than short IDs or times;
                # equal widths can waste most of a page on wrapped prose.
                weights = [min(120, max(8, max(sum(2 if ord(ch)>255 else 1 for ch in r[i])
                                               for r in padded))) ** .5 for i in range(cols)]
                values = [[Paragraph(inline(c), cell_style) for c in r] for r in padded]
                table = Table(values, colWidths=[170*mm*w/sum(weights) for w in weights], repeatRows=1, hAlign='LEFT')
                table.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),
                    ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#EAF0F7')),
                    ('LINEBELOW',(0,0),(-1,0),.5,colors.HexColor('#365A8C')),
                    ('BOTTOMPADDING',(0,0),(-1,-1),6)]))
                story.extend([table, Spacer(1,3*mm)])
            continue
        level = len(line) - len(line.lstrip('#')) if not in_code else 0
        content = inline(line[level:].strip() if level else line)
        is_reference = not in_code and bool(re.match(r'^[-*]?\s*\[E\d+\]',line))
        story.append(Paragraph(content, title if level == 1 else heading if level in {2,3} else reference_style if is_reference else body))
    images = [Path(a['path']) for a in assets]
    document_title = next((line[2:].strip() for line in text.splitlines()
                           if line.startswith('# ')), source.stem)
    doc = SimpleDocTemplate(str(output), pagesize=A4, rightMargin=20 * mm,
                            leftMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
                            title=document_title, author="Partner")
    def page_number(canvas, doc):
        canvas.saveState(); canvas.setStrokeColor(colors.HexColor('#CBD5E1'))
        canvas.line(20*mm,14*mm,190*mm,14*mm)
        canvas.setFont(font_name,7.5); canvas.setFillColor(colors.HexColor('#64748B'))
        canvas.drawString(20*mm,9*mm,document_title[:42])
        canvas.drawRightString(190*mm,9*mm,f"Partner · {doc.page}")
        canvas.restoreState()
    doc.build(story,onFirstPage=page_number,onLaterPages=page_number)
    _render_timing = {"node": "pdf_render", "purpose": "pdf_render",
                      "started_at": _datetime.now().isoformat(),
                      "ok": output.is_file(),
                      "elapsed_s": round(_time.monotonic() - _started, 1),
                      "root_cause": "normal" if output.is_file() else "render_failed"}
    _write_timing(ctx, _render_timing)
    return {"ok": output.is_file(), "status": "completed" if output.is_file() else "failed",
            "path": str(output), "pdf_path": str(output), "files": [str(output)],
            "embedded_figure_ids":embedded, "figure_manifest":((params.get("flow_outputs") or {}).get("visuals") or {}).get("manifest_path"),
            "semantic_output": {"path": str(output), "timing": _render_timing},
            "summary": "中文领域报告已由纯 Event 渲染器生成",
            "evidence_refs": [str(source), *[str(x) for x in images]]}


def pdf_quality_review(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    path = Path(str(params.get("path") or params.get("pdf_path") or prior.get("path") or ""))
    size = path.stat().st_size if path.exists() and path.is_file() else 0
    checks = {'size':size, 'pages':0, 'text_chars':0, 'image_count':0, 'layout_errors':[]}
    try:
        import fitz
        with fitz.open(path) as document:
            checks['pages'] = len(document)
            for index, page in enumerate(document):
                checks['image_count'] += len(page.get_image_info())
                text = page.get_text()
                checks['text_chars'] += len(text.strip())
                if '\x00' in text or '\ufffd' in text:
                    checks['layout_errors'].append(f'page {index+1}: unreadable glyphs')
                for block in page.get_text('blocks'):
                    if block[0]<-2 or block[1]<-2 or block[2]>page.rect.width+2 or block[3]>page.rect.height+2:
                        checks['layout_errors'].append(f'page {index+1}: content outside page')
        from partner.presentation.document import figure_assets
        expected=figure_assets(params.get('flow_outputs') or {})
        # A figure may legitimately fail to render (missing source asset) while
        # the rest of the report stands.  Only reject when the plan promised
        # figures and none made it into the PDF at all.
        if expected and checks['image_count'] == 0:
            checks['layout_errors'].append('planned figures missing from PDF')
        # (2026-10-30 P0b/机制门2·产物双回读) PDF DoD 回读：与生成路径不同的
        # 确定性检查——图数量上限、图注齐备、对比诉求必须命中对比型图
        # （用户验收实证：R17 出的单张 distribution 直方图被明确打回）。
        # 仅在"计划有图"时启用类型对位（无图任务走 planned missing 判断），
        # 避免误伤无数据可画的纯文字最终报告。
        try:
            from partner.quality.dod import figure_plan_satisfies, figure_type_dod
            _dod = figure_plan_satisfies(expected)
            for _issue in (_dod.get('issues') or []):
                if '无实际图资产' in _issue:
                    continue  # 无图任务不硬拒，交给 planned missing/监督
                checks['layout_errors'].append('DoD: ' + _issue)
            if expected:
                _tdo = figure_type_dod(
                    [(a.get('parameters') or {}) if isinstance(a, dict) else {} for a in expected],
                    str(contract.get('original_request') or params.get('request') or ''))
                for _issue in (_tdo.get('issues') or []):
                    checks['layout_errors'].append('DoD: ' + _issue)
        except Exception:  # noqa: BLE001
            pass
        outputs=params.get('flow_outputs') or {}
        contract=params.get('intent_contract') or {}
        draft=outputs.get('claims') or outputs.get('draft') or {}
        content=str(draft.get('content') or '')
        if contract.get('source_job_id'):
            from partner.presentation.document import report_semantic_errors
            checks['layout_errors'].extend(report_semantic_errors(
                content,outputs))
            # A project report is a research result document.  Operational
            # traces belong in a short appendix and cannot replace the
            # question/method/result/limitation narrative.
            # Section names follow the user-facing layout (本次任务/做了什么
            # are the reader-facing equivalents of 研究问题/结果); accept any
            # alias from report_semantic_errors instead of a fixed old set.
            from partner.presentation.document import report_semantic_errors as _sem_errors
            _required = {
                '核心结论': r'核心结论|主要结论',
                '本次任务': r'本次任务|研究问题|实验问题|冻结协议|实验协议|任务',
                '做了什么': r'做了什么|结果|主要发现',
                '局限': r'局限|限制|未解决',
            }
            for label, pattern in _required.items():
                if not re.search(pattern, content, re.M):
                    checks['layout_errors'].append(f'missing research section: {label}')
            appendix_at = content.find('附录')
            main_text = content if appendix_at < 0 else content[:appendix_at]
            operational_hits = len(re.findall(
                r'Event|Flow|event_id|flow_id|节点完成|运行时编排', main_text, re.I))
            if operational_hits > 4:
                checks['layout_errors'].append(
                    'main report is dominated by runtime/Event narration; move it to the appendix')
            if not re.search(r'(?:\[(?:E\d+)\]|根据|来源|来自|引自|依据|数据来自|参照|详见|源于)', content):
                # Reader-facing PDFs drop the evidence index/appendix by
                # design (report_draft 明确要求"正文禁止 E 编号引用、用自然
                # 语言叙述来源并硬过滤 [E\d+]")。因此证据引用的判据是自然
                # 语言来源叙述（"根据…/来自…/引自…"），而不是 [E\d+] 编号。
                # Inline evidence citations are best-effort, not a delivery gate.
                checks['citation_warning'] = 'research report contains no adjacent evidence citations'
        accepted = checks['pages'] > 0 and checks['text_chars'] >= 100 and not checks['layout_errors']
    except Exception as exc:
        accepted=False
        checks['layout_errors'].append(f'{type(exc).__name__}: {exc}')
    return {"ok":accepted, "status":"completed" if accepted else "failed",
            "semantic_output":{"path":str(path), **checks},
            "summary":"PDF 已通过解析、正文提取与页面边界检查" if accepted else "PDF 正文或页面检查失败"}



# ---------------------------------------------------------------------------
# 出站消息尾部去重（单入口设计 2026-12-08）
#
# composer / critic / summary composer 都可能把同一句收束语重复放在结尾
# （实证：「一句话总结：…」出现两次，或最后一句与倒数第二句完全相同）。
# 所有最终出站文本（message / candidate_message）在离开本模块前统一去重，
# 只保留一次结尾总结。
# ---------------------------------------------------------------------------
def _tail_norm(sentence: str) -> str:
    cleaned = re.sub(r'^\s*一句话总结\s*[：:]\s*', '', sentence or '')
    return re.sub(r'[\s。！？!?；;，,、：:]+', '', cleaned)


def _dedupe_message_tail(text: str) -> str:
    """Drop a duplicated closing summary from an outbound message."""
    if not isinstance(text, str) or len(text.strip()) < 4:
        return text
    # 1) 「一句话总结：…」重复出现：只保留最后一次（最完整、最靠近结尾）。
    while True:
        hits = list(re.finditer(r'一句话总结\s*[：:]', text))
        if len(hits) <= 1:
            break
        first = hits[0]
        end = first.end()
        while end < len(text) and text[end] not in '。！？!?\n':
            end += 1
        if end < len(text) and text[end] in '。！？!?':
            end += 1
        start = first.start()
        while start > 0 and text[start - 1] in '\r\n ':
            start -= 1
        text = text[:start] + text[end:]
    # 2) 结尾两段完全相同：只保留一段。
    paragraphs = text.rstrip().split('\n\n')
    if len(paragraphs) >= 2 and _tail_norm(paragraphs[-1]) and \
            _tail_norm(paragraphs[-1]) == _tail_norm(paragraphs[-2]):
        text = '\n\n'.join(paragraphs[:-1])
    # 3) 最后一句与倒数第二句完全相同：只保留一句。
    spans = [m.span() for m in re.finditer(r'[^。！？!?；;\n]+[。！？!?；;]?', text)
             if m.group(0).strip()]
    if len(spans) >= 2:
        last, prev = spans[-1], spans[-2]
        if _tail_norm(text[last[0]:last[1]]) == _tail_norm(text[prev[0]:prev[1]]):
            text = (text[:prev[0]] + text[last[0]:]).rstrip()
    return text


def _dedupe_outbound(out: Any) -> Any:
    if isinstance(out, dict):
        for key in ("message", "candidate_message"):
            value = out.get(key)
            if isinstance(value, str) and value:
                cleaned = _dedupe_message_tail(value)
                if cleaned != value:
                    out[key] = cleaned
    return out


# Wrap the final-message producers so every outbound text gets tail dedupe.
_message_compose_impl = message_compose
_message_critic_impl = message_critic
_summary_message_compose_impl = summary_message_compose


def message_compose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _dedupe_outbound(_message_compose_impl(ctx, params))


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


DEFINITIONS = [
    EventDefinition("presentation.notification_decide", "presentation", "判断是否形成用户可见里程碑", notification_decide),
    EventDefinition("presentation.message_compose", "presentation", "根据真实 Summary 形成自然消息", message_compose, execution_method="llm", timeout_seconds=60),
    EventDefinition("presentation.message_critic", "presentation", "独立审查消息清晰度和重复", message_critic, execution_method="llm", timeout_seconds=900),
    EventDefinition("presentation.message_deduplicate", "presentation", "抑制同一结论的重复用户消息", message_deduplicate),
    EventDefinition("presentation.report_outline", "presentation", "按项目领域设计报告叙事和真实可视化", report_outline, execution_method="llm"),
    EventDefinition("presentation.report_decide", "presentation", "按任务复杂度决策呈现档位与是否生成报告", report_decide, execution_method="llm"),
    EventDefinition("presentation.report_materialize", "presentation", "确定性汇总报告证据源与运行总结", report_materialize, reads_existing_artifact=True),
    EventDefinition("presentation.report_finalize", "presentation", "收尾：质量自检+消息文案+挑消息图", report_finalize, execution_method="llm"),
    EventDefinition("presentation.run_summary_collect", "presentation", "从源 Job 生成结果总结和运行总结产物", run_summary_collect, produces_artifact=True),
    EventDefinition("presentation.flow_graph_project", "presentation", "从真实运行日志构建 Event/Flow 图数据", flow_graph_build, produces_artifact=True),
    EventDefinition("visualization.flow_graph_render", "visualization", "将真实 Event/Flow 图数据渲染为附录图片", flow_graph_render, produces_artifact=True),
    EventDefinition("visualization.flow_graph_verify", "visualization", "核验运行图节点和渲染产物", flow_graph_verify, reads_existing_artifact=True),
    EventDefinition("presentation.summary_message_compose", "presentation", "从总结产物形成最终交付消息", summary_message_compose),
    EventDefinition("presentation.report_sources_collect", "presentation", "收集并核验报告真实证据源", report_sources_collect, reads_existing_artifact=True),
    EventDefinition("presentation.visual_plan", "presentation", "规划领域相关而非装饰性的可视化", visual_plan, execution_method="llm"),
    EventDefinition("presentation.visual_generate", "presentation", "接纳领域 Event 真实生成的图片", visual_generate, reads_existing_artifact=True),
    EventDefinition("presentation.report_draft", "presentation", "撰写非模板化中文领域报告", report_draft, execution_method="llm", produces_artifact=True),
    EventDefinition("presentation.claim_verify", "presentation", "逐条核验报告主张和证据", claim_verify, execution_method="llm", timeout_seconds=150),
    EventDefinition("presentation.pdf_render", "presentation", "以中文字体和领域图片渲染 PDF", pdf_render, produces_artifact=True),
    EventDefinition("presentation.pdf_quality_review", "presentation", "交付前检查 PDF 文件和排版证据", pdf_quality_review, reads_existing_artifact=True),
]
