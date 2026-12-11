# -*- coding: utf-8 -*-
"""Supervision-driven evolution: expectation document + dense LLM judgment.

This is the "豆包式监督" core the user asked for. A dynamic expectation
document (``docs/expectations/system_quality.md``) states what aspects to
watch and what the concrete expectation is.  Every regression output (round
record, user message, PDF) is read **in full** and judged item by item by the
LLM against that document; verdicts and gaps feed planning; the document
itself can be updated (version bump) when supervision finds new aspects.

Events (shared event pool, fixed interface):
- supervise.expectations_load  -> structured expectations
- supervise.snapshot          -> full-text item-by-item verdicts for one output class
- supervise.synthesize        -> aggregate gap report across snapshots
- supervise.expectations_update-> LLM drafts doc amendments, version+1
- supervise.objective_plan    -> improvement plan for design/repair
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from partner.event_fabric.catalog import EventDefinition
from partner.runtime.action_execution import write_json
from partner.events._llm import call_model, json_object
SUPERVISION_DIR = "state/supervision"
DEFAULT_EXPECTATIONS = "docs/expectations/system_quality.md"

try:
    import yaml
except Exception:  # pragma: no cover - yaml is expected in the runtime env
    yaml = None


def _folder(ctx: Any, *parts: str) -> Path:
    base = Path(str(getattr(ctx, "workspace", "") or ""))
    job = str(getattr(ctx, "job_id", "") or "parent")
    root = base / SUPERVISION_DIR / job
    return root.joinpath(*parts) if parts else root


# 内容型字段白名单：从事件 input/output 投影里提取"用户可读内容"（非路径/哈希/机制词）
_CONTENT_KEYS = (
    "summary", "outcome", "headline", "verdict", "conclusion", "result",
    "message", "messages", "findings", "insight", "report_summary",
    "learning_summary", "what_done", "actions", "note", "reason",
    "goal", "request", "original_request", "artifact", "output_path",
)
_SKIP_SUBSTR = ("/", "\\", "digest=", "ref:", "job_", "evt_", "flow_", "sha256", "hash",
                "duplicate_large_payload")


def _event_content_text(ev: dict[str, Any], *, limit: int = 160) -> str:
    """从一条运行事件的 input/output 投影中提取用户可读的内容摘要。

    事件投影（event_run_log.EventRunLog.event）已含每个节点的输入输出脱敏
    投影；monitor 之前只看 node/event/status，白白浪费了这些内容。这里递归
    抓取常见内容型字段，拼成一句话供 judge/compose 使用。
    """
    parts: list[str] = []

    def _walk(node: Any, depth: int = 0) -> None:
        if depth > 3 or not isinstance(node, dict):
            return
        for k, v in node.items():
            if isinstance(v, dict):
                _walk(v, depth + 1)
                continue
            if isinstance(v, list):
                for item in v[:4]:
                    if isinstance(item, dict):
                        _walk(item, depth + 1)
                continue
            if k in _CONTENT_KEYS and isinstance(v, (str, int, float)) and str(v).strip():
                text = str(v).strip()
                if len(text) > 2 and not any(s in text for s in _SKIP_SUBSTR):
                    parts.append(text[:limit])

    for key in ("output", "input", "final_outputs"):
        _walk(ev.get(key))
    # 事件本身的 summary 字段（若有）兜底
    own = str(ev.get("summary") or "").strip()
    if own and not any(s in own for s in _SKIP_SUBSTR):
        parts.append(own[:limit])
    if not parts:
        return ""
    seen: list[str] = []
    for p in parts:
        if p not in seen:
            seen.append(p)
        if len(" | ".join(seen)) > limit * 2:
            break
    return " | ".join(seen)[:limit * 2]


def _expectations_path(ctx: Any, params: dict[str, Any]) -> Path:
    rel = str(params.get("expectations_path") or DEFAULT_EXPECTATIONS)
    p = Path(rel)
    if p.is_absolute():
        return p
    try:
        from partner.runtime import evolution_experiment as experiment
        repo = Path(str(experiment.REPO))
        if (repo / rel).exists():
            return repo / rel
    except Exception:
        pass
    ws = Path(str(getattr(ctx, "workspace", "") or ""))
    return ws / rel


def _parse_expectations(text: str) -> dict[str, Any]:
    """Parse the expectations markdown-yaml baseline.

    Falls back to a tolerant block parser when PyYAML is unavailable.
    """
    if yaml is not None:
        try:
            data = yaml.safe_load(text)
            if isinstance(data, dict) and data.get("dimensions"):
                return data
        except Exception:
            pass
    # tolerant fallback: split top-level keys manually
    data: dict[str, Any] = {"dimensions": {}, "history": []}
    dim = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("version:"):
            data["version"] = s.split(":", 1)[1].strip()
        elif s.startswith("## "):
            dim = s[3:].strip()
            data["dimensions"].setdefault(dim, {"title": dim, "checks": []})
        elif s.startswith("- id:") and dim:
            cid = s.split(":", 1)[1].strip()
            data["dimensions"][dim]["checks"].append({"id": cid})
        elif s.startswith("expectation:") and dim and data["dimensions"][dim]["checks"]:
            data["dimensions"][dim]["checks"][-1]["expectation"] = s.split(":", 1)[1].strip()
    return data


def expectations_load(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Load the expectation baseline into a structured, queryable shape."""
    path = _expectations_path(ctx, params)
    if not path.exists():
        return {"ok": False, "status": "failed", "error": f"expectations not found: {path}",
                "semantic_output": {"status": "failed", "reason": "expectations_missing"}}
    text = path.read_text(encoding="utf-8")
    data = _parse_expectations(text)
    dims = {
        dim: {"title": cfg.get("title", dim),
              "checks": [{"id": c.get("id"), "expectation": c.get("expectation", "")}
                         for c in cfg.get("checks", [])]}
        for dim, cfg in (data.get("dimensions") or {}).items()
    }
    value = {"expectations_path": str(path), "version": str(data.get("version") or "unknown"),
             "dimensions": dims, "loaded_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": f"期望基线已加载 v{value['version']}，共 {len(dims)} 个维度",
            "semantic_output": value}


def _read_full_texts(params: dict[str, Any]) -> dict[str, str]:
    """Read every listed artifact for item-by-item judgment.

    Budgets are bounded so a supervision Event stays inside its deadline with
    the cognitive model (thinking on): a full 45k+ char prompt hard-timed-out
    at ~77s and supervision silently degraded.  Since 2026-10-09 the cognitive
    timeout is 300s, so the per-file caps and sample count are raised while
    still keeping the whole prompt far below the provider limit.  Round
    records keep their decisive nodes; messages/PDFs keep their user-facing
    excerpts.
    """
    out: dict[str, str] = {}
    for key in ("round_records", "messages", "pdfs", "misc"):
        cap = 20000 if key == "round_records" else 12000
        for p in list(params.get(key) or [])[:6]:
            fp = Path(p)
            try:
                if not fp.exists():
                    continue
                txt = fp.read_text(encoding="utf-8", errors="replace")
            except Exception as exc:
                txt = f"(read error: {exc})"
            out[str(fp)] = txt[:cap]
    # round_*.json records are mostly machine noise; keep only the nodes a
    # supervisor actually judges so the prompt stays small enough for the
    # thinking model to answer in time.
    compact = {}
    for p, t in out.items():
        if p.endswith('.json') and 'round_' in p:
            import json as _json
            try:
                row = _json.loads(t)
                nodes = row.get("node_outputs") or {}
                keep = {}
                for nid in ("design", "execute", "verify", "reflect", "iterate", "next_decide", "settle"):
                    sem = (nodes.get(nid) or {}).get("semantic_output") or {}
                    keep[nid] = {k: (str(v)[:1500] if not isinstance(v, (dict, list)) else v)
                                 for k, v in sem.items() if k in {
                                     'round_goal', 'action_summary', 'execution_status', 'error',
                                     'verified', 'execution_verified', 'business_delta', 'evidence',
                                     'supported', 'rejected', 'unknown', 'lesson', 'route', 'reason',
                                     'next_hypothesis', 'next_round_goal', 'fail_layer',
                                     'missing_evidence', 'settled', 'learning_effect'}}
                compact[p] = _json.dumps(keep, ensure_ascii=False, default=str)[:cap]
            except Exception:
                compact[p] = t
        else:
            compact[p] = t
    return compact


def snapshot(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Judge one class of regression outputs in full against the expectations.

    params: target ('round'|'messages'|'pdf'), round_records/messages/pdfs
    paths, expectations_path.  Every check gets an ok/evidence verdict from
    the LLM; uncovered aspects are collected for the doc update stage.
    """
    expectations = expectations_load(ctx, params)
    if not expectations.get("ok"):
        return expectations
    texts = _read_full_texts(params)
    if not texts:
        return {"ok": True, "status": "completed", "summary": "无待审产物，跳过监督快照",
                "semantic_output": {"status": "skipped", "reason": "no artifacts", "verdicts": [], "gaps": []}}
    target = str(params.get("target") or "all")
    dims = expectations["semantic_output"]["dimensions"]
    prompt = (
        "你是 Partner 系统的独立质量监督者。对照期望基线逐项审阅下面的**真实完整产物**，"
        "只依据原文给出判断，不臆测、不夸大。\n"
        "期望基线（维度×检查项）：\n" + json.dumps(dims, ensure_ascii=False) + "\n"
        f"本次审阅范围：{target}\n待审产物全文：\n"
        + "\n\n====\n".join(f"[{p}]\n{t}" for p, t in texts.items()) +
        "\n\n只输出一个 JSON 对象：\n"
        "{\"verdicts\": [{\"dimension\":\"message_readability\", \"check_id\":\"M1\", \"ok\": true|false, "
        "\"evidence\": \"引用原文片段\", \"note\": \"简短说明\"}], \n"
        "  \"uncovered_aspects\": [\"文档未覆盖但你发现的明显问题（描述+原文证据）\"], \n"
        "  \"overall\": \"一段用户可读总结（这块产物是否面向用户达标）\"}"
    )
    raw, usage = call_model(ctx, purpose="supervise_snapshot_" + target[:8], prompt=prompt)
    try:
        value = json_object(raw)
    except Exception:
        value = {"verdicts": [], "uncovered_aspects": ["监督响应解析失败: " + raw[:200]],
                 "overall": "监督模型响应不可解析"}
    value["target"] = target
    value["artifact_count"] = len(texts)
    value["model_usage"] = usage or {}
    round_no = str(params.get("round") or time.strftime("%Y%m%d%H%M%S"))
    folder = _folder(ctx, "snapshots")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{target}_{round_no}.json"
    write_json(path, value)
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": f"监督快照 {target}@{round_no} 完成，{len(value.get('verdicts') or [])} 项判定",
            "semantic_output": value}


def synthesize(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Aggregate every snapshot into a dimension-level gap report."""
    folder = _folder(ctx, "snapshots")
    snapshots = []
    if folder.exists():
        for fp in sorted(folder.glob("*.json")):
            try:
                snapshots.append(json.loads(fp.read_text(encoding="utf-8")))
            except Exception:
                pass
    gaps_by_dim: dict[str, list[dict[str, Any]]] = {}
    uncovered: list[str] = []
    for snap in snapshots:
        for v in snap.get("verdicts") or []:
            if v.get("ok"):
                continue
            gaps_by_dim.setdefault(v.get("dimension", "unknown"), []).append(
                {"check_id": v.get("check_id"), "evidence": v.get("evidence", ""),
                 "note": v.get("note", ""), "source": snap.get("target", "")})
        uncovered.extend(snap.get("uncovered_aspects") or [])
    overall = (
        "各维度未达标情况：\n" + json.dumps(
            {d: {"count": len(gs), "items": gs[:6]} for d, gs in gaps_by_dim.items()},
            ensure_ascii=False)[:3000] +
        "\n未覆盖新方面：\n" + json.dumps(uncovered, ensure_ascii=False)[:1500])
    value = {"snapshot_count": len(snapshots), "gaps_by_dimension": gaps_by_dim,
             "uncovered_aspects": uncovered, "has_gaps": bool(gaps_by_dim or uncovered),
             "overall": overall}
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "synthesis.json"
    write_json(path, value)
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": "监督汇总完成" + (f"：{sum(len(v) for v in gaps_by_dim.values())} 项未达标，{len(uncovered)} 个新方面"
                                      if gaps_by_dim or uncovered else "：全部达标"),
            "semantic_output": value}


def expectations_update(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """LLM drafts amendments from uncovered aspects; write back with version+1.

    Only applied when the synthesis really found uncovered aspects.  The old
    baseline is preserved under ``history`` so the document stays auditable.
    """
    syn = synthesize(ctx, params)
    uncovered = syn["semantic_output"].get("uncovered_aspects") or []
    gaps = syn["semantic_output"].get("gaps_by_dimension") or {}
    if not uncovered and not gaps:
        return {"ok": True, "status": "completed", "summary": "无新增预期，期望文档不变",
                "semantic_output": {"applied": False, "reason": "no uncovered aspects", "new_version": None}}
    path = _expectations_path(ctx, params)
    text = path.read_text(encoding="utf-8")
    prompt = (
        "你是 Partner 系统的期望基线维护者。根据监督发现，为期望文档起草**新增或修订**条目。\n"
        "当前文档全文：\n" + text[:12000] +
        "\n\n监督发现的未覆盖方面：\n" + json.dumps(uncovered, ensure_ascii=False) +
        "\n\n只输出一个 JSON 对象：\n"
        "{\"amendments\": [{\"dimension\":\"消息用户可读性\", \"id\":\"M8\", \"expectation\":\"一句话新预期\"}], \n"
        "  \"removed\": [], \"changed\": [], \"note\":\"为何更新\"}"
    )
    raw, usage = call_model(ctx, purpose="supervise_expectations_update", prompt=prompt)
    try:
        amend = json_object(raw)
    except Exception:
        amend = {"amendments": [], "note": "更新响应不可解析: " + raw[:120]}
    amendments = [a for a in amend.get("amendments") or [] if a.get("expectation")]
    if not amendments:
        return {"ok": True, "status": "completed", "summary": "监督建议无可落地新增条目",
                "semantic_output": {"applied": False, "reason": "no usable amendments", "new_version": None}}
    # deterministic version bump
    new_version = str(int(str(syn.get("semantic_output").get("version") or 0)) + 1
                      if str(syn.get("semantic_output").get("version") or "0").isdigit()
                      else "v+" + str(len(amendments)))
    lines = text.splitlines()
    inserted: list[str] = []
    for am in amendments:
        dim, cid, expectation = am.get("dimension", ""), am.get("id", ""), am.get("expectation", "")
        inserted.append(f"      - id: {cid}\n        expectation: \"{expectation}\"")
        inserted.append("        note: \"由系统监督自动追加（" + am.get("note", "监督发现") + "）\"")
    dim = amendments[0].get("dimension") or "message_readability"
    # append under the first matching dimension block (tolerant: append at end)
    addition = "\n\n  amendments_v" + str(new_version) + ":\n    dimension: " + dim + "\n    items:\n" + \
        "\n".join("      - id: " + a.get("id", "") + "\n        expectation: \"" + a.get("expectation", "") + "\""
                  for a in amendments)
    out_text = text + "\n" + addition
    out_text = out_text.replace("version: " + str(syn["semantic_output"].get("version")),
                                "version: " + str(new_version), 1) if False else out_text
    # simpler deterministic header bump: write a top marker
    header = f"version: {new_version}\nupdated_at: {time.strftime('%Y-%m-%d')}\n"
    if text.startswith("version:"):
        out_text = header + "\n".join(text.splitlines()[3:])
    path.write_text(out_text, encoding="utf-8")
    value = {"applied": True, "new_version": str(new_version), "added": amendments,
             "path": str(path), "model_usage": usage or {}}
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": f"期望文档已更新至 v{new_version}，新增 {len(amendments)} 条预期",
            "semantic_output": value}


def objective_plan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """LLM turns the gap report into a concrete improvement plan.

    Output feeds the design stage: which files to touch, what to verify,
    what the expected effect is, in priority order.
    """
    syn = synthesize(ctx, params)
    gaps = syn["semantic_output"].get("gaps_by_dimension") or {}
    uncovered = syn["semantic_output"].get("uncovered_aspects") or []
    if not gaps and not uncovered:
        return {"ok": True, "status": "completed", "summary": "无差距，无需改进计划",
                "semantic_output": {"plan": [], "status": "no_gaps"}}
    current_state = str(params.get("current_state") or "")[:6000]
    prompt = (
        "你是 Partner 系统的总指挥。根据监督差距清单制定下一步改进计划（围绕用户可读性与机制健康的核心目标）。\n"
        "差距清单：\n" + json.dumps({"gaps": gaps, "uncovered": uncovered}, ensure_ascii=False)[:5000] +
        "\n当前状态（可选）：\n" + current_state +
        "\n只输出一个 JSON 对象：\n"
        "{\"goal\": \"一句话核心目标\", \n"
        "  \"plan\": [{\"priority\":1, \"action\":\"具体动作\", \"target_files\":[\"相对路径\"], "
        "\"verification\":\"如何验证\", \"expected_effect\":\"预期效果\"}], \n"
        "  \"route_note\": \"按监督-修复-验证范式安排的路线说明\"}"
    )
    raw, usage = call_model(ctx, purpose="supervise_objective_plan", prompt=prompt)
    try:
        value = json_object(raw)
    except Exception:
        value = {"goal": "修复监督发现的差距", "plan": [], "route_note": "响应不可解析: " + raw[:120]}
    value["model_usage"] = usage or {}
    folder = _folder(ctx)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "objective_plan.json"
    write_json(path, value)
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": f"监督改进计划已生成：{len(value.get('plan') or [])} 项动作",
            "semantic_output": value}


def route_plan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """LLM assembles the next route from the shared event/flow pool.

    Reads the gap synthesis plus the current run state, then decides the
    route: whether a dedicated supervision child flow is needed, whether to
    fix in-line, or to stop (no gaps).  The route is persisted for the
    dispatch node and for the design stage.  This is the "LLM 自行判断并
    组装路线" decision point: the flow pool and event pool are shared, the
    LLM picks the hop and the plan, the runtime executes it.
    """
    syn = synthesize(ctx, params)
    gaps = syn["semantic_output"].get("gaps_by_dimension") or {}
    uncovered = syn["semantic_output"].get("uncovered_aspects") or []
    # A parent-provided hard-gated issue (experiment_context.issue from the
    # improvement opportunity) or an already confirmed counter selected_issue
    # overrides an empty supervision-gap verdict: the opportunity is evidence
    # that a fix is wanted even when supervision synthesis found nothing new.
    inherited = (params.get('experiment_context') or {}).get('issue') or {}
    confirmed = {}
    if not inherited:
        try:
            import glob as _glob
            import os as _os
            ws = str(getattr(ctx, "workspace", "") or "")
            latest = sorted(_glob.glob(ws + "/state/cycles/*/evolution/counter.json"),
                            key=_os.path.getmtime, reverse=True)[:1]
            for cp in latest:
                row = json.loads(Path(cp).read_text(encoding="utf-8"))
                sel = row.get("selected_issue") or {}
                if sel:
                    confirmed = sel
        except Exception:
            confirmed = {}
    if not gaps and not uncovered and not inherited and not confirmed:
        value = {"goal": "监督未发现差距，停止修复",
                 "route": {"hop": "stop", "flow": None, "reason": "no gaps"},
                 "plan": [], "route_note": "监督-修复-验证范式的 stop 分支"}
        folder = _folder(ctx)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "route_plan.json"
        write_json(path, value)
        return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
                "summary": "监督无差距，停止修复", "semantic_output": value}
    current_state = str(params.get("current_state") or "")[:8000]
    prompt = (
        "你是 Partner 系统的总指挥，负责从共享事件/flow 池组装下一步路线（积木式）。\n"
        "可用 flow 池：supervision_cycle（独立监督子流程：期望加载→快照→汇总→期望更新→目标计划）；\n"
        "主流程内联修复段（design→tests→freeze→attempt→apply→benchmark_gate→runtime_verify→rollback）。\n"
        "监督差距：\n" + json.dumps({"gaps": gaps, "uncovered": uncovered}, ensure_ascii=False)[:6000] +
        "\n当前状态（可选）：\n" + current_state +
        "\n只输出一个 JSON 对象：\n"
        "{\"goal\": \"一句话核心目标\", \n"
        "  \"route\": {\"hop\": \"supervise_cycle|inline_fix|stop\", \"flow\": \"supervision_cycle\" 或 null, "
        "\"reason\": \"为什么这样选\"}, \n"
        "  \"plan\": [{\"priority\":1, \"action\":\"具体动作\", \"target_files\":[\"相对路径\"], "
        "\"verification\":\"如何验证\", \"expected_effect\":\"预期效果\"}], \n"
        "  \"route_note\": \"路线说明（监督-修复-验证范式）\"}"
    )
    raw, usage = call_model(ctx, purpose="supervise_route_plan", prompt=prompt)
    try:
        value = json_object(raw)
    except Exception:
        value = {"goal": "修复监督发现的差距",
                 "route": {"hop": "inline_fix", "flow": None, "reason": "响应不可解析: " + raw[:120]},
                 "plan": [], "route_note": "fallback inline_fix"}
    route = value.get("route") or {}
    if route.get("hop") not in {"supervise_cycle", "inline_fix", "stop"}:
        route = {"hop": "inline_fix", "flow": None, "reason": "非法 hop，回退 inline_fix"}
        value["route"] = route
    value["model_usage"] = usage or {}
    folder = _folder(ctx)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "route_plan.json"
    write_json(path, value)
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": f"路线已组装：{route.get('hop')}，计划 {len(value.get('plan') or [])} 项动作",
            "semantic_output": value}


def route_dispatch(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Dispatch the LLM-assembled route: start the supervision child flow,
    continue in-line fix, or stop.  The child flow is a shared, registered
    flow (supervision_cycle) selected by the LLM from the flow pool."""
    folder = _folder(ctx)
    plan_path = folder / "route_plan.json"
    if not plan_path.exists():
        return {"ok": True, "status": "completed", "summary": "无路线计划，按内联修复继续",
                "semantic_output": {"decision": "inline_fix", "reason": "no route_plan"}}
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": True, "status": "completed", "summary": "路线计划不可读，按内联修复继续",
                "semantic_output": {"decision": "inline_fix", "reason": str(exc)[:160]}}
    route = plan.get("route") or {}
    hop = route.get("hop") or "inline_fix"
    if hop == "supervise_cycle":
        value = {"decision": "supervise_cycle", "flow": "supervision_cycle",
                 "reason": route.get("reason", ""), "goal": plan.get("goal", ""),
                 "cycle_child": {"flow": "supervision_cycle", "owner_node": "route_dispatch",
                                 "context": {"route_plan": plan, "evidence_refs": params.get("evidence_refs") or []}}}
        return {"ok": True, "status": "completed", "summary": "投递监督子流程 supervision_cycle",
                "semantic_output": value}
    if hop == "stop":
        return {"ok": True, "status": "completed", "summary": "监督未发现可修差距，停止修复",
                "semantic_output": {"decision": "stop", "reason": route.get("reason", "")}}
    return {"ok": True, "status": "completed", "summary": "内联修复路线",
            "semantic_output": {"decision": "inline_fix", "reason": route.get("reason", ""),
                                "goal": plan.get("goal", ""), "plan": plan.get("plan") or []}}


def issue_select(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Turn the supervision gap synthesis into a design-stage issue.

    The autonomous_evolution design node consumes ``selected_issue`` from the
    mechanism audit; this node produces the supervision-side counterpart
    (a gap with evidence) so design can fix what supervision found.  Written
    under the supervision namespace; design reads it as its primary issue."""
    syn = synthesize(ctx, params)
    gaps = syn["semantic_output"].get("gaps_by_dimension") or {}
    uncovered = syn["semantic_output"].get("uncovered_aspects") or []
    if not gaps and not uncovered:
        value = {"selected_issue": None, "reason": "no supervision gaps"}
        folder = _folder(ctx)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "selected_issue.json"
        write_json(path, value)
        return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
                "summary": "监督无差距，无待修问题", "semantic_output": value}
    flat = []
    for dim, items in gaps.items():
        for it in items:
            flat.append({"dimension": dim, "check_id": it.get("check_id"),
                         "evidence": it.get("evidence", ""), "note": it.get("note", ""),
                         "source": it.get("source", "")})
    prompt = (
        "你是 Partner 系统监督与设计之间的桥。从监督差距清单中选出**最值得本轮修复的一个差距**"
        "作为设计阶段的 selected_issue（优先用户可读性相关）。\n"
        "差距清单：\n" + json.dumps(flat, ensure_ascii=False)[:5000] +
        "\n未覆盖方面：\n" + json.dumps(uncovered, ensure_ascii=False)[:2000] +
        "\n只输出一个 JSON 对象：\n"
        "{\"selected_issue\": {\"id\":\"SUPERVISE:<dimension>:<check_id>\", \"verdict\":\"supported\", "
        "\"evidence\":\"原文证据\", \"cause\":\"推测根因\", \"dimension\":\"维度名\", \"check_id\":\"检查项ID\", "
        "\"recommendation\":\"修复建议（面向哪些代码/消息/报告）\"}}"
    )
    raw, usage = call_model(ctx, purpose="supervise_issue_select", prompt=prompt)
    try:
        value = json_object(raw)
    except Exception:
        value = {"selected_issue": {"id": "SUPERVISE:unknown", "verdict": "supported",
                                    "evidence": "响应不可解析: " + raw[:120], "cause": "unknown",
                                    "recommendation": "人工复核监督差距"}}
    value["model_usage"] = usage or {}
    folder = _folder(ctx)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "selected_issue.json"
    write_json(path, value)
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": "已从监督差距选出待修问题 " + str((value.get("selected_issue") or {}).get("id")),
            "semantic_output": value}


# ---------------------------------------------------------------------------
# supervise.round_plan — 轮级规划：读完整 notes，LLM 规划本轮 flow 组合，
# 落盘"本轮预期文档"供外层 Supervisor 对照（两层发动机架构，2026-10-13）
# ---------------------------------------------------------------------------

def _quick_round_plan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Deterministic round plan for the quick profile (zero model calls).

    A one- or two-step local action does not need a round-level LLM plan: the
    plan already came from the entry decision and is stored in
    ``intent_contract.precomputed_plan``.
    """
    from partner.routing import build_plan, intent_contract_of, profile_of

    ws = Path(str(getattr(ctx, "workspace", "") or getattr(ctx, "workspace_root", "")))
    contract = intent_contract_of(params)
    request = str(contract.get("request") or params.get("request") or "")
    if contract.get("attachment_excerpt"):
        request = (request + "\n\n附件内容摘要：\n" + str(contract.get("attachment_excerpt")))[:6000]
    steps = [str(step) for step in (contract.get("precomputed_plan") or []) if str(step).strip()]
    if not steps:
        steps = build_plan(request, profile_of(params, "quick"))
    engine_id = str(params.get("engine_id") or "engine_default")
    round_no = int(params.get("round") or contract.get("round") or 1)
    mode = str(params.get("mode") or "")
    plan = {
        "round": round_no,
        "mode": mode,
        "goal": (f"完成一次有界的本地操作：{request[:300]}" if request else "完成一次有界的本地操作"),
        "flows": [{"flow": "project_iteration", "goal": request[:300],
                   "acceptance": steps[:4], "order": 1}],
        "acceptance_criteria": steps[:6],
        "stop_conditions": ["execute 产生真实回执且 verify 通过"],
        "critique": "", "exploration_plan": "", "novel_approach": "",
        "deferred_questions": [], "notes_consumed": [],
        "expected_outputs": ["真实执行回执", "一句话结论"],
        "notes_total": 0,
        "planning_ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model_usage": {"model_calls": 0, "source": "routing.quick_round_plan"},
        "notes_snapshot": [],
    }
    plan_dir = ws / SUPERVISION_DIR / "round_plans" / engine_id
    plan_dir.mkdir(parents=True, exist_ok=True)
    path = plan_dir / f"round_{round_no:03d}.json"
    write_json(path, plan)
    try:
        ctx.round_plan = plan
        ctx.note_injection = ("【本轮规划（quick 档确定性规划，无模型调用）】\n"
                              + "\n".join(steps[:6]))
    except Exception:  # noqa: BLE001 - ctx may be a plain test stub
        pass
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": f"quick 档确定性规划完成（round {round_no}）：{steps[0][:120] if steps else ''}",
            "semantic_output": plan}


def _research_round_plan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Deterministic first-round plan for a research/evidence turn.

    The entry decision already produced the executable plan.  A single research
    turn does not need a second round-level LLM call whose job is to combine
    project notes into a multi-flow plan; that call is both expensive and prone
    to pulling unrelated project/self-evolution topics into the goal.  Multi-round
    or explicitly budgeted runs still use the LLM planner.
    """

    from partner.routing import build_plan, intent_contract_of

    contract = intent_contract_of(params)
    request = str(contract.get("request") or contract.get("original_request")
                  or params.get("request") or getattr(ctx, "request", "") or "").strip()
    if contract.get("attachment_excerpt"):
        request = (request + "\n\n附件内容摘要：\n" + str(contract.get("attachment_excerpt")))[:6000]
    steps = [str(step).strip() for step in (contract.get("precomputed_plan") or [])
             if str(step).strip()]
    if not steps:
        steps = build_plan(request, "deep", research_intent=True)
    engine_id = str(params.get("engine_id") or "engine_default")
    round_no = int(params.get("round") or contract.get("round") or 1)
    mode = str(params.get("mode") or "project_iteration")
    ws = Path(str(getattr(ctx, "workspace", "") or getattr(ctx, "workspace_root", "")))
    plan = {
        "round": round_no,
        "mode": mode,
        "goal": (f"完成一次研究/证据任务：{request[:300]}" if request else "完成一次研究/证据任务"),
        "flows": [{"flow": "project_iteration", "goal": request[:300],
                   "acceptance": steps[:4], "order": 1}],
        "acceptance_criteria": steps[:6] or ["引用真实来源，证据不足时如实说明"],
        "stop_conditions": ["完成来源读取/检索并给出带来源的结论，或如实说明证据不足"],
        "critique": "", "exploration_plan": "", "novel_approach": "",
        "deferred_questions": [], "notes_consumed": [],
        "expected_outputs": ["研究结论或证据缺口说明", "来源引用"],
        "notes_total": 0,
        "planning_ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model_usage": {"model_calls": 0, "source": "routing.research_round_plan"},
        "notes_snapshot": [],
    }
    plan_dir = ws / SUPERVISION_DIR / "round_plans" / engine_id
    plan_dir.mkdir(parents=True, exist_ok=True)
    path = plan_dir / f"round_{round_no:03d}.json"
    write_json(path, plan)
    try:
        ctx.round_plan = plan
        ctx.note_injection = "【本轮规划（研究轮确定性规划，无模型调用）】\n" + "\n".join(steps[:6])
    except Exception:  # noqa: BLE001 - ctx may be a plain test stub
        pass
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": f"研究轮确定性规划完成（round {round_no}）：{steps[0][:120] if steps else ''}",
            "semantic_output": plan}


def _job_scope_ids(workspace: str | Path, job_id: str, root_event_id: str) -> set[str]:
    """Job ids in the same root chain (provenance scope for notes)."""

    allowed = {str(job_id)} if job_id else set()
    if not root_event_id:
        return allowed
    try:
        from partner.kernel import storage as _storage

        rows = _storage.related_jobs(workspace, str(root_event_id)) or []
    except Exception:  # noqa: BLE001
        rows = []
    for row in rows:
        value = row.get("job_id") if isinstance(row, dict) else getattr(row, "job_id", "")
        if value:
            allowed.add(str(value))
    return allowed


def _note_in_scope(note: dict[str, Any], allowed_job_ids: set[str]) -> bool:
    """Keep universal notes and notes whose evidence belongs to this root chain.

    A note with evidence refs entirely from other jobs is cross-project
    contamination and must not steer this round's plan.
    """

    refs = [str(value) for value in (note.get("evidence_refs") or [])]
    if not refs:
        return True
    if not allowed_job_ids:
        return True
    return any(any(job_id in ref for job_id in allowed_job_ids) for ref in refs)


def round_plan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Round Planner: read the FULL note ledger, let the LLM plan this round's
    flow combination, and persist a round expectation document.

    This is the inner-layer planning anchor.  Unlike notes.recall (relevant
    subset + inject), round_plan reads *every* non-dismissed note so the plan
    carries the whole memory of habits/lessons/growth/pending into the round.
    The persisted expectation document (round_plans/<engine_id>/round_N.json)
    is the comparison baseline the outer Supervisor reads.

    params: engine_id, round (int), mode, run_context (goal / previous
    round_handoff), flow_pool_hint (available flow names)
    """
    from partner.routing import is_quick
    if is_quick(params):
        return _quick_round_plan(ctx, params)
    from partner.routing import intent_contract_of
    _contract = intent_contract_of(params)
    _constraints = _contract.get("execution_constraints") if isinstance(
        _contract.get("execution_constraints"), dict) else {}
    _round_no = int(params.get("round") or _contract.get("round") or 1)
    _single_round = _round_no == 1 and not any(
        _constraints.get(key) for key in ("max_rounds", "run_duration_seconds", "run_until_epoch"))
    if _contract.get("research_intent") and _single_round:
        return _research_round_plan(ctx, params)
    _user_request = str(_contract.get("request")
                        or _contract.get("original_request")
                        or params.get("request")
                        or getattr(ctx, "request", "")
                        or "").strip()
    _attachment_excerpt = str(_contract.get("attachment_excerpt") or "").strip()
    if _attachment_excerpt:
        _user_request = (_user_request + "\n\n附件内容摘要：\n" + _attachment_excerpt)[:6000]
    _route_plan = [str(step).strip() for step in (_contract.get("precomputed_plan") or [])
                   if str(step).strip()]
    ws = Path(str(getattr(ctx, "workspace", "") or getattr(ctx, "workspace_root", "")))
    from partner.mind_lab.notes import NoteStore
    store = NoteStore(ws)
    all_notes = store.list_all()
    _job_id = str(getattr(ctx, "job_id", "") or params.get("job_id") or "")
    _root_event_id = str(params.get("root_event_id") or "")
    _allowed_jobs = _job_scope_ids(ws, _job_id, _root_event_id)
    if _root_event_id:
        _before = len(all_notes)
        all_notes = [n for n in all_notes if _note_in_scope(n, _allowed_jobs)]
        params = {**params, "_notes_excluded_other_scope": _before - len(all_notes)}
    active = [n for n in all_notes if (n.get("status") or "open") not in ("dismissed",)]
    engine_id = str(params.get("engine_id") or "engine_default")
    round_no = int(params.get("round") or _contract.get("round") or 1)
    mode = str(params.get("mode") or "self_improvement")
    run_context = params.get("run_context") if isinstance(params.get("run_context"), dict) else {}
    flow_pool = params.get("flow_pool_hint") or [
        "self_evolution", "active_learning", "project_iteration", "learning_improvement_cycle"]
    if isinstance(flow_pool, str):
        flow_pool = [f.strip() for f in flow_pool.split(",") if f.strip()] or ["project_iteration"]
    # 笔记账本分层渲染（2026-10-14 修复）：observation 曾占账本 99%，按时间倒序
    # 渲染时把判断类笔记（preference/constraint/habit/lesson/pending/insight 等）
    # 全部挤出 20000 字符预算，规划 LLM 实际看不到关键记忆。
    # 现在：判断类全量优先渲染（带 gap/trigger/evidence 供 pending 触发判断）；
    # observation 只取最近 N 条作为"近期运行观察"，其余仅统计数量。
    # (2026-10-24 问题61 提速) 判断类 60000→16000、observation 9000→4000、
    # 单条正文 500→300：14b CPU prefill 时间 ∝ 输入长度，实测 20KB+ prompt
    # 单次规划 >25min 超事件熔断；裁剪后规划输入 ~8-10KB，目标 <10min。
    JUDGMENT_TYPES = {"preference", "constraint", "habit", "experience", "lesson", "growth",
                      "belief", "pending", "insight", "issue_note", "user_insight"}
    judgment = [n for n in active if (n.get("type") or "observation") in JUDGMENT_TYPES]
    observations = [n for n in active if (n.get("type") or "observation") == "observation"]
    obs_sorted = sorted(observations,
                        key=lambda n: n.get("updated_at") or n.get("created_at") or "",
                        reverse=True)

    def _render_note(n: dict[str, Any]) -> dict[str, Any]:
        from partner.mind_lab.notes import _note_text
        return {
            "id": n.get("id"), "type": n.get("type"), "status": n.get("status"),
            "confidence": n.get("confidence"),
            "content": _note_text(n.get("content"), 300),
            "gap": str(n.get("gap") or "")[:240],
            "trigger_signal": str(n.get("trigger_signal") or "")[:240],
            "evidence_refs": [str(r)[:100] for r in (n.get("evidence_refs") or [])][:4],
            "source": str(n.get("source") or "")[:160],
            "updated_at": n.get("updated_at") or "",
        }

    rendered_judgment = [_render_note(n) for n in judgment]
    rendered_obs = [_render_note(n) for n in obs_sorted[:30]]
    prompt = (
        "你是 Partner 的轮级规划者（Round Planner）。在每一轮运行开始前，读取下方**判断类笔记账本**"
        "（偏好/约束/习惯/经验/成长/待定项/洞察/问题等全部非忽略、非 observation 笔记），结合上一轮交接"
        "与当前模式，规划**这一轮**要运行的 flow 组合与验收标准。\n"
        "规划要求：\n"
        "1) 目标必须围绕用户核心目标（消息/PDF 用户可读、真实执行、LLM 实质参与、问题闭环修复）；\n"
        "2) flows 从可用 flow 池中选择并给出顺序与每个 flow 的目标/验收；LLM 可判断是否需要组合多个 flow，"
        "以及是否需要在后续运行中调整（软编排思想）；\n"
        "3) 必须给出本轮整体验收标准与**理想停止条件**（LLM 判断什么情况下本轮可以结束）；\n"
        "4) 对每一条 pending 笔记逐一判断：现在是否已具备条件或出现新思路？具备→把对应改进列入本轮 "
        "flows 的 goal/acceptance；不具备→列进 deferred_questions 并保留其 trigger_signal 供以后触发；\n"
        "5) 笔记中未想清楚、需更多资料才能定的问题，列出到 deferred_questions，不强行下结论；\n"
        "6) 输出必须是用户与后续事件都可读的：目标一段话讲清本轮要做什么、为什么。\n"
        "7) 【四性规划（问题79 软编码）】本轮规划必须体现四性，并在 JSON 中输出对应字段：\n"
        "   批判性（critique）：结合笔记账本中上轮/历史 reflect 与监督纠正，明确指出**上轮做得不够或可被质疑的点**"
        "（结论缺对照/样本面窄/方法单一/未独立验证等），本轮规划必须包含对其中至少一个缺陷的直接回应（攻缺陷的具体手段）；\n"
        "   探索性（exploration）：本轮是否安排对外部文献/资料/新方法的检索（检索方向、关键词、要找哪类方法），"
        "有就写入 exploration_plan 并在 flows 中体现 active_learning 或 source 检索；\n"
        "   创新性（innovation）：本轮是否尝试一个**历史未做过**的新方法/新思路（写明与历史做法的差异与预期可观测结果），"
        "有就写入 novel_approach；\n"
        "   坚持性（persistence）：若上轮存在未解缺陷或未探索方向且预算允许，本轮不得重复粗浅动作，"
        "必须规划指向更深的下一轮（攻击缺陷/验证新方法/补齐证据），并在 acceptance_criteria 中写入本轮要达到的"
        "\"不再浅\"的判定标准（例：本轮产物必须包含对照实验/统计检验/跨数据集验证中的至少一项）；"
        "只有批判无新缺口、探索无新方向、且验收全部通过时，stop_conditions 才可写\"收敛完成\"。\n"
        f"当前模式：{mode}\n"
        "【本轮用户请求（唯一目标锚点，不可改写）】\n"
        + (_user_request[:1200] or "（无显式请求）") + "\n"
        "【路由计划（固定骨架，只可细化不可换目标）】\n"
        + ("\n".join(f"- {step}" for step in _route_plan[:8]) if _route_plan else "- （无）") + "\n"
        "硬性要求：goal 与 flows 必须服务上面的用户请求；笔记账本只能用来识别约束、偏好、"
        "待修补缺陷与验证手段，禁止把历史反思、系统内部缺陷修复或自进化议题当成本轮用户目标"
        "（除非用户请求本身就是该主题）。若用户请求与笔记中的 pending/内部改进无关，"
        "本轮不得把内部改进写进 goal/flows。\n"
        f"可用 flow 池：{json.dumps(flow_pool, ensure_ascii=False)}\n"
        f"上一轮交接：{json.dumps(run_context.get('round_handoff') or run_context.get('goal') or {}, ensure_ascii=False)[:1200]}\n"
        "判断类笔记账本（共 " + str(len(judgment)) + " 条，决定本轮判断；问题64:截断 16k→8k 提速 14b prefill）：\n"
        + json.dumps(rendered_judgment, ensure_ascii=False)[:8000] +
        "\n\n近期运行观察（最近 30 条；其余 " + str(len(observations))
        + " 条 observation 仅作统计，不作为判断依据；问题64:截断 4k→2k）：\n"
        + json.dumps(rendered_obs, ensure_ascii=False)[:2000] +
        "\n\n只输出一个 JSON 对象：\n"
        "{\"round\": " + str(round_no) + ", \"mode\": \"" + mode + "\", "
        "\"goal\": \"一段话：本轮核心目标（用户可读）\", "
        "\"flows\": [{\"flow\": \"flow名\", \"goal\": \"该flow本轮目标\", "
        "\"acceptance\": [\"验收标准\"], \"order\": 1}], "
        "\"acceptance_criteria\": [\"本轮整体验收标准\"], "
        "\"stop_conditions\": [\"理想停止条件（LLM判断）\"], "
        "\"critique\": \"上轮/历史最需要修正的缺陷（批判性）\", "
        "\"exploration_plan\": \"本轮要检索的外部方向/关键词，无则空串（探索性）\", "
        "\"novel_approach\": \"本轮要尝试的未做过新方法，无则空串（创新性）\", "
        "\"deferred_questions\": [\"笔记中未想清楚、待更多资料的问题（含对应 pending 的 trigger_signal）\"], "
        "\"notes_consumed\": [\"消费的关键笔记id\"], "
        "\"expected_outputs\": [\"本轮应产出的用户可读成果\"]}"
    )
    raw, usage = call_model(ctx, purpose="round_plan", prompt=prompt)
    try:
        plan = json_object(raw)
    except Exception:
        plan = {"goal": "本轮规划解析失败: " + raw[:300], "flows": [], "acceptance_criteria": [],
                "stop_conditions": [], "deferred_questions": [], "notes_consumed": [],
                "expected_outputs": []}
    plan.setdefault("round", round_no)
    if _user_request:
        plan["user_request"] = _user_request[:1200]
    if _route_plan:
        plan["route_plan"] = _route_plan[:8]
    plan.setdefault("mode", mode)
    plan.setdefault("notes_total", len(active))
    plan.setdefault("planning_ts", time.strftime("%Y-%m-%dT%H:%M:%S"))
    plan["model_usage"] = usage or {}
    # 结构化笔记快照（2026-10-14 D2 分层读取）：规划已精读全量判断类笔记，
    # 后续事件不再重读账本，只读本快照（must 类型全量 + 其余判断类补足到 40 条）。
    must_types = {"preference", "constraint", "habit", "pending"}
    snapshot: list[dict[str, Any]] = []
    for n in judgment:
        if n.get("type") in must_types and (n.get("status") or "open") in (
                "active", "candidate", "open", "progressing"):
            snapshot.append(_render_note(n))
    for n in judgment:
        if len(snapshot) >= 40:
            break
        if not any(s.get("id") == n.get("id") for s in snapshot):
            snapshot.append(_render_note(n))
    plan["notes_snapshot"] = snapshot
    # 落盘本轮预期文档（全局目录，供外层 Supervisor 读取对照）
    plan_dir = ws / SUPERVISION_DIR / "round_plans" / engine_id
    plan_dir.mkdir(parents=True, exist_ok=True)
    path = plan_dir / f"round_{round_no:03d}.json"
    write_json(path, plan)
    # 注入本轮结构化约束到运行上下文：后续事件只读这份约束（分层读取落地），
    # 不再重读全量笔记账本。
    constraint_text = (
        "【本轮规划（round_plan 已精读完整笔记账本后产出）】\n"
        f"本轮目标：{str(plan.get('goal') or '')}\n"
        f"本轮验收标准：{json.dumps(plan.get('acceptance_criteria') or [], ensure_ascii=False)[:800]}\n"
        f"已消费关键笔记：{json.dumps(plan.get('notes_consumed') or [], ensure_ascii=False)[:500]}\n"
        f"本轮待定问题（暂不强行下结论）：{json.dumps(plan.get('deferred_questions') or [], ensure_ascii=False)[:800]}\n"
        "执行要求：当前步骤必须围绕本轮目标与验收推进；涉及用户偏好/长期约束时必须遵守；"
        "open pending 若本轮可落地则落地并更新状态。"
    )
    must_lines = [f"[{s.get('type')}·{s.get('status')}] {str(s.get('content'))[:150]}"
                  for s in snapshot if s.get("type") in ("preference", "constraint", "habit")]
    if must_lines:
        constraint_text += ("\n【必须遵守的偏好/约束/习惯（来自笔记账本）】\n"
                            + "\n".join(must_lines[:12]))
    try:
        ctx.round_plan = plan
        ctx.note_injection = constraint_text
    except Exception:
        pass
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "summary": f"轮级规划完成（round {round_no}）：目标={str(plan.get('goal'))[:120]}；"
                       f"规划 {len(plan.get('flows') or [])} 个 flow",
            "semantic_output": plan}


# ---------------------------------------------------------------------------
# supervise.live_scan — 外层实时监督判定：输入运行快照，LLM 判问题/分级/建议修复
# ---------------------------------------------------------------------------

def live_scan(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Outer-layer live supervision: judge the runtime snapshot collected by the
    Supervisor process, produce a graded problem list with evidence and a
    suggested fix for each, and decide whether each fix is auto-applicable or
    needs the user.

    params: snapshot (dict collected by partner.runtime.supervisor),
    expectations_hint (optional short baseline summary)
    """
    snapshot = params.get("snapshot") if isinstance(params.get("snapshot"), dict) else {}
    if not snapshot:
        return {"ok": True, "status": "completed", "summary": "无运行快照，跳过监督",
                "semantic_output": {"problems": [], "summary": "空快照"}}
    prompt = (
        "你是 Partner 系统最外层的**独立监督者**（Supervisor）。下面是一份真实运行快照"
        "（实例状态/任务状态/节点卡死/轮级预期与实际轨迹/产出情况）。逐项检查运行是否符合预期：\n"
        "1) 实例是否存活、Bot 是否就绪；\n"
        "2) job 是否在推进、节点是否卡死/超时、是否零产出；\n"
        "3) 对照每轮的**预期文档**（goal/flows/acceptance）看实际轨迹与产出是否符合预期；\n"
        "4) 消息/PDF 是否生成、是否用户可读（叙事化、无内部术语）。\n"
        "判定规则：\n"
        "- 每个问题必须引用快照中的原文/状态/时间戳作为证据，禁止臆测；\n"
        "- 分级：critical（实例挂/卡死/零产出）、major（产出不符预期/明显缺口）、"
        "minor（可读性等质量细节）；\n"
        "- 对每个问题给出 diagnosis（LLM 判断的问题）与 fix（建议修复动作：改哪个文件、"
        "派发哪种模式 job、重启哪个实例）；\n"
        "- auto_fix=true 仅当：方向明确、改动低风险、不需要用户拍板；方向类/大改/需用户判断"
        "的写 auto_fix=false；\n"
        "- 快照中带 supervisor_scan=True 标记的 job 属于监督派发的修复任务本身，不得再对它们"
        "派发修复（防递归），只能记录。\n"
        "运行快照：\n" + json.dumps(snapshot, ensure_ascii=False)[:24000] +
        "\n\n只输出一个 JSON 对象：\n"
        "{\"problems\": [{\"severity\": \"critical|major|minor\", \"target\": \"实例02|job_xxx|节点yyy|消息|PDF\", "
        "\"evidence\": \"引用快照原文\", \"diagnosis\": \"LLM 判断的问题\", "
        "\"fix\": \"建议修复动作\", \"auto_fix\": true|false}], "
        "\"summary\": \"一段用户可读总结：这次扫描发现了什么、哪些已自动处理、哪些待用户确认\"}"
    )
    raw, usage = call_model(ctx, purpose="supervisor_inspect", prompt=prompt)
    try:
        value = json_object(raw)
    except Exception:
        value = {"problems": [{"severity": "major", "target": "监督响应",
                               "evidence": raw[:200], "diagnosis": "监督模型响应不可解析",
                               "fix": "重试或人工查看", "auto_fix": False}],
                 "summary": "监督模型响应不可解析"}
    value.setdefault("problems", [])
    value.setdefault("summary", "")
    value["scan_ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    value["model_usage"] = usage or {}
    return {"ok": True, "status": "completed",
            "summary": f"实时监督完成：{len(value['problems'])} 个问题",
            "semantic_output": value}


# ---------------------------------------------------------------------------
# supervise.monitor_judge / supervise.monitor_compose — 外层监控·汇报·自进化
# 一体化环（docs/architecture/outer_monitor_report_loop.md，2026-10-18）。
# monitor_judge 把「增量事件痕迹 + 运行快照 + 最近已发消息 + 聊天记录 +
# 本轮预期」喂给 LLM，输出：该汇报的进展(updates)、该修的问题(problems)、
# 是否/如何发消息(message_plan) 与用户可读总结(summary)。
# monitor_compose 把 updates/problems/message_plan 组织成伙伴口吻的
# 1~3 条用户可读消息（真实优先：只陈述事件与快照中的事实）。
# ---------------------------------------------------------------------------

def _recent_messages_text(ws: Path) -> str:
    """最近已发消息（去重与节拍判断依据），确定性收集。"""
    out_root = ws / "state/application/outbound"
    rows: list[str] = []
    if out_root.is_dir():
        for inst_dir in sorted(out_root.iterdir()):
            if not inst_dir.is_dir():
                continue
            files = sorted(inst_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
            for fp in files:
                try:
                    d = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                rows.append(f"[{inst_dir.name}] {str(d.get('created_at') or '')[:16]} "
                            f"{str(d.get('content') or '')[:200]}")
    return "\n".join(rows[-8:]) or "(暂无已发消息)"


def _chat_context_text(ws: Path, instance: str = "01", limit: int = 6) -> str:
    try:
        from partner.messaging.chat_context import recent_chat
        return recent_chat(str(ws), persona_hint=instance, sender_id="",
                           limit=limit, max_chars=1500) or "(暂无聊天记录)"
    except Exception:
        return "(暂无聊天记录)"


def monitor_judge(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Outer monitor judge: incremental events + snapshot + recent messages +
    chat context + round expectations → updates / problems / message_plan /
    summary.  LLM decides WHAT to report and WHAT to fix; deterministic code
    only collects state and enforces gates.
    """
    incremental = params.get("incremental_events") if isinstance(params.get("incremental_events"), list) else []
    snapshot = params.get("snapshot") if isinstance(params.get("snapshot"), dict) else {}
    quality_gate = params.get("quality_gate") or {}
    ws = Path(str(getattr(ctx, "workspace", "") or getattr(ctx, "workspace_root", "")))
    # (2026-10-22, 问题54-1) 消息优先让路：inbox 有待处理消息（无 .done.json）时
    # 跳过本轮监控推理，把 ollama 锁让给消息分类（P0）。否则 monitor 常驻持锁
    # 会饿死消息分类（实测 message_classify 180s gate_skipped → 占位符）。
    _inbox_dir = ws / "state" / "application" / "inbox"
    try:
        _pending = 0
        if _inbox_dir.is_dir():
            for _p in _inbox_dir.glob("msg_*.json"):
                if not Path(str(_p) + ".done.json").exists():
                    _pending += 1
        # (2026-10-22, 问题54-4) 有活跃 job（running/dispatched/queued）时监控也让路：
        # round_plan/understand 等内层执行 LLM 调用与 monitor judge 抢同一把 ollama 锁，
        # 27b CPU 推理 3-5 分钟/次，monitor 每 3 分钟一 judge 会持续饿死执行节点
        # （实测 round_plan 17 分钟不推进，DirectAPI 460-480s network hung 循环）。
        # job 执行期监控只做确定性收集与消息发送（不启动新推理），job 完成后恢复 judge。
        _active_jobs = 0
        _jobs_dir = ws / "state" / "application" / "jobs"
        if _jobs_dir.is_dir():
            for _jf in _jobs_dir.glob("job_*.json"):
                try:
                    _js = json.loads(_jf.read_text(encoding="utf-8")).get("status", "")
                except Exception:  # noqa: BLE001
                    continue
                if _js in ("running", "dispatched", "queued", "pending"):
                    _active_jobs += 1
        if _pending or _active_jobs:
            _why = f"inbox 有 {_pending} 条待处理消息" if _pending else ""
            if _active_jobs:
                _why = (_why + "；" if _why else "") + f"有 {_active_jobs} 个活跃 job 在执行"
            return {"ok": True, "status": "skipped",
                    "summary": f"本轮监控让路：{_why}（消息分类/执行推理优先）",
                    "semantic_output": {"updates": [], "problems": [],
                                        "message_plan": {"should_send": False,
                                                         "reason": _why + "，监控让路不抢模型"}}}
    except Exception:
        pass
    recent_msgs = str(params.get("recent_messages") or _recent_messages_text(ws))
    chat = str(params.get("chat_context") or _chat_context_text(ws, str(params.get("instance") or "01")))
    plans = params.get("round_plans") or []
    if not incremental and not snapshot:
        return {"ok": True, "status": "completed", "summary": "无运行痕迹，跳过监控",
                "semantic_output": {"updates": [], "problems": [], "message_plan": {"should_send": False,
                "reason": "no activity"}, "summary": "当前无运行活动"}}
    inc_view = []
    _tail = incremental[-25:]
    _key, _rest = [], []
    for ev in _tail:
        etype = str(ev.get("event_type") or "")
        status = str(ev.get("status") or "")
        if etype in ("cycle.finish", "project.finish", "active_learning.finish",
                     "improvement.finish", "metrics.token_aggregate",
                     "delivery.send_text", "delivery.send_pdf") or status in ("completed", "failed"):
            _key.append(ev)
        else:
            _rest.append(ev)
    for ev in (_key + _rest)[:10]:
        inc_view.append({"node": ev.get("node_id"), "event": ev.get("event_type"),
                         "status": ev.get("status"), "job": ev.get("job_id"),
                         "at": str(ev.get("at") or ev.get("ts") or "")[:19],
                         "content": _event_content_text(ev)})
    snap_view = {"instances": snapshot.get("instances"), "jobs": [
        {k: j.get(k) for k in ("job_id", "status", "flow_type", "title", "current_event",
                               "node_idle_s", "node_stalled")} for j in (snapshot.get("jobs") or [])],
        "outputs": snapshot.get("outputs")}
    plan_view = [{"engine": p.get("engine"), "round": p.get("round"), "goal": p.get("goal"),
                  "acceptance": p.get("acceptance_criteria") or []} for p in plans[-2:]]
    # Input trimming: a large prompt on a slow local backend (qwen2.5:7b @ ~10
    # tok/s) reliably exceeds the supervisor deadline and degrades monitor_judge
    # to an empty verdict (summary="", problems=[]) which then forces the canned
    # template message.  Keep the LLM's input small and focused; the judge only
    # needs the latest traces, not full chat history.
    chat_trimmed = chat[-400:]
    recent_trimmed = recent_msgs[-300:]
    qgate = quality_gate if isinstance(quality_gate, dict) else {}
    qg_problems = qgate.get("problems") or []
    qg_text = "（无）" if not qg_problems else json.dumps(
        [{k: p.get(k) for k in ("severity", "target", "diagnosis", "fix")}
         for p in qg_problems], ensure_ascii=False)[:600]
    prompt = (
        "你是 Partner 系统最外层的**监控与汇报者**（Monitor），同时负责发现需要修复的问题。"
        "你的职责：\n"
        "1) 从**增量事件痕迹**中判断：哪些进展值得向用户汇报（节点完成/产物产出/流程里程碑/"
        "失败异常），为每条给出\"用给用户看的话怎么说\"；\n"
        "2) 从**运行快照**中判断：实例是否存活、job 是否推进、节点是否卡死/超时、是否零产出，"
        "对照**本轮预期**（goal/acceptance）找不符合预期的问题；\n"
        "3) 决定**本次要不要发消息**：有新的值得汇报的进展/异常→发；与最近已发消息重复、"
        "或距上次汇报太近且无新情况→不发。判断依据：最近已发消息 + 聊天记录 + 增量。"
        "**持续状态去重**：像\"bot 未就绪/进程存活但未就绪\"这类没有变化的持续状态，若最近已发消息"
        "已提过，problems 中不要重复列出；只有状态发生实质变化（恢复/恶化/新增问题）才列。"
        "**无新进展不发**：增量事件里没有新的实质内容（节点完成/产物/里程碑/失败），problems 也没有"
        "新签名时，message_plan.should_send 必须为 false；宁可沉默，不要发\"没有新进展但持续关注\"式噪音。\n"
        "4) 问题分级并判断是否可自动修复（auto_fix=true 仅当方向明确、改动低风险、不需用户拍板；"
        "方向类/大改/需用户判断→auto_fix=false）。快照中 supervisor_scan=True 的 job 是监督派发的"
        "修复任务本身，不得再对它们派发修复。\n"
        "8) **投递质量审计**：下面\"确定性质量审计\"段落是代码已确认的硬事实（受理回执重复投递/"
        "PDF 附件未投递/消息与执行产物矛盾）。对每条：确认分级，细化 fix（指向具体代码位置与做法），"
        "并保持 auto_fix 判定与质量门一致（Q1/Q3 明确低风险可自动修；Q4 需要更多判断则 auto_fix=false）；"
        "不要因为质量问题已由质量门报出就从 problems 里删除——它们必须保留并进入派发。\n"
        "9) **深度与优化审计（LLM 实时增量价值）**：除\"问题\"外，识别增量事件中的**改进机会**写入 improvements：\n"
        "   - 浅迭代信号：job 完成但 execute 无真实命令回执/无产物；多轮迭代中轮与轮之间无实质新证据"
        "（同样的说法/同样的指标/没有新实验）；reflect/continuation 输出模板化、缺少批判性缺陷或新方法；\n"
        "   - 可优化点：某节点重复空转、某 flow 路径可以更短、消息缺少过程/状态/总结之一、检索未真正使用；\n"
        "   每条 improvement 给 {target, what, why, suggestion}。improvements 不派发修复 job，"
        "只记录（pending note + issues.md），供下一轮 round_plan 消费——是\"软改进\"不是硬派发。\n"
        "5) 当增量事件中出现 job 完成（cycle.finish / 某 job 状态变为 completed）时，本次**必须发最终总结消息**："
        "message_plan.should_send=true，points 至少包含：该任务做了什么、最终结果/产物、PDF 报告是否已生成；"
        "summary 用一段用户可读的话总结这次任务的完整结果（做了什么、产出了什么、有什么遗留问题），"
        "并明确提示 PDF 报告已生成。\n"
        "7) **消息三段式（对齐豆包 agent）**：每条消息按\"**过程 → 状态 → 总结**\"组织——"
        "先讲**过程内容**（这个任务/节点实际做了什么动作、读了哪些来源、得到什么结论/产出，来自增量事件的 content 字段），"
        "再讲**状态**（推进到哪一步、还剩什么、有无异常），最后**总结**（这一段的结论或下一步）。"
        "禁止只写\"系统运行正常/流程节点正常流转\"这类空话——content 字段里有真实内容就用它讲。\n"
        "6) 有实质推进但未完成（新 job 启动、任务进入新阶段、修复任务运行中、回归测试推进）时，"
        "应该发简短进展消息（should_send=true），不要因为\"还没最终成果\"就不发；"
        "summary 只描述实际发生的事实（哪个任务推进/完成/失败、产出了什么），"
        "**禁止写入\"本次不发送消息\"\"无需汇报\"\"没有新进展\"这类元判断词**——那是你的内部结论，不是汇报内容。\n"
        "真实性原则：只陈述增量事件/快照中的事实，禁止编造\"正在做/已完成\"；消息面向用户，"
        "禁止路径/哈希/机制词。\n"
        "**summary 硬约束**：summary 里的每一个论断都必须能在上面\"增量事件痕迹\"或\"运行快照\"字段中"
        "找到原文依据。以下表述一律禁止：\"通道确认正常\"\"正在整理\"\"正在归因\"\"尚未重试\"\"将\"\"待\""
        "\"如果…就\"——除非增量/快照原文里明确写了对应动作。没有依据的内容不要写进 summary。\n"
        "**updates 强制**：凡增量事件中有值得汇报的实质推进（节点完成/新产物/阶段变化/修复任务进展），"
        "必须写进 updates（含 evidence 原文），不能只塞进 summary——compose 依赖 updates 来组织消息。\n"
        "聊天记录：\n" + chat_trimmed +
        "\n\n最近已发消息（去重与节拍依据）：\n" + recent_trimmed +
        "\n\n本轮预期：\n" + json.dumps(plan_view, ensure_ascii=False)[:400] +
        "\n\n确定性质量审计（代码硬事实，problems 必须保留并细化）：\n" + qg_text +
        "\n\n增量事件痕迹（本次新增，content=该节点真实产出/结论/动作的用户可读摘要）：\n" + json.dumps(inc_view, ensure_ascii=False)[:1400] +
        "\n\n运行快照：\n" + json.dumps(snap_view, ensure_ascii=False)[:600] +
        "\n\n只输出一个 JSON 对象：\n"
        "{\"updates\": [{\"what\": \"哪个任务/流程/节点完成了什么\", \"kind\": \"progress|artifact|milestone|failure\", "
        "\"evidence\": \"事件原文\", \"user_text_hint\": \"用给用户看的话怎么说\"}], \n"
        "  \"problems\": [{\"severity\": \"critical|major|minor\", \"target\": \"实例02|job_xxx|节点yyy|消息|PDF\", "
        "\"evidence\": \"快照原文\", \"diagnosis\": \"问题判断\", \"fix\": \"建议修复动作\", \"auto_fix\": true|false}], \n"
        "  \"improvements\": [{\"target\": \"job_xxx|节点yyy|消息|flow\", \"what\": \"改进点\", "
        "\"why\": \"为什么值得改\", \"suggestion\": \"具体建议（软改进，不派发修复）\"}], \n"
        "  \"message_plan\": {\"should_send\": true|false, \"reason\": \"发/不发的原因\", "
        "\"urgency\": \"low|medium|high\", \"points\": [\"这条消息的要点\"]}, \n"
        "  \"summary\": \"一段用户可读总结：这次扫描的运行状态\"}"
    )
    raw, usage = call_model(ctx, purpose="supervise_monitor_judge", prompt=prompt)
    try:
        value = json_object(raw)
    except Exception:
        # (2026-10-19) 监控模型响应不可解析时保持沉默：宁可本轮不发消息，也
        # 绝不降级成“仍在推进”僵尸模板（用户已多次判其为噪音）。下一次扫描
        # 会重试，真正的新进展不会被永久吞掉。
        value = {"updates": [], "problems": [], "summary": "",
                "message_plan": {"should_send": False, "reason": "监控模型响应不可解析，保持沉默待下轮重试",
                                 "urgency": "low"}}
    value.setdefault("updates", [])
    value.setdefault("problems", [])
    value.setdefault("improvements", [])
    value.setdefault("message_plan", {"should_send": False, "reason": "no plan", "urgency": "low"})
    value.setdefault("summary", "")
    # (2026-10-19) LLM may emit null for these keys; normalize so callers
    # never treat "no plan" as "send because there are events".
    if not isinstance(value.get("updates"), list):
        value["updates"] = []
    if not isinstance(value.get("problems"), list):
        value["problems"] = []
    if not isinstance(value.get("improvements"), list):
        value["improvements"] = []
    if not isinstance(value.get("message_plan"), dict):
        value["message_plan"] = {"should_send": False, "reason": "no plan", "urgency": "low"}
    value["scan_ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    value["model_usage"] = usage or {}
    return {"ok": True, "status": "completed",
            "summary": f"监控判定完成：{len(value['updates'])} 条进展、{len(value['problems'])} 个问题",
            "semantic_output": value}


def monitor_compose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Turn monitor_judge output into 1-3 partner-toned, user-readable messages.

    Truth-first: only facts from updates/problems/summary; never invent.  The
    caller (supervisor process) handles delivery gating; this Event only
    composes text.
    """
    value = params.get("judge") if isinstance(params.get("judge"), dict) else {}
    updates = value.get("updates") or []
    problems = value.get("problems") or []
    plan = value.get("message_plan") or {}
    summary = str(value.get("summary") or "")
    should_send = bool(plan.get("should_send")) if plan.get("should_send") is not None else bool(updates or problems)
    if not should_send:
        return {"ok": True, "status": "completed", "summary": "按监控判定本轮不发消息",
                "semantic_output": {"messages": [], "sent": False,
                                    "reason": str(plan.get("reason") or "no need")}}
    recent = str(params.get("recent_messages") or "")
    facts_view = {
        "summary": summary[:600],
        "updates": [{k: u.get(k) for k in ("what", "kind", "user_text_hint", "evidence")} for u in updates[-10:]],
        "problems": [{k: p.get(k) for k in ("severity", "target", "diagnosis", "fix")} for p in problems[-6:]],
        "message_points": plan.get("points") or [],
    }
    prompt = (
        "你是 Partner 的伙伴，负责把运行情况以**人的口吻**汇报给负责人（中文，网页消息）。\n"
        "要求：\n"
        "1) 先讲用户关心的：任务在做什么/做到哪一步/有什么新产出或异常/下一步；\n"
        "2) 若查阅了外部资料，说明看了哪些来源、它们讲什么；\n"
        "3) 只允许使用给定事实，禁止编造；禁止路径/哈希/函数名/机制词；\n"
        "4) 1~3 条消息，每条 ≤300 字，口语自然、像人在汇报，不要编号列表与结构化字段；\n"
        "5) 若最近已发消息里已经说过同样的结论，不要原样重复，只补充新进展或明确指出\"没有新进展\"；\n"
        "6) 有需要用户确认的问题（auto_fix=false 或 direction 类），明确问出来。\n"
        "7) 若 judge 标记这是某 job 完成后的**最终总结**（增量含 cycle.finish / completed，或 message_plan.points 提及结果与 PDF）："
        "消息要像人做完一件事后向负责人汇报——先讲做了什么、得到什么结果/产物，再讲 PDF 报告已生成（附件），"
        "最后讲遗留问题或下一步；不要罗列过程步骤，不要含路径/哈希/机制词；"
        "若 judge 的 summary 已给完整总结，可直接润色为口语化汇报。\n"
        "7b) **消息三段式（对齐豆包 agent）**：每条消息按\"**过程 → 状态 → 总结**\"组织——"
        "先讲**过程内容**（这次实际做了什么动作、读了哪些来源、得到什么结论/产出，来自\"本次运行事实\"的 "
        "updates[].what / user_text_hint / evidence），再讲**状态**（推进到哪一步、有无异常），"
        "最后**总结**（结论或下一步）。有具体内容就讲具体内容，禁止退化成\"系统运行正常\"式空话。\n"
        "8) **证据硬约束**：只能描述\"本次运行事实\"字段中真实出现的动作、状态和结论。"
        "禁止声称任何未在事实中出现的事（如\"已确认消息通道畅通\"\"将触发就绪探测\"\"正在检查\"\"已修复\""
        "——除非事实字段里确实有对应证据）。没有把握就只讲事实字段里有的；宁可少说，不要编造。\n"
        "9) **禁止元描述**：消息里不得出现\"本次不发送消息\"\"无需汇报\"\"没有新进展\"\"本次扫描\""
        "\"待观察\"这类内部判断词——它们是监控内部结论，不是给用户的汇报内容。"
        "如果确实没有新事实，这条消息本来就不该由你产出。\n"
        "10) **禁止承诺与预测**：不得写\"我会/我将/接下来会/如果…就/确保/确认正常\"这类未来承诺或"
        "无证据结论——只汇报已经真实发生的事；没有发生的事不要承诺会发生。\n"
        "最近已发消息：\n" + recent[-1500:] +
        "\n\n本次运行事实：\n" + json.dumps(facts_view, ensure_ascii=False)[:5000] +
        "\n\n只输出一个 JSON 对象：{\"messages\": [\"第1条\", \"第2条\"], \"note\": \"组织说明\"}"
    )
    raw, usage = call_model(ctx, purpose="supervise_monitor_compose", prompt=prompt)
    try:
        out = json_object(raw)
    except Exception:
        out = {"messages": [summary[:300]] if summary else [], "note": "解析失败"}
    messages = []
    _degenerate = ("没有新进展", "无新进展", "暂无新", "本次不发送", "无需汇报", "无需立即",
                   "整体运行平稳", "暂无需要立即", "正在整理", "正在归因", "正在检查",
                   "待观察", "待验证", "通道确认正常", "已确认通道", "尚未重试",
                   "我会", "我将", "接下来会", "如果一切", "已确认", "确认正常")
    for m in (out.get("messages") or []):
        m = str(m).strip()[:300]
        if not m or len(m) < 8:
            continue
        if any(w in m for w in _degenerate):
            continue
        messages.append(m)
    return {"ok": True, "status": "completed", "summary": f"汇报消息已组织：{len(messages)} 条",
            "semantic_output": {"messages": messages, "sent": bool(messages),
                                "note": str(out.get("note") or "")[:200],
                                "model_usage": usage or {}}}


DEFINITIONS = [
    EventDefinition("supervise.expectations_load", "evolution",
                    "加载可动态更新的期望基线（看哪些方面、具体预期）", expectations_load),
    EventDefinition("supervise.snapshot", "evolution",
                    "对一类回归产物全文逐项监督，LLM 对照期望给出 verdict 与 gap", snapshot,
                    execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.synthesize", "evolution",
                    "汇总全部监督快照为维度级差距报告", synthesize,
                    execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.expectations_update", "evolution",
                    "监督发现新方面时 LLM 起草并写回期望文档（version+1）", expectations_update,
                    execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.objective_plan", "evolution",
                    "LLM 依差距清单制定改进计划供设计/修复使用", objective_plan,
                    execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.route_plan", "evolution",
                    "LLM 从共享事件/flow 池组装下一步路线（监督子流/内联修复/停止）", route_plan,
                    execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.route_dispatch", "evolution",
                    "按 LLM 组装路线投递监督子流程或决定内联修复/停止", route_dispatch,
                    execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.issue_select", "evolution",
                    "把监督差距转为设计阶段 selected_issue（供修复）", issue_select,
                    execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.round_plan", "evolution",
                    "轮级规划：读完整笔记，LLM 规划本轮 flow 组合并落盘本轮预期文档",
                    round_plan, execution_method="llm", timeout_seconds=2400),
    EventDefinition("supervise.live_scan", "evolution",
                    "外层实时监督：输入运行快照，LLM 判问题/分级/建议修复/是否自动派发",
                    live_scan, execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.monitor_judge", "evolution",
                    "外层监控判定：增量事件+快照+聊天记录+最近消息+预期 → updates/problems/message_plan",
                    monitor_judge, execution_method="llm", timeout_seconds=900),
    EventDefinition("supervise.monitor_compose", "evolution",
                    "把监控判定组织成伙伴口吻的用户可读汇报消息",
                    monitor_compose, execution_method="llm", timeout_seconds=900),
]
