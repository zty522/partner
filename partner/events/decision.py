"""One semantic gateway: decide whether this cycle round ends or continues.

单入口设计（2026-12-08）：route 只回答「本轮结束了吗」，只有 continue / complete
两个值。补知识、做实验、写报告属于 plan / flow 的职责，不在 route 判定；报告
与 PDF 只在用户显式要求时由 flow 产出，不是 route 的输出。
"""
from __future__ import annotations

from typing import Any
import json
import os
from partner.event_fabric.catalog import EventDefinition
from partner.events._llm import call_model, json_object, event_facts
ALLOWED_ROUTES = frozenset({"continue", "complete"})


def assess_next(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    facts = dict(params.get("facts") or {})
    if not facts:
        facts = {
            "request": params.get("request"),
            "project_id": params.get("project_id"),
            "event_outputs": params.get("flow_outputs") or params.get("parent_flow_outputs") or {},
        }
    prompt = """你是 Partner 的 cycle 出口仲裁者。你的唯一职责是回答一个问题：**本轮结束了吗**。
只能从两个路由中选择：
- continue：还有**具体可执行**的下一步（能在下一轮直接执行、且预算/轮数还够）；
- complete：目标已达成、没有可执行的下一步、证据不足、预算/轮数耗尽。

判定规则：
1. 建档、写文件、生成总结只证明本轮动作完成；若用户原始目标仍有具体可执行的动作，选 continue，并在 next_event_candidates 里给出下一步。
2. 若本轮没有真实业务推进、也没有具体可执行的下一步，选 complete（不要用等待/报告来拖延）。
3. 目标已经由真实证据逐项达成（算法实现、运行结果、验证、交付都齐了）时选 complete。
4. 证据不足、无法继续推进、或预算/轮数已耗尽时选 complete。
5. **补知识、学习外部资料、做实验由 plan 与 flow 负责，不在 route 判定**；route 不因为这些需求选择别的值。
6. **报告 / PDF 不是 route 的职责**：需要报告时由 flow 按用户显式要求产出；不要因为"还没出报告"而选 continue。

输出 JSON：
{"primary_route":"continue|complete","reason":"一句话说明本轮为何继续/结束","next_event_candidates":[{"goal":"","action":"","reason":""}]}
next_event_candidates 只在 continue 时给出，且必须是下一轮能直接执行的具体动作。
事实=""" + event_facts({**params, "flow_outputs":facts.get("event_outputs") or params.get("flow_outputs")}, max_chars=60000)
    raw, usage = call_model(ctx, purpose="decision_assess_next", prompt=prompt)
    value = json_object(raw)
    if value.get("primary_route") not in ALLOWED_ROUTES:
        return {"ok": False, "status": "failed", "error": "invalid_primary_route",
                "model_output": raw, "token_usage": usage}
    # 确定性修正（不再引入 waiting/report/active_learning 等旧路线）：
    # (a) 本轮无 business_delta 且没有具体下一步 -> 结束本轮；
    # (b) reflect 权重偏低说明证据不足 -> 结束本轮。
    if value.get("primary_route") == "continue":
        outputs = facts.get("event_outputs") or params.get("flow_outputs") or {}
        verified = bool((outputs.get("verify") or {}).get("business_delta"))
        reflect_out = outputs.get("reflect") or {}
        reflect_weight = (reflect_out.get("semantic_output") or {}).get("weight")
        if not verified:
            value["continuation_kind"] = "remediation"
            value["business_delta"] = False
            if not value.get("next_event_candidates") and not value.get("resume_event"):
                value.update(primary_route="complete",
                             reason="本轮没有真实的业务推进，也没有具体可执行的下一步：结束本轮")
        if reflect_weight is not None and reflect_weight < 0.25 and value.get("primary_route") == "continue":
            value["weight_at_route"] = reflect_weight
            value.update(primary_route="complete",
                         reason=f"reflect 权重 {reflect_weight} 偏低（证据不足）：结束本轮")
    return {"ok": True, "status": "completed", "semantic_output": value,
            "next_event_candidates": value.get("next_event_candidates") or [],
            "summary": str(value.get("reason") or value.get("primary_route")), "token_usage": usage}


DEFINITIONS = [EventDefinition(
    "selector.assess_next", "selector", "在 cycle 出口判断本轮是否结束（continue / complete）",
    assess_next, execution_method="llm",
)]
