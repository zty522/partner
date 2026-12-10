"""Mind Notes Events: recall (inject), judge (write/discriminate), promote (upgrade/close).

These are the three LLM-driven doors of the unified note store
(``partner/memory/notes.py``).  Every durable, LLM-usable memory enters,
is used, or leaves through one of these events, so the whole note system has
exactly three prompt contracts instead of scattered one-off memory writes.
"""
from __future__ import annotations

from typing import Any
import json

from partner.event_fabric.catalog import EventDefinition
from partner.mind_lab.notes import NOTE_TYPES, NoteStore, notes_injection
from partner.events._llm import call_model, json_object
class SimpleNamespace:
    """Minimal namespace for rendering injection text in fallbacks/tests."""
    def __init__(self, run_context: dict[str, Any] | None = None):
        self.run_context = run_context or {}


def _workspace(ctx: Any) -> str:
    return str(getattr(ctx, "workspace", "") or getattr(ctx, "workspace_root", ""))


def _inject_into(ctx: Any, injection: str) -> None:
    try:
        ctx.note_injection = injection
    except Exception:
        pass


# ---------------------------------------------------------------------------
# notes.recall — read + inject
# ---------------------------------------------------------------------------

def notes_recall(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Recall relevant notes + open pending and inject them into the run context.

    Params:
      query: str        — semantic recall query (task description / goal)
      types: list[str]  — restrict to these note types (default: all)
      statuses: list[str] — restrict statuses (default: non-dismissed)
      limit: int        — max notes returned
      inject: bool      — whether to write the rendered injection into ctx
    """
    store = NoteStore(_workspace(ctx))
    query = str(params.get("query") or "")
    if not query:
        # Planner-context recall: when no explicit query is given, recall
        # against the run goal so preferences/pending/issues relevant to this
        # task surface into the planner prompt.
        rc = params.get("run_context") or {}
        if isinstance(rc, dict):
            query = str(rc.get("goal") or rc.get("original_request") or "")[:200]
        if not query:
            query = str(params.get("request") or getattr(ctx, "request", "") or "")[:200]
    # 默认只在判断类笔记中召回（2026-10-14 修复）：observation 曾占账本 99%，
    # 把 preference/pending/lesson 等关键记忆挤出召回名额。observation 单独限量返回。
    JUDGMENT_TYPES = {"preference", "constraint", "habit", "experience", "lesson", "growth",
                      "belief", "pending", "insight", "issue_note", "user_insight"}
    types = params.get("types")
    if types:
        types = list(types) if isinstance(types, list) else [types]
    else:
        types = list(JUDGMENT_TYPES)
    statuses = params.get("statuses") or ["active", "candidate", "open", "progressing",
                                          "confirmed", "adopted", "fixed", "recorded"]
    # 判断类笔记全量召回（2026-10-15 浓缩后体积可控）：不召回部分、不砍内容，
    # 全部判断类 + pending 进上下文；observation 单独按项目聚合（见下）。
    limit = max(16, min(2000, int(params.get("limit") or 2000)))
    project_id = str(params.get("project_id") or getattr(ctx, "project_id", "") or "")
    notes = store.recall(query=query, types=types, statuses=statuses,
                         limit=limit, project_id=project_id)
    # 硬约束（preference/constraint/habit）必须带出：不依赖关键词召回，
    # 保证"必须遵守"的约束一定进上下文。
    hard_all = store.recall(query=query, types=["preference", "constraint", "habit"],
                            statuses=["active"], limit=2000, project_id=project_id)
    seen = {n.get("id") for n in notes}
    for h in hard_all:
        if h.get("id") not in seen:
            notes.append(h)
            seen.add(h.get("id"))
    pending = store.pending_open(limit=200)
    # 近期运行观察限量（单独字段，不占召回名额，不作为判断依据）
    recent_obs = [n for n in store.list_all()
                  if (n.get("type") or "") == "observation"
                  and (n.get("status") or "open") != "dismissed"][:8]
    injection = ""
    _em = ""
    _kt = ""
    _rc = ""
    _tiers: dict[str, int] = {}
    if params.get("inject", True):
        fake = SimpleNamespace(run_context={"note_injection": {
            "notes": notes, "pending": pending}})
        injection = notes_injection(fake)
        # B1（情景记忆通道）：追加真实执行过的相似场景片段（可复用动作/教训）。
        from partner.evolution.episodic_memory import injection as em_injection
        _em = em_injection(_workspace(ctx), query, 3)
        # B4（知识分级）：对召回判断类笔记按 T1-T4 分级注入，低等级显式标注待验证。
        from partner.evolution.knowledge_tiering import tiered_inject, tier_counts
        _kt = tiered_inject([n for n in notes if (n.get("type") or "") != "observation"], 2500)
        # F1（WALL-E 规则压缩注入，arXiv 2410.07484）：对召回规则类笔记按
        # 最大覆盖剪枝——只注入覆盖最多失败/失配场景的紧凑主规则集，冗余规则
        # 省略（agent 推理只需少数主规则，而非冗长轨迹/全量规则缓冲）。
        from partner.evolution.rule_compression import inject as rc_inject
        _rc_rules = [n for n in notes if (n.get("type") or "") in ("insight", "lesson", "experience")]
        _rc_scenes = [str(p.get("content") or "") for p in pending] + \
                     [str(n.get("content") or "") for n in recent_obs]
        _rc = rc_inject(_rc_rules, _rc_scenes, 4)
        if _em or _kt or _rc:
            injection = (injection + "\n" if injection else "") + "\n".join(
                [p for p in (_em, _kt, _rc) if p])
        _tiers = tier_counts(notes)
        _inject_into(ctx, injection)
    semantic = {
        "notes": notes,
        "pending": pending,
        "recent_observations": recent_obs,
        "injection": injection,
        "note_stats": store.stats(),
        "episodic_injected": bool(_em),
        "tier_counts": dict(_tiers),
        "rule_compressed": bool(_rc),
    }
    return {"ok": True, "status": "completed", "semantic_output": semantic,
            "summary": f"召回 {len(notes)} 条相关笔记、{len(pending)} 条待定项",
            "evidence_refs": [n.get("id", "") for n in notes if n.get("id")]}


# ---------------------------------------------------------------------------
# notes.judge — read external/round content, discriminate, write
# ---------------------------------------------------------------------------

def _aggregate_items(params: dict[str, Any]) -> list[dict[str, Any]]:
    """Aggregate distilled points from upstream flow outputs (read/synthesize).

    read.borrowable_cards and synthesize.findings become judge candidates.
    """
    items = list(params.get("items") or [])
    if items:
        return items
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    for name in ("read", "source_read"):
        row = outputs.get(name)
        if not isinstance(row, dict):
            continue
        so = row.get("semantic_output") if isinstance(row.get("semantic_output"), dict) else {}
        for card in so.get("borrowable_cards") or []:
            if not isinstance(card, dict):
                continue
            core = str(card.get("core_idea") or "").strip()
            method = str(card.get("key_method") or "").strip()
            content = core or method
            if not content:
                continue
            if core and method:
                content = f"{core}（方法：{method[:120]}）"
            items.append({
                "content": content,
                "source": str(card.get("source_url") or ""),
                "title": str(card.get("source_title") or ""),
                "transfer_points": card.get("transfer_points") or [],
                "limitations": str(card.get("limitations") or ""),
            })
    synth = outputs.get("synthesize")
    if isinstance(synth, dict):
        so = synth.get("semantic_output") if isinstance(synth.get("semantic_output"), dict) else {}
        for finding in so.get("findings") or []:
            text = str(finding.get("text") or finding.get("content") or finding) if isinstance(finding, dict) else str(finding)
            text = text.strip()
            if not text:
                continue
            items.append({"content": text,
                          "source": str(finding.get("source") or "") if isinstance(finding, dict) else ""})
    # learning_improvement_cycle: local_ideas → judge candidates
    for name in ("local_ideas", "local_read", "read_local"):
        row = outputs.get(name)
        if not isinstance(row, dict):
            continue
        so = row.get("semantic_output") if isinstance(row.get("semantic_output"), dict) else {}
        for idea in so.get("ideas") or []:
            if not isinstance(idea, dict):
                continue
            title = str(idea.get("title") or "").strip()
            gap = str(idea.get("partner_gap") or "").strip()
            hypothesis = str(idea.get("hypothesis") or "").strip()
            content = title or gap or hypothesis
            if not content:
                continue
            parts = [p for p in (title, gap, hypothesis) if p]
            items.append({
                "content": "；".join(parts)[:300],
                "source": str((idea.get("source_basis") or [""])[0]) if idea.get("source_basis") else "",
                "experiment": str(idea.get("minimal_experiment") or ""),
                "expected_effect": str(idea.get("expected_effect") or ""),
            })
    return items


def notes_judge(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """LLM discrimination of distilled points: act now / record note / dismiss.

    Params:
      items: list[dict] — distilled points from external reading or a round,
                          each with content/source (and optionally core_idea,
                          method, claims, url).  Defaults to aggregating
                          read.borrowable_cards + synthesize.findings.
      context: str      — optional extra context (current problem list, goal)
      default_record: bool — record_note default for low-confidence items
    """
    items = _aggregate_items(params)
    if not items:
        return {"ok": True, "status": "completed",
                "semantic_output": {"action_now": [], "recorded": [], "dismissed": []},
                "summary": "没有可判别的提炼点"}
    context = str(params.get("context") or "")
    raw, usage = call_model(ctx, purpose="notes_judge", prompt=(
        "你是 partner 的笔记判别器。对每一条提炼点做三分类：\n"
        "  action_now = 已经想清楚、确定要落地的改进（直接进入落地链）\n"
        "  record_note = 有价值但还没想清楚/资料少/风险高，先记入笔记库（必须给出 gap 和 trigger_signal）\n"
        "  dismiss = 无价值、重复或已被证伪（给出理由）\n"
        "硬约束：逐条精读原文，禁止凭标题猜；区分 事实/观点/可借鉴方法；"
        "不确定一律 record_note，不硬改不硬激活；每条必须有可追溯 source；"
        "不把一次成功变永久能力，不把用户偏好当业务事实。\n"
        "【浓缩写入标准】content 必须是 ≤200 字符的要点式中文：保留 症状/问题、根因或方案、"
        "涉及的测试或代码位置（如有），禁止粘贴原始 JSON/长文本、禁止流水账。\n"
        "只输出 JSON：{\"items\":[{\"index\":0,\"decision\":\"action_now|record_note|dismiss\","
        "\"note_type\":\"pending|insight|lesson|issue_note|user_insight|belief\","
        "\"content\":\"≤200字符要点式核心内容\",\"confidence\":0.0,\"gap\":\"为什么现在不改/不激活\","
        "\"trigger_signal\":\"将来什么信号下升级\",\"evidence_refs\":[\"可追溯引用\"],\"reason\":\"理由\"}]}\n"
        "附加上下文（当前问题/目标，可选）：\n" + (context[:2000] if context else "（无）")
        + "\n待判别提炼点：\n"
        + json.dumps(items, ensure_ascii=False)[:40000]
    ))
    value = json_object(raw)
    rows = value.get("items") or []
    store = NoteStore(_workspace(ctx))
    action_now, recorded, dismissed = [], [], []
    for row in rows:
        try:
            idx = int(row.get("index") or 0)
        except (TypeError, ValueError):
            idx = 0
        item = items[idx] if 0 <= idx < len(items) else {}
        decision = str(row.get("decision") or "record_note")
        note_type = str(row.get("note_type") or "pending")
        content = str(row.get("content") or item.get("content") or "").strip()
        source = str(item.get("source") or item.get("url") or item.get("title") or "")
        evidence = [str(ref) for ref in (row.get("evidence_refs") or [])
                    if str(ref).strip()] or ([source] if source else [])
        if decision == "action_now":
            action_now.append({"content": content, "source": source,
                               "confidence": float(row.get("confidence") or 0.0),
                               "reason": str(row.get("reason") or "")})
        elif decision == "dismiss":
            dismissed.append({"content": content,
                              "reason": str(row.get("reason") or "")})
        else:
            try:
                note = store.append(note_type, {
                    "content": content,
                    "source": source,
                    "confidence": float(row.get("confidence") or 0.4),
                    "gap": str(row.get("gap") or ""),
                    "trigger_signal": str(row.get("trigger_signal") or ""),
                    "evidence_refs": evidence,
                    "project_id": str(params.get("project_id") or getattr(ctx, "project_id", "") or ""),
                })
                recorded.append(note)
            except Exception as exc:
                dismissed.append({"content": content, "reason": f"record failed: {str(exc)[:120]}"})
    semantic = {"action_now": action_now, "recorded": recorded, "dismissed": dismissed,
                "note_stats": store.stats()}
    return {"ok": True, "status": "completed", "semantic_output": semantic,
            "summary": f"判别 {len(rows)} 条：{len(action_now)} 落地、{len(recorded)} 记笔记、{len(dismissed)} 丢弃",
            "evidence_refs": [n.get("id", "") for n in recorded if n.get("id")],
            "token_usage": usage}


# ---------------------------------------------------------------------------
# notes.promote — upgrade / close based on new evidence
# ---------------------------------------------------------------------------

def notes_promote(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """LLM promotion scan over open notes (pending/insight/lesson/issue_note).

    Params:
      note_ids: list[str] — target ids (default: all open pending + candidate insights)
      evidence: str       — new evidence / this round's outcomes to judge against
      evidence_sources: list[str] — node ids whose outputs are merged into evidence
                            (default []) — resolved from params.flow_outputs
    """
    from partner.routing import is_quick
    if is_quick(params):
        return {"ok": True, "status": "completed",
                "semantic_output": {"promoted": [], "kept": [], "dismissed": [],
                                    "skipped": True,
                                    "reason": "quick profile: no LLM promotion scan"},
                "summary": "quick 档跳过笔记晋升扫描（确定性流程）"}
    store = NoteStore(_workspace(ctx))
    note_ids = params.get("note_ids") or None
    if note_ids is None:
        # Research/Q&A turns consume external content; they do not produce
        # project-side evidence that should promote the project note ledger.
        # Running an LLM promotion scan here is unrelated work (and can be slow
        # when the ledger is large), so only project rounds without a research
        # intent promote notes implicitly.
        contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
        if contract.get("research_intent"):
            return {"ok": True, "status": "completed",
                    "semantic_output": {"promoted": [], "kept": [], "dismissed": [],
                                        "skipped": True,
                                        "reason": "research turn: no project note promotion"},
                    "summary": "研究/问答轮不触发项目笔记晋升（确定性跳过）"}
    if note_ids:
        targets = [store.by_id(nid) for nid in note_ids]
        targets = [n for n in targets if n]
    else:
        targets = [n for n in store.list_all()
                   if n.get("type") in {"pending", "insight", "lesson", "issue_note"}
                   and n.get("status") in {"open", "candidate", "progressing"}]
    if not targets:
        return {"ok": True, "status": "completed",
                "semantic_output": {"promoted": [], "kept": [], "dismissed": []},
                "summary": "没有待升级的笔记"}
    evidence = str(params.get("evidence") or "")
    sources = params.get("evidence_sources") or []
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    if sources and not evidence:
        chunks = []
        for nid in sources:
            out = outputs.get(nid) or {}
            semantic = out.get("semantic_output")
            if isinstance(semantic, dict):
                chunks.append(f"[{nid}] {json.dumps(semantic, ensure_ascii=False)[:1500]}")
            else:
                chunks.append(f"[{nid}] {str(semantic or out.get('summary') or '')[:1500]}")
        evidence = "\n".join(chunks)
    raw, usage = call_model(ctx, purpose="notes_promote", prompt=(
        "你是 partner 的笔记晋升官。判断下列 open 笔记是否可以被本轮新证据升级、保持或关闭。\n"
        "规则：\n"
        "  promote = 新证据充分且明确（复用 partner 的验证门槛：growth 需真实改善+匹配实验；"
        "habit 需 >=2 个不同 flow 的已验证成果；pending 需资料/验证齐备可落地；issue_note 已修复）\n"
        "  keep = 证据仍不足，保持 open（可以补充 gap/trigger_signal）\n"
        "  dismiss = 无关、重复、过期或被证伪（必须给理由）\n"
        "硬约束：没有充分新证据不得 promote；笔记不等于已验证事实；promote 必须引用 evidence_refs。\n"
        "本轮新证据：\n" + (evidence[:3000] if evidence else "（本轮无新增证据摘要）")
        + "\n待判断笔记：\n"
        + json.dumps(targets, ensure_ascii=False)[:40000]
        + "\n只输出 JSON：{\"items\":[{\"id\":\"\",\"decision\":\"promote|keep|dismiss\","
          "\"status\":\"\",\"reason\":\"\"}]}"
    ))
    value = json_object(raw)
    store = NoteStore(_workspace(ctx))
    promoted, kept, dismissed = [], [], []
    for row in value.get("items") or []:
        nid = str(row.get("id") or "")
        decision = str(row.get("decision") or "keep")
        reason = str(row.get("reason") or "")
        target = store.by_id(nid) if nid else None
        if target is None:
            continue
        note_type = target.get("type", "pending")
        spec = NOTE_TYPES.get(note_type, {})
        promote_to = spec.get("promote_to") or "resolved"
        if decision == "promote":
            updated = store.replace(nid, {"status": promote_to,
                                          "reason": reason or "promoted by evidence"})
            promoted.append(updated)
        elif decision == "dismiss":
            updated = store.replace(nid, {"status": "dismissed",
                                          "reason": reason or "dismissed"})
            dismissed.append(updated)
        else:
            kept.append(target)
    # D2 消费回执：把本轮实际消费（规划时 notes_consumed + recall 召回的笔记）
    # 记录进笔记库，供消费追踪与"未被消费的笔记"检测。
    consumed_ids: list[str] = []
    flow_outputs = outputs
    for probe in ("round_plan", "notes_recall", "recall"):
        node_out = flow_outputs.get(probe) or {}
        sem = node_out.get("semantic_output") if isinstance(node_out, dict) else None
        if isinstance(sem, dict):
            consumed_ids.extend(str(i) for i in (sem.get("notes_consumed") or []))
            consumed_ids.extend(str(r) for r in (sem.get("evidence_refs") or []))
            for n in (sem.get("notes") or []):
                if isinstance(n, dict) and n.get("id"):
                    consumed_ids.append(str(n.get("id")))
    consumed_ids = list(dict.fromkeys(nid for nid in consumed_ids if nid))
    receipt = store.record_consumption(
        consumed_ids,
        flow_id=str(getattr(ctx, "flow_id", "") or ""),
        job_id=str(getattr(ctx, "job_id", "") or ""),
        effect=("promote scan: %d promoted, %d kept, %d dismissed"
                % (len(promoted), len(kept), len(dismissed))))
    semantic = {"promoted": promoted, "kept": kept, "dismissed": dismissed,
                "note_stats": store.stats(), "notes_consumed": consumed_ids,
                "consumption": receipt}
    # (2026-10-31 B3, WALL-E) 周期规则维护：promote 机会触发轻量 prune，
    # 合并重复规则（按 source+insight），统计并入 semantic 供审计。
    try:
        semantic["rule_maintenance"] = store.prune_rules()
    except Exception:
        semantic["rule_maintenance"] = {"ok": False, "rules_merged": 0}
    return {"ok": True, "status": "completed", "semantic_output": semantic,
            "summary": f"晋升扫描 {len(targets)} 条：{len(promoted)} 升级、{len(kept)} 保持、{len(dismissed)} 关闭"
                       + (f"；本轮消费笔记 {len(consumed_ids)} 条" if consumed_ids else ""),
            "evidence_refs": [n.get("id", "") for n in promoted if n.get("id")],
            "token_usage": usage}


# notes.evolution_sync — evolution decisions land in the note ledger
# ---------------------------------------------------------------------------

def notes_evolution_sync(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Sync a self-evolution / supervision decision into the note ledger.

    Reads the decision node's semantic_output from ``flow_outputs`` (or a
    directly passed ``content``) and writes an idempotent issue_note: a
    promoted decision closes the issue (fixed), a rejected/inconclusive one
    keeps it open with the reason.  This makes evolution problems and their
    resolution part of the unified Mind Notes so later runs recall and
    promote them.

    Params:
      decision_node: str — node id whose output carries the decision (default "decision")
      content: str      — explicit issue text (used when the node output has none)
    """
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    decision_node = str(params.get("decision_node") or "decision")
    row = outputs.get(decision_node) or {}
    so = row.get("semantic_output") if isinstance(row.get("semantic_output"), dict) else {}
    content = str(so.get("issue") or so.get("problem") or so.get("content")
                  or params.get("content") or "").strip()
    decision = str(so.get("decision") or so.get("status") or "inconclusive")
    reason = str(so.get("reason") or "")
    source_marker = (f"evolution:{decision_node}:"
                     f"{so.get('candidate_id') or so.get('experiment_id') or ''}")
    if not content:
        content = f"自进化决策记录：{decision}"
    status = "fixed" if decision in {"promoted", "promote", "accepted", "fixed"} else "open"
    store = NoteStore(_workspace(ctx))
    existing = [n for n in store.list_all() if n.get("source") == source_marker]
    if existing:
        note = store.replace(existing[0]["id"], {
            "status": status,
            "reason": reason[:500] or str(existing[0].get("reason") or ""),
        })
    else:
        note = store.append("issue_note", {
            "content": content[:600],
            "source": source_marker,
            "status": status,
            "reason": reason[:500],
            "evidence_refs": [str(r) for r in (so.get("evidence") or so.get("evidence_refs") or [])][:8],
            "confidence": 0.8,
        })
    return {"ok": True, "status": "completed",
            "semantic_output": {"note": note, "decision": decision},
            "summary": f"进化决策已同步笔记：{decision}",
            "evidence_refs": [note.get("id", "")]}


DEFINITIONS = [
    EventDefinition("notes.recall", "notes", "召回相关笔记与待定项并注入运行上下文", notes_recall),
    EventDefinition("notes.judge", "notes", "LLM判别提炼点：落地/记笔记/丢弃，写入统一笔记库", notes_judge, execution_method="llm"),
    EventDefinition("notes.promote", "notes", "LLM晋升扫描：升级/保持/关闭 open 笔记", notes_promote, execution_method="llm"),
    EventDefinition("notes.evolution_sync", "notes", "自进化决策同步进笔记库（问题→issue_note，promoted→fixed）", notes_evolution_sync),
]
