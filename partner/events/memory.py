"""Auditable semantic Memory Events."""
from __future__ import annotations

from typing import Any
import json
from partner.event_fabric.catalog import EventDefinition
from partner.memory import EventMemory
from partner.events._llm import call_model, json_object
def _workspace(ctx: Any) -> str:
    return str(getattr(ctx, "workspace", "") or getattr(ctx, "workspace_root", ""))


def context_recall(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    # (2026-10-30) 降级硬闸：记忆召回是增强而非硬依赖。stream_projection.sync
    # 在 drvfs/9p 挂载上偶发 database is locked（2026-10-30 实证：recall 一失败
    # 整轮 project_iteration 直接 failed，全轮白跑）。锁风暴下返回空召回继续，
    # 代价远小于整轮失败；锁竞争由 WAL+重试缓解。
    try:
        value = EventMemory(_workspace(ctx)).recall(
            project_id=str(params.get("project_id") or ""), query=str(params.get("query") or ""),
            limit=max(1, min(20, int(params.get("limit") or 8))),
        )
        return {"ok": True, "status": "completed", "semantic_output": value,
                "summary": f"召回 {len(value['observations'])} 条相关经验、{len(value['active_habits'])} 条已激活习惯"}
    except Exception as exc:
        if 'locked' in str(exc).lower():
            # 降级分支不再依赖 Journal（partner/runtime/journal 不存在且接口不匹配），
            # 锁竞争时直接返回空召回继续，日志非硬依赖。
            return {"ok": True, "status": "completed", "degraded_reason": str(exc)[:300],
                    "semantic_output": {"observations": [], "active_habits": [],
                                        "lessons": [], "notes": [],
                                        "degraded": "locked"},
                    "summary": "记忆召回因锁竞争降级为空（不影响本轮执行）"}
        raise


def semantic_update(kind: str):
    def handler(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
        record = dict(params.get("record") or {})
        evidence = list(record.get("evidence_refs") or [])
        if kind in {"habit", "growth"} and not evidence:
            return {"ok": False, "status": "failed", "error": "evidence_refs_required"}
        # E4: 经验双层. pretrained = 跨项目可迁移的通用规律; task_specific
        # = 当前项目专属经验. 默认 task_specific.
        allowed_layers = {"pretrained", "task_specific"}
        layer = str(record.get("layer") or "task_specific")
        if layer not in allowed_layers:
            return {"ok": False, "status": "failed",
                    "error": f"layer must be one of {sorted(allowed_layers)}"}
        record["layer"] = layer
        if layer == "pretrained" and kind not in {"habit", "growth", "lesson"}:
            return {"ok": False, "status": "failed",
                    "error": "pretrained layer only valid for habit/growth/lesson"}
        if kind in {"habit", "growth"}:
            from partner.event_fabric import EventLedger
            project = str(params.get('project_id') or getattr(ctx, 'project_id', '') or record.get('project_id') or '')
            if layer == "task_specific":
                if not project or (record.get("project_id") and record['project_id'] != project):
                    return {"ok": False, "status": "failed", "error": "verified memory requires matching project scope"}
                record['project_id'] = project
            if not project or (record.get('project_id') and record['project_id'] != project):
                return {"ok": False, "status": "failed", "error": "verified memory requires matching project scope"}
            record['project_id'] = project
            ledger=EventLedger(_workspace(ctx))
            evidence=[str(eid).removeprefix('summary:') for eid in evidence]
            terminals=[{**ledger.get_event_history(eid), **row} for eid in evidence for row in ledger._projection().rows(ledger.summaries_path,entity=eid,limit=1)]
            verified = [row for row in terminals if row.get("event_id") in evidence
                        and row.get("status") == "completed"
                        and (row.get("business_delta") or row.get("evolution_delta"))
                        and (not record.get("project_id") or row.get("project_id") == record["project_id"])]
            flows = {row.get("flow_id") for row in verified if row.get("flow_id")}
            if kind == "habit" and len(flows) < 2:
                return {"ok": False, "status": "failed", "error": "habit requires verified outcomes from two distinct flows"}
            if kind == "growth":
                from partner.runtime.matched_execution import compare
                matched = compare(_workspace(ctx), record.get("baseline_receipt") or {},
                                  record.get("candidate_receipt") or {})
                if not matched["improved"]:
                    return {"ok": False, "status": "failed", "error": "growth requires trusted matched improvement and regression evidence"}
                linked = [row for row in terminals if row.get('event_id') in evidence
                          and row.get('project_id') == project and row.get('status') == 'completed'
                          and ledger.get_event_history(row.get('event_id','')).get('event_type') in {'self_evolution.matched_compare','autoevolution.compare'}
                          and set(matched['evidence_refs']).issubset(row.get('evidence_refs') or [])]
                if not linked:
                    return {"ok": False, "status": "failed", "error": "growth receipts require a matching comparison Event in this project"}
                record["evidence_refs"] = list(dict.fromkeys(evidence + matched["evidence_refs"]))
                record['production_effective'] = False
            record["status"] = "active" if kind == "habit" else "confirmed"
        path = EventMemory(_workspace(ctx)).append_semantic(kind, record)
        return {"ok": True, "status": "completed", "files": [path],
                "summary": f"{kind} 语义记录已追加", "semantic_output": record}
    return handler


def semantic_llm(kind: str, *, status: str = "active"):
    def handler(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
        from partner.routing import is_quick
        if kind == "lesson" and is_quick(params):
            return {"ok": True, "status": "completed", "files": [],
                    "summary": "quick 档跳过 lesson 抽取（确定性流程）",
                    "semantic_output": {"skipped": True, "kind": kind, "content": ""}}
        known_evidence: list[str] = [str(value) for value in params.get("evidence_refs") or []]
        known_evidence: list[str] = [str(value) for value in params.get("evidence_refs") or []]
        upstream = {**(params.get("flow_outputs") or {}), **(params.get("upstream") or {})}
        for value in upstream.values():
            if isinstance(value, dict):
                known_evidence.extend(str(ref) for ref in value.get("evidence_refs") or [])
                known_evidence.extend(str(ref) for ref in value.get("files") or [])
        known_evidence = list(dict.fromkeys(value for value in known_evidence if value))
        raw, usage = call_model(ctx, purpose=f"memory_{kind}", prompt=(
            "从以下 Event 终态提取一条可迁移记忆。不得把一次成功变成永久能力，不得把用户偏好当业务事实。"
            "只输出 JSON：{\"content\":\"\",\"scope\":\"\",\"evidence_refs\":[],"
            "\"confidence\":0.0,\"counterexample\":\"\"}。\n"
            + json.dumps(params, ensure_ascii=False)[:48000]
        ))
        record = json_object(raw)
        requested = [str(value) for value in record.get("evidence_refs") or []]
        evidence = [value for value in requested if value in set(known_evidence)] or known_evidence
        if not evidence:
            return {"ok": False, "status": "failed", "error": "semantic memory requires evidence_refs",
                    "token_usage": usage}
        record.update(evidence_refs=evidence, status=status,
                      project_id=str(params.get("project_id") or ""))
        path = EventMemory(_workspace(ctx)).append_semantic(kind, record)
        return {"ok": True, "status": "completed", "files": [path],
                "semantic_output": record, "summary": f"{kind} 记忆已形成",
                "token_usage": usage}
    return handler


DEFINITIONS = [
    EventDefinition("memory.context_recall", "memory", "为当前步骤选择相关经验、偏好、习惯、信念与成长", context_recall),
    EventDefinition("memory.lesson_extract", "memory", "从证据充分的经历形成可迁移 lesson", semantic_llm("lesson"), execution_method="llm"),
    EventDefinition("memory.habit_propose", "memory", "提出待验证行动习惯，不直接激活", semantic_llm("habit", status="candidate"), execution_method="llm"),
    EventDefinition("memory.habit_activate", "memory", "凭验证证据激活习惯", semantic_update("habit")),
    EventDefinition("memory.belief_update", "memory", "以新证据修订项目 belief", semantic_llm("belief"), execution_method="llm"),
    EventDefinition("memory.growth_confirm", "memory", "仅在真实改善后确认持久成长", semantic_update("growth")),
]
