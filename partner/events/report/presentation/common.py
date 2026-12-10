"""common — presentation layer (split 2026-12-10)."""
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


def _markdown_body(text):
    text = str(text).strip()
    wrapped = re.fullmatch(r'```(?:markdown|md)?\s*\n(.*)\n```', text, flags=re.DOTALL)
    return wrapped.group(1).strip() if wrapped else text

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

def _flatten_report_items(items):
    # missing_data/errors 合并去重前规范化：LLM 可能输出 dict/list 元素，
    # dict.fromkeys 要求 hashable（2026-11-04 visual_plan TypeError 修复）。
    out = []
    for x in items or []:
        out.append(str(x) if isinstance(x, (dict, list)) else x)
    return out

