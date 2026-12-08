"""Pre-iteration reflection event (one-shot merged).

Runs at the START of every PROJECT_ITERATION round (before hypothesis
propose). Reads INSTANCE history of:
  - recent PROJECT_ITERATION rounds
  - prior self-evolution modifications
  - message_critic rejections / claim_verify failures

Produces an `improvement_focus` string that gets injected into the
hypothesis_propose prompt so the LLM enters the round with explicit
guidance about what went wrong last time.

(2026-10-24 问题62) observe -> counter_read -> synthesize 原为 3 次串行
LLM 调用（实测 pre_iteration_reflect 10分40秒，3 次过 gate + 推理累积）。
合并为 1 次 LLM 调用：一次产出事实+漏洞+综合判定，emit 保持纯簿记
（无 LLM）。目标 3-4 分钟内完成本节点。
"""
from __future__ import annotations

import json
import time
from typing import Any

from partner.event_fabric.catalog import EventDefinition
from partner.events.cross_cutting import (
    aspect_emit,
    _load_history, _output, _workspace,
)
from partner.events._llm import call_model, json_object
def _improvement_focus_from_synth(synth_sem: dict[str, Any]) -> str:
    """Extract a short, plain-language hint from synthesize's candidates.

    If synthesize said decision=no_op or gave no candidates, return an
    empty string (hypothesis_propose will fall back to no hint).
    """
    decision = str(synth_sem.get("decision") or "")
    if decision != "candidate":
        return ""
    candidates = synth_sem.get("candidates") or []
    if not candidates:
        return ""
    primary = candidates[0] if isinstance(candidates[0], dict) else {}
    focus = str(primary.get("causal_hypothesis") or "").strip()
    if not focus:
        return ""
    return focus[:280]


def pre_iteration_reflect(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """One-shot observe+counter+synthesize, then pure-bookkeeping emit."""
    pipeline_params = dict(params)
    pipeline_params["aspect"] = "pre_iteration"
    if "round_id" not in pipeline_params:
        pipeline_params["round_id"] = f"pre-{int(time.time())}-{params.get('job_id', '')}"

    aspect = "pre_iteration"
    current = (pipeline_params.get("current_round")
               or _output(pipeline_params, "reflect")
               or pipeline_params.get("flow_outputs") or {})
    history = _load_history(_workspace(ctx), aspect, limit=8)
    payload = {
        "aspect": aspect,
        "current_round_summary": current.get("summary") or current.get("semantic_output") or {},
        "round_summaries_count": len(history["round_summaries"]),
        "recent_rounds": history["round_summaries"][:5],
        "self_evolution_history_count": len(history["evolution_events"]),
        "self_evolution_history": history["evolution_events"][:5],
        "open_issues": history["issue_open"],
        "precedents": history.get("precedents", ""),
        "no_op_streak": pipeline_params.get("no_op_streak", 0),
    }
    raw, usage = call_model(ctx, purpose="aspect_pre_iteration_combined", prompt=(
        "你是 Partner 自进化 pre_iteration 综合判定 Event（observe+counter+synthesize 一次完成）。"
        "aspect=" + aspect + "。\n"
        "【输入说明】current_round 是本轮真实事实（只列事实不评估）；"
        "recent_rounds 是同一 instance 最近 N 轮 summary；"
        "self_evolution_history 是已记录的自进化修改；"
        "precedents 是已知修复案例库（INSTANCE 症状匹配时复用 fix_shape 模板）；"
        "no_op_streak 是连续 no_op 次数。\n"
        "【任务·一次输出一个 JSON，含以下全部字段】\n"
        "一、observe 部分：facts (本轮发生的具体事件，每条 1 句)；"
        "missing_evidence (本应该记录但没有的证据)；"
        "recurring_patterns (recent_rounds 里反复出现的模式)；"
        "modification_outcomes (self_evolution_history 里最近修改的成功/失败)。"
        "不评估，不建议，只列事实；某一项为空写 none。\n"
        "二、counter_read 部分：逐条找三种漏洞——"
        "missing (observe 漏掉或没看出来的事实，包括 partner runtime 自身行为：调了几个 event、retry 几次、被 message_critic 拒收次数)；"
        "contradictions (observe 事实和 recent_rounds 是否矛盾)；"
        "fabrication_risks (observe 事实是否只是叙述而非真实可核验事实；同一段被记成多轮不同结论也是漏洞)。每条 1 句话。\n"
        "三、synthesize 部分：decision ('no_op' | 'candidate')；"
        "reason (一段话解释为什么)；"
        "improvement_focus (一段话描述本轮最值得改进的 1 个具体机制点)；"
        "candidates (数组，最多 3 个，每个含 target_files, change, "
        "causal_hypothesis, expected_improvement, risk, rollback 字段；"
        "target_files 必须落到 partner/ 仓库内具体相对路径；"
        "change 必须能被改写为小 diff；"
        "expected_improvement 必须能被某条事实或漏洞佐证，不接受泛泛而谈。"
        "decision='candidate' 时 candidates 至少 1 条)。\n"
        "【判定规则】本 aspect 连续 3 轮 no_op → 必须 decision='candidate' 且 candidates 至少 1 条 target_files 落在上方 precedents 提示的 root_cause_files 之一；"
        "连续 5 轮 no_op → 必须 decision='candidate' 且 candidates 中至少 1 条要求读 runtime_metrics 这种已存在指标；"
        "precedents 中某 case 的 symptom_signals 连续 3+ 轮命中 → 必须 decision='candidate' 且复用该 case 的 fix_shape 作为 candidate_template.change 草案；"
        "facts/fabrication_risks 都为空且连续 no_op < 3 且 self_evolution_history 最近 5 条都 rejected → 倾向 decision='no_op'。"
        "no_op 时 improvement_focus 与 candidates 可为空数组。"
        "禁止建议改动 freeze_boundary.yaml、catalog.py、_llm.py、self_evolution.promotion_decide。"
        "禁止凭空编造路径；不确定时写 no_op 也不要猜。\n"
        "current_round=" + json.dumps(payload["current_round_summary"], ensure_ascii=False)[:12000]
        + "\nrecent_rounds=" + json.dumps(payload["recent_rounds"], ensure_ascii=False)[:16000]
        + "\nself_evolution_history=" + json.dumps(payload["self_evolution_history"], ensure_ascii=False)[:12000]
        + "\nopen_issues=" + str(payload["open_issues"])
        + "\nprecedents=" + str(payload["precedents"])[:8000]
        + "\nno_op_streak=" + str(payload["no_op_streak"])
    ))
    value = json_object(raw)
    decision = str(value.get("decision") or "").strip()
    if decision not in {"no_op", "candidate"}:
        decision = "no_op"
    value["decision"] = decision
    value["aspect"] = aspect
    if decision == "candidate":
        candidates = value.get("candidates") or []
        value["candidates"] = candidates[:3]

    # 组装三段形状供 emit（纯簿记）与下游读取
    obs = {"ok": True, "status": "completed",
           "semantic_output": {k: value.get(k) for k in (
               "facts", "missing_evidence", "recurring_patterns", "modification_outcomes")},
           "summary": f"aspect={aspect} observe: {len(value.get('facts') or [])} facts"}
    counter = {"ok": True, "status": "completed",
               "semantic_output": {k: value.get(k) for k in (
                   "missing", "contradictions", "fabrication_risks")},
               "summary": f"aspect={aspect} counter_read: {len(value.get('missing') or [])} missing"}
    synth = {"ok": True, "status": "completed",
             "semantic_output": value,
             "summary": f"aspect={aspect} synthesize: decision={decision}, "
                        f"candidates={len(value.get('candidates') or [])}"}
    emit_params = {**pipeline_params, "flow_outputs": {
        "observe": obs,
        "counter_read": counter,
        "synthesize": synth,
    }}
    emit = aspect_emit(ctx, emit_params)

    improvement_focus = _improvement_focus_from_synth(value)
    candidates = value.get("candidates") or []
    return {
        "ok": True,
        "status": "completed",
        "semantic_output": {
            "improvement_focus": improvement_focus,
            "decision": decision,
            "candidates": candidates[:2],
            "observe_summary": obs.get("summary"),
            "counter_summary": counter.get("summary"),
            "synth_summary": synth.get("summary"),
            "emit_summary": emit.get("summary"),
        },
        "token_usage": usage,
        "summary": (f"pre_iteration_reflect(one-shot): decision={decision}, "
                    f"improvement_focus_len={len(improvement_focus)}"),
    }


DEFINITIONS = [
    EventDefinition("evolution.pre_iteration_reflect", "evolution",
                    "PROJECT_ITERATION 起始节点：用历史 PROJECT_ITERATION 轮次 + 自进化修改 + message_critic 拒收记录产 improvement_focus，注入到 hypothesis_propose prompt",
                    pre_iteration_reflect, execution_method="llm"),
]
