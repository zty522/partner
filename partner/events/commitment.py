"""Event Fabric binding for the commitment kernel.

Division of responsibility, deliberately strict:

* **Event Fabric** owns scheduling, retry, recovery and delivery.  It decides
  *when* something runs.
* **The commitment kernel** owns semantics: what a bet means, when it may be
  measured, what a result settles to.  It decides *what is true*.

So the Events here are thin.  They load a declarative bet spec, hand it to the
kernel runner, and project the resulting terminal state back into the Event
summary.  They never write a lifecycle state themselves -- the state machine is
the only writer -- and they never seed a follow-up Event: a bet that reaches a
terminal state ends, and starting another one is a separate, explicit decision.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Mapping

from partner.event_fabric.catalog import EventDefinition

from partner.commitment import state_machine as sm
from partner.commitment.state_machine import is_terminal
from partner.application.commitment_adapter import build_runner

#: Kernel lifecycle states projected onto Event names.  Used by callers (and by
#: a future readiness gate) to decide which Event is meaningful next; it is a
#: mapping, not a scheduler.
KERNEL_STATE_EVENTS: Mapping[str, str] = {
    sm.DRAFT: "commitment.bet_open",
    sm.PROPOSED: "commitment.bet_commit",
    sm.COMMITTED: "commitment.bet_execute",
    sm.EXECUTING: "commitment.bet_execute",
    sm.MEASURED: "commitment.bet_settle",
    sm.SETTLED: "commitment.bet_settle",
    sm.CLOSED: "commitment.bet_state",
    sm.INVALID: "commitment.bet_state",
    sm.BLOCKED: "commitment.bet_state",
    sm.BUDGET_EXHAUSTED: "commitment.bet_state",
    sm.CANCELLED: "commitment.bet_state",
}


def map_kernel_state(state: str) -> str:
    """The Event name that would advance a bet in ``state``."""
    return KERNEL_STATE_EVENTS.get(state, "commitment.bet_state")


def _load_spec(params: Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(params.get("bet_spec"), dict):
        return dict(params["bet_spec"])
    path = params.get("bet_spec_path")
    if not path:
        raise ValueError("commitment Event requires params.bet_spec or params.bet_spec_path")
    return json.loads(Path(str(path)).read_text(encoding="utf-8"))


def _project(ctx, bet_id: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    from partner.commitment.store import CommitmentStore
    store = CommitmentStore(Path(ctx.workspace), str(spec["run_id"]), bet_id)
    lifecycle = store.load_lifecycle()
    return {"state": lifecycle.state, "revision": lifecycle.revision,
            "settled": lifecycle.settled, "settled_class": lifecycle.settled_class,
            "experience_emitted": lifecycle.experience_emitted,
            "chain": store.verify_chain().to_dict(),
            "next_event": map_kernel_state(lifecycle.state)}


def commitment_bet_run(ctx, params):
    """Run one bounded bet to a terminal state (idempotent on replay)."""
    spec = _load_spec(params)
    bet_id = str(spec["bet_id"])
    runner = build_runner(Path(ctx.workspace), spec, use_llm=bool(params.get("use_llm")),
                          llm_max_calls=int(params.get("llm_max_calls") or 2))
    result = runner.run()
    projection = _project(ctx, bet_id, spec)
    settlement = result.settlement
    return {
        "ok": sm.is_terminal(result.state),
        "status": result.state,
        "summary": f"commitment bet {bet_id} -> {result.state}: {result.reason}",
        "semantic_output": {
            "bet_id": bet_id,
            "state": result.state,
            "settlement_class": None if settlement is None else settlement.settlement_class,
            "improvement_observed": None if settlement is None else settlement.improvement_observed,
            "publish_eligible": None if settlement is None else settlement.publish_eligible,
            "replayed": result.replayed,
            "artifacts": dict(result.paths),
            "projection": projection,
        },
        "files": [path for path in result.paths.values() if isinstance(path, str)],
        "evidence_refs": [] if settlement is None else [settlement.settlement_id],
        "token_usage": dict(runner.proposer.transcript[-1].get("usage") or {})
                        if getattr(runner.proposer, "transcript", None) else {},
    }


def commitment_bet_state(ctx, params):
    """Read-only projection of one bet's lifecycle.  Writes nothing."""
    spec = _load_spec(params)
    projection = _project(ctx, str(spec["bet_id"]), spec)
    return {
        "ok": projection["chain"]["ok"],
        "status": projection["state"],
        "summary": f"commitment bet {spec['bet_id']} is {projection['state']}",
        "semantic_output": projection, "files": [], "evidence_refs": [], "token_usage": {},
    }


def commitment_bet_settlement(ctx, params):
    """Read-only projection of a bet's settlement and experience."""
    from partner.commitment.store import CommitmentStore
    spec = _load_spec(params)
    store = CommitmentStore(Path(ctx.workspace), str(spec["run_id"]), str(spec["bet_id"]))
    lifecycle = store.load_lifecycle()
    settlement = store.load_settlement(lifecycle.settlement_id) if lifecycle.settlement_id else None
    experiences = [store.load_experience(identifier)
                   for identifier in store.list_artifacts("experience")]
    return {
        "ok": True,
        "status": lifecycle.state,
        "summary": (f"bet {spec['bet_id']} settled as "
                    f"{None if settlement is None else settlement.settlement_class}"),
        "semantic_output": {
            "settlement": None if settlement is None else settlement.to_dict(),
            "experiences": [e.to_dict() for e in experiences],
        },
        "files": [], "evidence_refs": [], "token_usage": {},
    }


#: A trace token is how an operator follows one message through the kernel.
# A trace token is whatever the operator wrote; do not dictate the prefix.  Match any
# single identifier-shaped word containing "trace" (runtime_trace_02_x, log_trace_02_x,
# trace_token=abc, canary_trace...), and only that word.
_TRACE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:[A-Za-z0-9_-]+[Tt]race[A-Za-z0-9_-]*"
    r"|[Tt]race[_-][A-Za-z0-9_-]+)")


def _job_request(ctx) -> str:
    try:
        from partner.index.job_repository import init as _init_jobs
        record = _init_jobs(Path(ctx.workspace)).get_record(str(getattr(ctx, "job_id", ""))) or {}
        return str(record.get("request") or "")
    except Exception:  # noqa: BLE001 - a missing request is reported, never invented
        return ""


def _trace_token(ctx, params: Mapping[str, Any]) -> str:
    direct = str(params.get("trace_token") or params.get("runtime_trace_token") or "").strip()
    if direct:
        return direct
    for candidate in (params.get("message"), params.get("goal"), _job_request(ctx)):
        found = _TRACE_RE.search(str(candidate or ""))
        if found:
            return found.group(0)
    return ""


#: A message may declare a real repository task instead of the built-in metric action:
#:   real_task:<task_id>   patch:<file>   (patch defaults to patch.diff)
_REAL_TASK_RE = re.compile(r"real_task[:=\s]+([A-Za-z0-9_\-]+)")
_PATCH_RE = re.compile(r"patch[:=\s]+([A-Za-z0-9_.\-]+)")


def _declared_real_task(message: str, params: Mapping[str, Any]) -> dict[str, str]:
    task_id = str(params.get("task_id") or "").strip()
    if not task_id:
        found = _REAL_TASK_RE.search(message or "")
        task_id = found.group(1) if found else ""
    if not task_id:
        return {}
    patch_file = str(params.get("patch_file") or "").strip()
    if not patch_file:
        found = _PATCH_RE.search(message or "")
        patch_file = found.group(1) if found else "patch.diff"
    return {"task_id": task_id, "patch_file": patch_file}


#: The counterfactual switch for the recall Event: ``prior=off`` in the message (or a
#: ``prior_disabled`` parameter) makes the recall node write no prior at all, so the
#: record Event falls back to the declared values.  Declared, not inferred.
_PRIOR_OFF_RE = re.compile(r"prior\s*[:=]\s*(off|disabled|empty|none)", re.IGNORECASE)


def _prior_disabled(message: str, params: Mapping[str, Any]) -> bool:
    if bool(params.get("prior_disabled")):
        return True
    return bool(_PRIOR_OFF_RE.search(str(message or "")))


#: Exploration switches, declared in the message.  ``explore=off`` is the counterfactual
#: switch (an abstention must not trigger an exploration); ``explore=on`` marks a bet as an
#: *exploration* of its own class -- which is exactly why an exploration bet must not itself
#: abstain (declining to wager is what it exists to escape).  Declared, never inferred.
_EXPLORE_OFF_RE = re.compile(r"explore\s*[:=]\s*(off|disabled|none|false)", re.IGNORECASE)
_EXPLORE_ON_RE = re.compile(r"explore\s*[:=]\s*(on|true|yes)", re.IGNORECASE)
_EXPLORE_PARENT_RE = re.compile(r"explore_parent\s*[:=]\s*([A-Za-z0-9_\-]+)")
_EXPLORE_REASON_RE = re.compile(r"explore_reason\s*[:=]\s*([A-Za-z0-9_\-]+)")
_EXPLORE_CLASS_RE = re.compile(r"explore_class\s*[:=]\s*([A-Za-z0-9_\-]+)")
_EXPLORE_TRIED_RE = re.compile(r"explore_tried\s*[:=]\s*([A-Za-z0-9_,\-]*)")


def _explore_disabled(message: str, params: Mapping[str, Any]) -> bool:
    if bool(params.get("explore_disabled")):
        return True
    return bool(_EXPLORE_OFF_RE.search(str(message or "")))


def _exploration_declared(message: str, params: Mapping[str, Any]) -> bool:
    if bool(params.get("exploration")):
        return True
    return bool(_EXPLORE_ON_RE.search(str(message or "")))


def _select_variant(variants: Sequence[Mapping[str, Any]], declared_patch: str,
                    params: Mapping[str, Any]) -> dict[str, Any]:
    """The declared action variant this bet carries.

    The message names it the same way it names any patch (``patch=<file>``); an
    undeclared/unmatched name falls back to the task's first declared variant.  A variant
    is never invented: everything here comes from the task's declared candidate space.
    """
    wanted_id = str(params.get("variant_id") or "").strip()
    wanted_patch = str(params.get("patch_file") or declared_patch or "").strip()
    for variant in variants or ():
        if wanted_id and str(variant.get("variant_id")) == wanted_id:
            return dict(variant)
    for variant in variants or ():
        if wanted_patch and str(variant.get("patch_file")) == wanted_patch:
            return dict(variant)
    return dict(variants[0]) if variants else {}


def _exploration_audit(message: str, params: Mapping[str, Any], *,
                       variant: Mapping[str, Any], budget: Mapping[str, Any]) -> dict[str, Any]:
    """The provenance an exploration bet freezes about itself.

    Rebuilt from the frozen message, so the record node and the execute node derive the
    identical audit (the snapshot digest is frozen into the bet).
    """
    from partner.commitment.exploration import (EXPLORE_ABSTENTION_SUPPRESSED,
                                                EXPLORE_MAX_PER_WINDOW,
                                                EXPLORE_WINDOW_SECONDS, EXPLORATION_VERSION)

    def found(pattern, key):
        value = str(params.get(key) or "").strip()
        if value:
            return value
        match = pattern.search(str(message or ""))
        return str(match.group(1)) if match else ""

    tried = found(_EXPLORE_TRIED_RE, "explore_tried")
    budget_detail = dict(budget or {})
    return {"schema_version": EXPLORATION_VERSION,
            "explore_class": found(_EXPLORE_CLASS_RE, "explore_class"),
            "parent_bet_id": found(_EXPLORE_PARENT_RE, "explore_parent"),
            "trigger_reason": found(_EXPLORE_REASON_RE, "explore_reason"),
            "tried_actions": [a for a in tried.split(",") if a],
            "variant": dict(variant or {}),
            "budget": budget_detail,
            "window": {"max_per_window": int(EXPLORE_MAX_PER_WINDOW),
                       "window_seconds": int(EXPLORE_WINDOW_SECONDS)},
            "abstention_suppressed_for_exploration": EXPLORE_ABSTENTION_SUPPRESSED}


def _class_key_for_spec(spec: Mapping[str, Any]) -> str:
    """The task class of a declared spec.  Pure: three declared strings, no LLM."""
    from partner.application.experience_prior import metric_signature, task_class_key
    return task_class_key(project_id=str(spec.get("project_id") or ""),
                          action_id=str(spec.get("action_id") or ""),
                          metric_signature=metric_signature(spec.get("expected_effects") or ()))


def _declared_values(spec: Mapping[str, Any]) -> dict[str, Any]:
    """The decision variables as DECLARED, before any prior is applied."""
    effects = list(spec.get("expected_effects") or [])
    primary = next((e for e in effects if str(e.get("kind")) == "delta_over_baseline"),
                   effects[0] if effects else {})
    protocol = dict(spec.get("evaluation_protocol") or {})
    return {"min_delta": float(primary.get("min_delta") or 0.0),
            "replicates": int(protocol.get("replicates") or 1),
            "primary_metric": str(primary.get("metric") or ""),
            "require_baseline_rerun": True}


def _apply_prior_to_spec(spec: Mapping[str, Any], *, class_key: str, prior: Mapping[str, Any],
                         audit: Mapping[str, Any], adjusted: Mapping[str, Any],
                         action: str) -> dict[str, Any]:
    """Freeze the prior's effect into the spec.

    Only declared *values* move -- ``min_delta`` and the protocol's ``replicates`` -- so
    the kernel keeps parsing exactly the same shape.  The adjustment record itself lives
    at the spec's top level and inside the context snapshot, whose digest the bet freezes
    as ``context_snapshot_hash``: the before/after values are therefore bound to the
    frozen record without inventing a kernel field.
    """
    declared = _declared_values(spec)
    effects: list[dict[str, Any]] = []
    for effect in (spec.get("expected_effects") or []):
        row = dict(effect)
        if "min_delta" in row:
            row["min_delta"] = float(adjusted["min_delta"])
        effects.append(row)
    protocol = dict(spec.get("evaluation_protocol") or {})
    replicates = int(adjusted["replicates"])
    note = ""
    if action != "real_task" and replicates > 1:
        # The bounded metric action executes one arm run; declaring otherwise would
        # assert a repetition that never happened.
        replicates = 1
        note = "bounded_metric executes a single arm run; repetition rule not applied"
    protocol["replicates"] = replicates
    frozen_audit = dict(audit)
    if note:
        frozen_audit["replicates_note"] = note
    frozen_audit["declared"] = {k: declared[k] for k in ("min_delta", "replicates")}
    frozen_audit["applied"] = {"min_delta": float(adjusted["min_delta"]),
                              "replicates": replicates}
    return {**dict(spec), "expected_effects": effects, "evaluation_protocol": protocol,
            "data_version": f"class:{class_key}", "class_key": class_key,
            "prior": dict(prior), "prior_adjusted_parameter": frozen_audit,
            # The abstention decision the prior reached (or refused).  Frozen into the spec
            # and the context snapshot so the bet records *why* it did or did not wager.
            "abstention": dict(prior.get("abstention") or {}),
            "declared_values": {k: declared[k] for k in ("min_delta", "replicates")}}


def _related_history(rows, class_key: str, own_components: Mapping[str, Any]) -> dict[str, Any]:
    """Every related class' settlements, with its similarity weight -- additive only.

    A related source must be a class whose components the rebuild *proved* (see
    ``bet_class_components``); a row whose class cannot be reproduced is not borrowed.  The
    direct class is never a related source of itself.
    """
    from partner.application.experience_prior import related_class_keys, similarity_reasons
    known: dict[str, dict[str, Any]] = {}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = str(row.get("class_key") or "")
        if not key or key == str(class_key):
            continue
        components = dict(row.get("class_components") or {})
        if not components or not all(components.values()):
            continue
        known.setdefault(key, {"components": components,
                               "verified": bool(row.get("class_components_verified"))})
        grouped.setdefault(key, []).append(dict(row))
    out: dict[str, Any] = {}
    for related_key, weight in related_class_keys(class_key, known, components=own_components):
        out[related_key] = {
            "weight": float(weight),
            "components": dict(known[related_key]["components"]),
            "reasons": similarity_reasons(dict(own_components),
                                          known[related_key]["components"]),
            "rows": grouped.get(related_key, []),
        }
    return out


def _resolve_declared(ctx, params):
    """The declared bet: spec with declared values, store, and the declared class key.

    Shared by the recall Event and the record Event so both derive byte-identical
    declared inputs (and therefore the same class key) from the same frozen message.
    """
    from partner.application.commitment_bounded_adapter import bounded_spec
    from partner.commitment.store import CommitmentStore
    token = _trace_token(ctx, params)
    job_id = str(getattr(ctx, "job_id", "") or "")
    if not token:
        return None, {"ok": False, "status": "failed",
                      "summary": "no trace token found in the triggering message",
                      "semantic_output": {"trace_token": "", "job_id": job_id},
                      "files": [], "evidence_refs": [], "token_usage": {}}
    message = _job_request(ctx) or token
    instance_id = str(getattr(ctx, "instance_id", "") or "")
    project_id = str(getattr(ctx, "project_id", "") or "unassigned")
    declared = _declared_real_task(message, params)
    if declared:
        from partner.application.real_task_adapter import (
            RealTaskError, load_task, real_task_spec,
        )
        task_root = Path(__file__).resolve().parents[2]
        try:
            task = load_task(task_root, declared["task_id"])
        except RealTaskError as exc:
            return None, {"ok": False, "status": "failed",
                          "summary": f"declared real task is unavailable: {exc}",
                          "semantic_output": {"trace_token": token, "job_id": job_id,
                                              "task_id": declared["task_id"]},
                          "files": [], "evidence_refs": [], "token_usage": {}}
        from partner.application.real_task_adapter import declared_variants
        variants = declared_variants(task)
        variant = _select_variant(variants, declared["patch_file"], params)
        exploration = _exploration_declared(message, params)
        spec = real_task_spec(job_id=job_id, trace_token=token, task_id=declared["task_id"],
                              project_root=str(task_root),
                              patch_file=str(variant.get("patch_file") or "patch.diff"),
                              task=task, instance_id=instance_id, project_id=project_id,
                              exploration=exploration, variant=variant)
        action = "real_task"
        action_id = f"real_task:{declared['task_id']}"
        task_id = declared["task_id"]
        patch_file = str(variant.get("patch_file") or "patch.diff")
    else:
        spec = bounded_spec(job_id=job_id, trace_token=token, message=message,
                            instance_id=instance_id, project_id=project_id)
        action, action_id = "bounded_metric", "bounded_metric"
        task, task_root, task_id, patch_file = None, None, "", ""
        variants, variant, exploration = [], {}, _exploration_declared(message, params)
    spec = {**spec, "action_id": action_id}
    class_key = _class_key_for_spec(spec)
    spec = {**spec, "data_version": f"class:{class_key}", "class_key": class_key}
    store = CommitmentStore(Path(ctx.workspace), str(spec["run_id"]), str(spec["bet_id"]))
    from partner.application.experience_prior import class_components, metric_signature
    return {"token": token, "job_id": job_id, "message": message, "spec": spec, "store": store,
            "action": action, "action_id": action_id, "class_key": class_key,
            "components": class_components(project_id=str(spec.get("project_id") or ""),
                                           action_id=action_id,
                                           metric_signature=metric_signature(spec["expected_effects"])),
            "task": task, "task_root": task_root, "task_id": task_id,
            "patch_file": patch_file, "instance_id": instance_id,
            "project_id": project_id, "prior_disabled": _prior_disabled(message, params),
            "variants": variants, "variant": variant, "exploration": exploration,
            "explore_disabled": _explore_disabled(message, params)}, None


def commitment_prior_recall(ctx, params):
    """Read same-class past settlements and freeze them into a prior for this bet.

    Strictly read-only over history: this Event never rewrites a settlement, an
    ExperienceRecord or an earlier bet.  Its one output is ``context/prior.json`` inside
    the store of the bet it was called for, plus a summary that lands in the flow's node
    outputs and therefore in the ledger.  When there is no same-class history the prior is
    explicitly empty -- no value is filled in.
    """
    from partner.application.experience_prior import (
        clear_prior, decide_abstention, empty_prior, scan_settled_bets, select_same_class,
        summarize_prior, write_prior,
    )
    bundle, failure = _resolve_declared(ctx, params)
    if failure is not None:
        # (2026-10-26 问题84c) fail-open：experience_prior 是增强性注入，缺
        # trace token（如续轮触发消息未带 token）时跳过经验注入，不得把 flow
        # 标 failed——否则 execute 已成功的轮次被连坐 failed，最终 PDF 收尾
        # 不触发。如实记录跳过原因供监督查证。
        return {"ok": True, "status": "completed",
                "summary": "experience prior skipped: " +
                           str(failure.get("summary") or "no trace token"),
                "semantic_output": {"prior_empty": True, "prior_skipped": True,
                                    "skip_reason": str(failure.get("summary") or ""),
                                    "job_id": str(getattr(ctx, "job_id", "")),
                                    "next_event": "commitment.bet_record"},
                "files": [], "evidence_refs": [], "token_usage": {}}
    job_id, spec, store = bundle["job_id"], bundle["spec"], bundle["store"]
    class_key = bundle["class_key"]
    if bundle["prior_disabled"]:
        cleared = clear_prior(store.root)
        # prior=off never abstains: the decision needs a prior, and there is none.
        refused = {"abstain": False, "reason": "prior disabled: no prior was read",
                   "blocked_by": ["prior_disabled"], "rule": "", "evidence": {}}
        return {"ok": True, "status": "completed",
                "summary": f"prior disabled for {class_key}: declared values stand",
                "semantic_output": {"prior_class_key": class_key, "prior_row_count": 0,
                                    "prior_empty": True, "prior_disabled": True,
                                    "prior_cleared": cleared, "abstention": refused,
                                    "trace_token": bundle["token"],
                                    "job_id": job_id, "action": bundle["action"],
                                    "next_event": "commitment.bet_record"},
                "files": [], "evidence_refs": [], "token_usage": {}}
    rows = scan_settled_bets(Path(ctx.workspace), exclude_bet_id=str(spec["bet_id"]))
    same_class = select_same_class(rows, class_key)
    # Related classes are *searched* always and *used* only when the direct class is thin;
    # ``summarize_prior`` decides that from the direct evidence total, so the rule lives in
    # one place.  Nothing here can override the direct rows: they keep weight 1.0.
    related = _related_history(rows, class_key, bundle["components"])
    # An exploration bet may not abstain: it exists because the class has only failure
    # evidence, and declining to wager is the dead end it was created to escape.  The
    # suppression is declared and recorded (``prior["abstention"]["suppressed_for"]``).
    from partner.commitment.exploration import EXPLORE_ABSTENTION_SUPPRESSED
    prior = summarize_prior(same_class, class_key=class_key, components=bundle["components"],
                            related=related,
                            suppress_abstention=(EXPLORE_ABSTENTION_SUPPRESSED
                                                 if bundle.get("exploration") else ""))
    path = write_prior(store.root, prior)
    noted = False
    try:
        from partner.index.job_repository import init as _init_jobs
        _init_jobs(Path(ctx.workspace)).note(
            job_id, actor="commitment.prior_recall", kind="commitment_prior_recalled",
            detail={"class_key": class_key, "prior_row_count": prior["row_count"],
                    "prior_empty": prior["empty"], "counts": prior["counts"],
                    "prior_bet_ids": [r.get("bet_id") for r in prior["rows"]],
                    "local_prior_suppressed": len(rows) - len(same_class),
                    "related": prior.get("related"), "weighted": prior.get("weighted"),
                    "applied_from": prior.get("applied_from"),
                    "prior_path": str(path), "trace_token": bundle["token"]})
        noted = True
    except Exception:  # noqa: BLE001 -- the prior is the deliverable, the note is the trail
        noted = False
    return {"ok": True, "status": "completed",
            "summary": (f"prior for {class_key}: {prior['row_count']} same-class "
                        f"settlement(s) of {len(rows)} settled bet(s)"),
            "semantic_output": {"prior_class_key": class_key,
                                "prior_row_count": prior["row_count"],
                                "prior_empty": prior["empty"], "prior_disabled": False,
                                "prior_counts": prior["counts"],
                                "prior_bet_ids": [r.get("bet_id") for r in prior["rows"]],
                                "prior_sources": prior["sources"],
                                "related": dict(prior.get("related") or {}),
                                "weighted": dict(prior.get("weighted") or {}),
                                "applied_from": str(prior.get("applied_from") or "direct"),
                                "scanned_settled_bets": len(rows),
                                "abstention": dict(prior.get("abstention") or {}),
                                "prior_path": str(path), "noted_on_timeline": noted,
                                "trace_token": bundle["token"], "job_id": job_id,
                                "action": bundle["action"],
                                "next_event": "commitment.bet_record"},
            "files": [str(path)], "evidence_refs": [], "token_usage": {}}


#: Declared draft tokens.  The contradiction check is a literal substring test, not an
#: LLM judgement: the draft either makes a claim the settlement refutes, or it does not.
#: Only *claim-level* phrases count.  Bare words such as "失败" or "未完成" also
#: appear in honest descriptions of observed data ("8 个 job 失败"), so they no
#: longer mark the draft as contradicting the round's own verdict.
_NEGATIVE_DRAFT_TOKENS = ("未取得进展", "执行失败", "没有留下终态回执", "无法判断",
                          "被证伪", "未通过")
_POSITIVE_DRAFT_TOKENS = ("已取得进展", "已通过", "已完成", "成功", "优于基线", "达成")
#: With a supported verdict that *did* beat its baseline, a draft claiming there was no
#: improvement contradicts it just as loudly as one claiming outright failure.
_NEGATIVE_IMPROVEMENT_TOKENS = ("未取得改善", "没有取得改善", "没有改善", "未见改善", "无改善",
                                "未优于基线", "没有提升", "未见提升")


def draft_contradicts(draft: str, settlement: Mapping[str, Any]) -> tuple[bool, list[str]]:
    if str(settlement.get("settlement_class") or "") == "abstained":
        # An abstention claims nothing, so a draft that claims progress contradicts it.
        # A draft that reports a blockage does not: nothing ran, so "no progress" agrees.
        hits = [token for token in _POSITIVE_DRAFT_TOKENS if token in draft]
        return (bool(hits), hits)
    return _draft_contradicts_classified(draft, settlement)


def _draft_contradicts_classified(draft: str, settlement: Mapping[str, Any]) -> tuple[bool, list[str]]:
    """Pure, declared-token check: does the draft's prose contradict the settlement?"""
    text = str(draft or "")
    settlement_class = str(settlement.get("settlement_class") or "")
    hits: list[str] = []
    if settlement_class == "supported":
        hits += [t for t in _NEGATIVE_DRAFT_TOKENS if t in text]
        if settlement.get("improvement_over_baseline"):
            hits += [t for t in _NEGATIVE_IMPROVEMENT_TOKENS if t in text]
        else:
            hits += [t for t in ("优于基线", "改善", "提升") if t in text]
    elif settlement_class == "refuted":
        hits += [t for t in _POSITIVE_DRAFT_TOKENS if t in text]
    return (bool(hits), hits)


def _abstention_reason(settlement: Mapping[str, Any]) -> tuple[str, list[str]]:
    """The reason and the evidence lines of an abstention, read from its machine rules."""
    rules = [str(rule) for rule in (settlement.get("machine_rules") or [])]
    reason = next((rule.split("=", 1)[1] for rule in rules
                   if rule.startswith("abstain_reason=")), "")
    evidence = [rule for rule in rules if rule.startswith("abstain_evidence[")]
    return reason, evidence


def _settlement_block(settlement: Mapping[str, Any]) -> str:
    """The settlement verdict as *user-readable* Chinese, never machine fields.

    The settlement used to be pasted into the reply verbatim
    (``settlement_class=supported ... bet=... publish_blockers=...``), which made
    the delivered message unreadable.  The machine view lives in
    ``reply_reconciliation.json`` and the timeline; the reply carries the verdict.
    """
    cls = str(settlement.get("settlement_class") or "")
    blockers = [str(b) for b in (settlement.get("publish_blockers") or [])]
    scope = ""
    for blocker in blockers:
        if "isolated" in blocker or "single_episode" in blocker:
            scope = "适用范围：本轮结论只来自隔离样本和单次运行，尚未对外发布。"
            break
    if cls == "abstained":
        reason, _evidence = _abstention_reason(settlement)
        lines = ["本轮没有下注：" + (reason or "未记录原因") + "。",
                 "（本轮未执行动作，因此不对结果做任何声明。）"]
        return "\n".join(lines)
    if cls == "refuted":
        verdict = "本轮结论：未通过（与预期不符）。"
    elif cls == "supported":
        verdict = "本轮结论：支持。"
        if settlement.get("improvement_over_baseline"):
            verdict = "本轮结论：支持，并且优于基线。"
    else:
        verdict = f"本轮结论：{cls or '未分类'}。" if cls else "本轮结论：已结算。"
    lines = [verdict]
    if scope:
        lines.append(scope)
    return "\n".join(lines)


def _settlement_footer(settlement: Mapping[str, Any]) -> str:
    """One-line settlement footer for a reply whose body is the real work.

    (2026-12-09) A deep reply used to open with "本轮结论：支持。/适用范围：…",
    which made every settled reply look like the same template.  The body must now
    be the execution note itself; the verdict survives as a single footer line.
    """
    cls = str(settlement.get("settlement_class") or "")
    blockers = [str(b) for b in (settlement.get("publish_blockers") or [])]
    scope = any("isolated" in b or "single_episode" in b for b in blockers)
    if cls == "abstained":
        reason, _evidence = _abstention_reason(settlement)
        return "【结算】本轮未下注：" + (reason or "未记录原因") + "。"
    verdict = {"supported": "支持", "refuted": "未通过"}.get(cls, cls or "已结算")
    line = f"【结算】{verdict}（settlement_class={cls or 'unknown'}）"
    if scope:
        line += "；适用范围：仅隔离样本与单次运行，尚未对外发布"
    blocked = [b for b in blockers if "isolated" not in b and "single_episode" not in b]
    if blocked:
        line += "；发表阻塞：" + ", ".join(blocked[:3])
    return line + "。"


def _compose_reconciliation_body(settlement: Mapping[str, Any], draft: str,
                                 contradiction: bool) -> str:
    """Compose the outgoing body: draft first unless it contradicts the verdict."""
    verdict = _settlement_block(settlement)
    footer = _settlement_footer(settlement)
    # (2026-12-09, second pass) Even a contradicting draft now comes first: the user
    # asked for the real work to open the bubble, never a settlement template.  The
    # verdict survives as the footer line and the mismatch note makes the conflict
    # explicit instead of silently choosing one side.
    if draft:
        note = ""
        if contradiction:
            note = "\n（注：本轮裁决与执行说明存在差异，差异已记入日志。）"
        return draft + ("\n\n" + footer if footer else "") + note
    return verdict


def _reconcile_draft(params: Mapping[str, Any]) -> str:
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    for key in ("deduplicate", "message_critic", "critic", "compose"):
        value = outputs.get(key)
        if isinstance(value, dict):
            text = str(value.get("message") or value.get("model_output") or "").strip()
            if text:
                return text
    return str(params.get("message") or params.get("text") or "").strip()


def commitment_reply_reconcile(ctx, params):
    """Make the commitment settlement the source of truth for the outgoing reply.

    The draft prose and the machine verdict are produced by different parts of the flow,
    and they can disagree (that happened for real: a ``supported`` settlement went out
    with a reply that said the task made no progress).  This Event runs before the send
    step: when the flow carries a settlement, the reply body is rebuilt from it, a
    contradicting draft is dropped and the contradiction is recorded on the timeline.
    """
    from partner.application.experience_prior import _read_json as _read
    job_id = str(getattr(ctx, "job_id", "") or "")
    store_root = (Path(str(getattr(ctx, "workspace", ""))) / "state" / "commitments"
                  / f"event_flow_{job_id}" / f"bet_{job_id}")
    state = _read(store_root / "state.json") or {}
    settlement = None
    settlement_dir = store_root / "settlement"
    if settlement_dir.is_dir():
        names = sorted(_p.name for _p in settlement_dir.iterdir() if _p.is_file())
        if names:
            settlement = _read(settlement_dir / names[-1]) or None
    if not isinstance(settlement, dict) or not settlement:
        return {"ok": True, "status": "completed",
                "summary": "no commitment settlement in this flow; the draft stands",
                "semantic_output": {"settlement_present": False, "job_id": job_id,
                                    "store": str(store_root)},
                "files": [], "evidence_refs": [], "token_usage": {}}
    draft = _reconcile_draft(params)
    contradiction, hits = draft_contradicts(draft, settlement)
    # (2026-12-22 user report) A read-only answer ("看看…/读一下…/总结…") is not
    # an experiment claim: the settlement footer ("【结算】支持…适用范围：仅隔离
    # 样本…") and contradiction notes must not be appended to it.
    try:
        from partner.routing import request_is_read_only
        _ic = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
        _ctx_ic = getattr(ctx, "intent_contract", None)
        _req_text = str(_ic.get("original_request") or params.get("request")
                        or (getattr(_ctx_ic, "get", lambda *_: "")("original_request") if isinstance(_ctx_ic, dict) else "")
                        or getattr(ctx, "request", "") or "")
        _read_only_request = request_is_read_only(_req_text)
    except Exception:  # noqa: BLE001 - never fail the reconcile on a helper
        _read_only_request = False
    if _read_only_request:
        contradiction, hits = False, []
    # (2026-12-09) Draft first: the execution note carries the real measurements, so it
    # is the body of the reply; the settlement verdict becomes one footer line.  Only a
    # draft that contradicts the verdict is downgraded to an appendix after the verdict.
    body = (draft if (_read_only_request and draft)
            else _compose_reconciliation_body(settlement, draft, contradiction))
    mentions = any(str(settlement.get(field)) in draft
                    for field in ("settlement_class", "supported_claim")) or \
        str(settlement.get("settlement_class")) in draft
    artifact_error = ""
    try:
        (store_root / "context").mkdir(parents=True, exist_ok=True)
        (store_root / "reply_reconciliation.json").write_text(json.dumps({
            "job_id": job_id, "settlement_id": settlement.get("settlement_id"),
            "settlement_class": settlement.get("settlement_class"),
            "improvement_over_baseline": settlement.get("improvement_over_baseline"),
            "supported_claim": settlement.get("supported_claim"),
            "publish_eligible": settlement.get("publish_eligible"),
            "publish_blockers": settlement.get("publish_blockers"),
            "contradiction": contradiction, "contradiction_tokens": hits,
            "draft_digest": __import__("hashlib").sha256(draft.encode("utf-8")).hexdigest(),
            "draft_mentions_verdict": mentions,
            "body_digest": __import__("hashlib").sha256(body.encode("utf-8")).hexdigest(),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 -- the reply body is the deliverable, but a
        # failed audit write must be visible instead of silently dropped
        artifact_error = f"{type(exc).__name__}: {exc}"
    noted = False
    try:
        from partner.index.job_repository import init as _init_jobs
        if contradiction:
            _init_jobs(Path(str(getattr(ctx, "workspace", "")))).note(
                job_id, actor="commitment.reply_reconcile",
                kind="commitment_reply_contradiction",
                detail={"settlement_id": settlement.get("settlement_id"),
                        "settlement_class": settlement.get("settlement_class"),
                        "tokens": hits, "draft_digest": __import__("hashlib").sha256(
                            draft.encode("utf-8")).hexdigest()})
            noted = True
    except Exception:  # noqa: BLE001
        noted = False
    return {"ok": True, "status": "completed",
            # ``settlement_message`` at the top level as well: the delivery Event reads
            # node outputs by node id, and the message-compose Event already sets the
            # convention of exposing the outgoing text directly.
            "settlement_message": body,
            "draft_mentions_verdict": mentions,
            "summary": (f"reply rebuilt from settlement {settlement.get('settlement_id')}"
                        + ("; draft contradicted it" if contradiction else "")),
            "semantic_output": {"settlement_present": True,
                                "settlement_message": body,
                                "settlement_id": settlement.get("settlement_id"),
                                "settlement_class": settlement.get("settlement_class"),
                                "improvement_over_baseline": settlement.get(
                                    "improvement_over_baseline"),
                                "supported_claim": settlement.get("supported_claim"),
                                "publish_eligible": settlement.get("publish_eligible"),
                                "publish_blockers": settlement.get("publish_blockers"),
                                "contradiction": contradiction,
                                "contradiction_tokens": hits,
                                "contradiction_noted_on_timeline": noted,
                                "draft_replaced": contradiction, "job_id": job_id,
                                "draft_mentions_verdict": mentions,
                                "artifact_error": artifact_error},
            "files": ([str(store_root / "reply_reconciliation.json")]
                      if not artifact_error else []),
            "evidence_refs": [str(settlement.get("settlement_id") or "")], "token_usage": {}}


def _prepare_bounded(ctx, params):
    """Resolve the bounded bet this Event acts on: spec, store, snapshot, runner.

    Both commitment Events derive the same spec from the same frozen inputs, so the
    bet the second Event runs is byte-identical to the one the first Event recorded.
    """
    from partner.application.commitment_bounded_adapter import (
        build_bounded_runner, write_bounded_snapshot,
    )
    from partner.application.experience_prior import (
        adjust_declared, empty_prior, read_prior,
    )
    bundle, failure = _resolve_declared(ctx, params)
    if failure is not None:
        return None, failure
    token, job_id = bundle["token"], bundle["job_id"]
    message = bundle["message"]
    instance_id = bundle["instance_id"]
    spec = bundle["spec"]
    # The prior the recall Event left, if any.  A prior for a different class must never
    # leak into this bet, and an absent one is explicitly empty: declared values stand.
    prior = read_prior(bundle["store"].root)
    if str(prior.get("class_key") or "") != bundle["class_key"]:
        # prior=off is not a mismatch: the recall Event deleted the file on purpose, and the
        # audit trail must say so rather than blaming a class difference.
        prior = empty_prior(class_key=bundle["class_key"],
                            reason=("prior_disabled" if bundle.get("prior_disabled")
                                    else "prior_class_mismatch"))
    adjusted, audit = adjust_declared(_declared_values(spec), prior)
    spec = _apply_prior_to_spec(spec, class_key=bundle["class_key"], prior=prior,
                                audit=audit, adjusted=adjusted, action=bundle["action"])
    bundle = {**bundle, "spec": spec}
    if bundle["action"] == "real_task":
        # A real repository task: the input and the patch are on disk, and the project's
        # own test runner decides the outcome.
        from partner.application.real_task_adapter import (build_real_task_runner,
                                                           write_real_task_snapshot)
        snapshot_path = write_real_task_snapshot(
            store=bundle["store"], spec=spec, job_id=job_id, trace_token=token,
            task=bundle["task"], project_root=str(bundle["task_root"]),
            patch_file=bundle["patch_file"], instance_id=instance_id,
            prior=spec.get("prior"), prior_audit=spec.get("prior_adjusted_parameter"),
            abstention=spec.get("abstention"),
            exploration=bool(bundle.get("exploration")), variant=bundle.get("variant"),
            variants=bundle.get("variants"),
            exploration_audit=(_exploration_audit(message, params, variant=bundle.get("variant") or {},
                                                  budget=spec.get("budget") or {})
                               if bundle.get("exploration") else {}))
        runner = build_real_task_runner(Path(ctx.workspace), spec, snapshot_path=snapshot_path)
        return {"token": token, "job_id": job_id, "spec": spec, "store": bundle["store"],
                "runner": runner, "message": message, "action": "real_task",
                "task_id": bundle["task_id"], "patch_file": bundle["patch_file"],
                "class_key": bundle["class_key"],
                # the declared action variants and the exploration switches travel with the
                # bet: the execute node needs them to decide what (if anything) to explore
                "variants": list(bundle.get("variants") or []),
                "variant": dict(bundle.get("variant") or {}),
                "exploration": bool(bundle.get("exploration")),
                "explore_disabled": bool(bundle.get("explore_disabled")),
                "prior_adjusted_parameter": spec.get("prior_adjusted_parameter")}, None
    snapshot_path = write_bounded_snapshot(
        store=bundle["store"], spec=spec, job_id=job_id, trace_token=token, message=message,
        instance_id=instance_id, prior=spec.get("prior"),
        prior_audit=spec.get("prior_adjusted_parameter"), abstention=spec.get("abstention"))
    runner = build_bounded_runner(Path(ctx.workspace), spec, snapshot_path=snapshot_path)
    return {"token": token, "job_id": job_id, "spec": spec, "store": bundle["store"],
            "runner": runner, "message": message, "action": "bounded_metric",
            "class_key": bundle["class_key"],
            "variants": list(bundle.get("variants") or []),
            "variant": dict(bundle.get("variant") or {}),
            "exploration": bool(bundle.get("exploration")),
            "explore_disabled": bool(bundle.get("explore_disabled")),
            "prior_adjusted_parameter": spec.get("prior_adjusted_parameter")}, None


def _timeline_note(ctx, kind: str, detail: Mapping[str, Any], *,
                   actor: str = "commitment.bet_execute") -> bool:
    """Append one entry to the job's event log.  The bet is the deliverable; a failed note
    must never take the run down with it."""
    try:
        from partner.index.job_repository import init as _init_jobs
        _init_jobs(Path(ctx.workspace)).note(str(getattr(ctx, "job_id", "") or ""),
                                             actor=actor, kind=str(kind), detail=dict(detail))
        return True
    except Exception:  # noqa: BLE001
        return False


def _pending_explorations(workspace: Path, class_key: str) -> int:
    """Explorations of this class that are submitted but not settled yet (read-only).

    Identified by ``sender_id``: the delivery layer only supports a fixed set of channels,
    so the exploration rides one of them and carries its identity in the sender.
    """
    from partner.commitment.exploration import EXPLORE_SENDER_PREFIX
    from partner.index.job_repository import init as _init_jobs
    db_path = Path(_init_jobs(workspace).db_path)
    if not db_path.exists():
        return 0
    from partner.index.sqlite_base import get_connection
    rows = get_connection(db_path).execute(
        "SELECT COUNT(*) FROM jobs WHERE sender_id = ? "
        "AND status NOT IN ('completed', 'failed', 'cancelled')",
        (f"{EXPLORE_SENDER_PREFIX}{class_key}",)).fetchone()
    return int(rows[0] if rows else 0)


def _exploration_request(*, class_key: str, task_id: str, variant: Mapping[str, Any],
                         token: str, parent_bet_id: str, reason: str,
                         tried: Sequence[str]) -> str:
    """The exploration job's request.

    It declares the same real task (so the class key is unchanged), the untried variant as
    the patch to carry, and its own provenance: the abstention it answers, the actions the
    class already tried, and its own trace token.  ``explore=on`` keeps the exploration bet
    itself from abstaining.
    """
    tried_text = ",".join(str(a) for a in tried if str(a))
    return (
        f"\u3010\u63a2\u7d22\u3011\u540c\u7c7b {class_key} \u5f03\u6743\u540e\u7684\u6709\u754c\u63a2\u7d22\uff1a"
        f"\u8bd5\u4e00\u4e2a\u672a\u5c1d\u8bd5\u7684\u52a8\u4f5c\u53d8\u4f53\u3002"
        f"real_task:{task_id} \u4e14 patch={variant.get('patch_file')}\n\n"
        "\u8fd9\u662f\u540c\u4e00\u7c7b\u4efb\u52a1\uff08\u540c\u4e00 task_id\uff09\u7684\u4e00\u4e2a"
        "\u672a\u5c1d\u8bd5\u52a8\u4f5c\u53d8\u4f53\uff0c\u7528\u771f\u5b9e\u6d4b\u8bd5\u8fd0\u884c\u5668"
        "\u88c1\u5b9a\uff0c\u4e0d\u8981\u62df\u5b9a\u3002\n\n"
        f"explore=on\nexplore_class={class_key}\nexplore_parent={parent_bet_id}\n"
        f"explore_reason={reason}\nexplore_tried={tried_text}\n"
        f"trace token: {token}\n")


def _submit_exploration(ctx, text: str, class_key: str) -> str:
    """Submit the exploration job through the Application Service (never a hand-written
    Job JSON, never a second message system)."""
    from partner.application.service import PartnerApplicationService
    from partner.commitment.exploration import EXPLORE_CHANNEL, EXPLORE_SENDER_PREFIX
    service = PartnerApplicationService(str(ctx.workspace))
    handle = service.submit_native(
        text, instance_id=str(getattr(ctx, "instance_id", "") or "02"),
        project_id=str(getattr(ctx, "project_id", "") or "unassigned"), kind="project",
        channel=EXPLORE_CHANNEL, sender_id=f"{EXPLORE_SENDER_PREFIX}{class_key}")
    return str(getattr(handle, "job_id", "") or "")


def _maybe_explore(ctx, *, prepared: Mapping[str, Any], bet_id: str,
                   class_key: str) -> dict[str, Any]:
    """After an abstention: try exactly one untried action variant of the same class.

    The conditions are the kernel's (:mod:`partner.commitment.exploration`): the class must
    have exploration allowance left inside the window, no exploration of it may be pending,
    a fraction of the declared budget must be enough for one bounded action, and an untried
    variant must exist.  Refusals are recorded, not swallowed.
    """
    from partner.application.experience_prior import scan_settled_bets
    from partner.commitment import exploration as ex
    workspace = Path(ctx.workspace)
    now = time.time()
    rows = [row for row in scan_settled_bets(workspace, exclude_bet_id=str(bet_id))
            if str(row.get("bet_id") or "") != str(bet_id)]
    window = ex.exploration_window(rows, class_key=str(class_key), now=now)
    pending = _pending_explorations(workspace, str(class_key))
    tried = ex.tried_actions(rows, class_key=str(class_key))
    variant = ex.choose_variant(list(prepared.get("variants") or []), tried)
    declared_budget = dict((prepared.get("spec") or {}).get("budget") or {})
    decision = ex.should_explore(enabled=not bool(prepared.get("explore_disabled")),
                                budget=declared_budget,
                                explored_in_window=window["explored_in_window"],
                                pending=pending, variant=variant)
    detail = {"class_key": str(class_key), "bet_id": str(bet_id),
              "reason": decision["reason"], "tried_actions": tried,
              "declared_variants": [str(v.get("variant_id") or "")
                                    for v in (prepared.get("variants") or [])],
              "explored_in_window": window["explored_in_window"],
              "window_seconds": window["window_seconds"],
              "max_per_window": window["max_per_window"], "pending": pending,
              "declared_budget": declared_budget,
              "exploration_budget": decision["detail"].get("budget"),
              "variant_id": str((variant or {}).get("variant_id") or ""),
              "patch_file": str((variant or {}).get("patch_file") or "")}
    if not decision["explore"]:
        noted = _timeline_note(ctx, "commitment.explore_skipped", detail)
        return {"explored": False, "reason": decision["reason"], "noted": noted,
                "detail": detail}
    token = ex.explore_trace_token(str(class_key), epoch=now)
    text = _exploration_request(class_key=str(class_key),
                                task_id=str(prepared.get("task_id") or ""),
                                variant=variant, token=token, parent_bet_id=str(bet_id),
                                reason=str(decision["reason"]), tried=tried)
    try:
        explore_job_id = _submit_exploration(ctx, text, str(class_key))
    except Exception as exc:  # noqa: BLE001 - an abstention that cannot explore still stands
        detail = {**detail, "submit_error": f"{type(exc).__name__}: {exc}"}
        noted = _timeline_note(ctx, "commitment.explore_skipped", detail)
        return {"explored": False, "reason": "submit_failed", "noted": noted, "detail": detail}
    detail = {**detail, "explore_job_id": explore_job_id, "trace_token": token}
    noted = _timeline_note(ctx, "commitment.explore_triggered", detail)
    return {"explored": True, "reason": decision["reason"], "noted": noted,
            "explore_job_id": explore_job_id, "trace_token": token, "detail": detail}


def commitment_bet_record(ctx, params):
    """Record one BetRecord for the triggering message.  Executes nothing.

    The bet is frozen with its expectation, failure conditions, protocol, budget and
    treatment; execution, measurement and settlement happen in the later
    ``commitment.bet_execute`` Event.  Recording is idempotent: a replay re-freezes
    identical semantics, which the store accepts without touching the record.
    """
    prepared, failure = _prepare_bounded(ctx, params)
    if failure is not None:
        # (2026-10-27 问题84c-5) fail-open：bet_record 是承诺簿记，缺 trace
        # token（续轮触发消息未带 token）时跳过记录，不得把 flow 标 failed——
        # 否则已执行成功的轮次被连坐 failed，续轮与最终 PDF 收尾被 gate 拦截
        # （84q 第二轮 commitment failed 实证）。如实记录跳过原因供监督查证。
        return {"ok": True, "status": "completed",
                "summary": "commitment record skipped: " +
                           str(failure.get("summary") or "no trace token"),
                "semantic_output": {"recorded": False, "record_skipped": True,
                                    "skip_reason": str(failure.get("summary") or ""),
                                    "job_id": str(getattr(ctx, "job_id", "")),
                                    "next_event": "commitment.bet_execute"},
                "files": [], "evidence_refs": [], "token_usage": {}}
    token, job_id = prepared["token"], prepared["job_id"]
    spec, store = prepared["spec"], prepared["store"]
    result = prepared["runner"].freeze_only()
    # "recorded" means COMMITTED (the bet exists and is frozen) or already terminal on
    # a replay; anything else means the freeze stopped the bet and nothing was recorded
    if result.state != sm.COMMITTED and not is_terminal(result.state):
        return {"ok": False, "status": result.state,
                "summary": f"bet was not recorded: {result.reason}",
                "semantic_output": {"trace_token": token, "job_id": job_id,
                                    "state": result.state, "reason": result.reason},
                "files": [], "evidence_refs": [], "token_usage": {}}
    record = store.load_bet()
    if not store.has_event(f"{record.bet_id}:bet_recorded"):
        store.append("bet_recorded",
                     {"bet_id": record.bet_id, "trace_token": token, "job_id": job_id,
                      "state": record.status, "freeze_hash": record.freeze_hash(),
                      "recorded_by": "commitment.bet_record"},
                     event_id=f"{record.bet_id}:bet_recorded")
    store.write_manifest(extra={"trace_token": token, "bet_id": record.bet_id,
                               "recorded_by": "commitment.bet_record"})
    noted = False
    try:
        from partner.index.job_repository import init as _init_jobs
        if not any(row.get("kind") == "commitment_bet_recorded"
                   for row in _init_jobs(Path(ctx.workspace)).history(job_id)):
            _init_jobs(Path(ctx.workspace)).note(
                job_id, actor="commitment.bet_record", kind="commitment_bet_recorded",
                detail={"bet_id": record.bet_id, "trace_token": token,
                        "state": record.status, "run_id": spec["run_id"],
                        "store": str(store.root)})
        noted = True
    except Exception:  # noqa: BLE001 - the bet is the deliverable, the note is the trail
        noted = False
    return {
        "ok": True, "status": result.state,
        "summary": f"commitment bet {record.bet_id} recorded for {token} (not yet executed)",
        "semantic_output": {"bet_id": record.bet_id, "trace_token": token,
                            "state": result.state, "run_id": spec["run_id"],
                            "job_id": job_id, "noted_on_timeline": noted,
                            "freeze_hash": record.freeze_hash(), "store": str(store.root),
                            "next_event": map_kernel_state(result.state)},
        "files": [str(store.path("bet.json")), str(store.events_path)],
        "evidence_refs": [], "token_usage": {},
    }


def commitment_bet_execute(ctx, params):
    """Run the recorded bet to a terminal state: act, measure, compare, settle.

    The action is bounded and deterministic (text statistics under one declared
    transform), the baseline is executed and measured through the same instrument,
    and the verdict comes from the kernel's machine rules -- never from this Event.
    """
    prepared, failure = _prepare_bounded(ctx, params)
    if failure is not None:
        # (2026-10-27 问题84c-5) fail-open（与 bet_record 一致）：续轮缺 trace
        # token 时跳过执行，如实记录，不把 flow 标 failed（连坐会杀续轮与 PDF
        # 收尾）。
        return {"ok": True, "status": "completed",
                "summary": "commitment execute skipped: " +
                           str(failure.get("summary") or "no trace token"),
                "semantic_output": {"executed": False, "execution_skipped": True,
                                    "skip_reason": str(failure.get("summary") or ""),
                                    "job_id": str(getattr(ctx, "job_id", "")),
                                    "next_event": "commitment.bet_settlement"},
                "files": [], "evidence_refs": [], "token_usage": {}}
    token, job_id = prepared["token"], prepared["job_id"]
    spec, store, runner = prepared["spec"], prepared["store"], prepared["runner"]
    abstention = dict(spec.get("abstention") or {})
    if abstention.get("abstain"):
        # The harness declines to wager: freeze, record the decision, settle ABSTAINED.
        # Nothing is executed -- no proposer, no patch, no arm, no metric.
        result = runner.abstain()
    else:
        result = runner.run()
    # -- 执行真实性门（修复②：模板化自我结算空转）------------------------------
    # 01 复盘实锤：任务为"调研文献"，bet_execute 却在 0.017s 内执行 cand_lowercase
    # （文本小写）+ 文本统计指标并结算 supported -> CLOSED，与用户请求完全脱节。
    # 这里对"supported" 结算强制要求真实执行证据：至少一个产物、至少一次动作/工具
    # 调用、墙上时间 >= 2s。仅当**用户请求本身含执行型意图**（调研/文献/分析/改进
    # 等）时拦截——否则纯 commitment 生命周期测试/自进化分子实验的快速 bet 是合法
    # 功能，不应误伤。不满足即视为空转，按失败返回以触发续轮真实执行。
    _noop = False
    _noop_reason = ""
    _request = str(getattr(ctx, "request", "") or params.get("request") or "")
    _execution_intent = bool(re.search(
        r"调研|文献|论文|讲解|分析|看看|查看|了解|改进|修复|运行|执行|扫描|检查|总结|报告|学习|研究|阅读|设计|开发|编写|部署|测试",
        _request, re.I | re.S))
    # Background-task execute (project.action_execute) may have already done the
    # real work in an async action whose result.json was projected back by the
    # worker.  The flow order is commitment -> commitment_execute -> ... ->
    # execute: at commitment_execute time the direction bet is settled BEFORE
    # the real execute runs, so the bet's own small measurement is only a
    # settlement instrument and must not be treated as empty spinning.  Only
    # when the execute node has already produced its output (a later settlement
    # re-run, or a bet that truly wrapped the execution) does the noop check
    # apply.
    _upstream_execute = (params.get("flow_outputs") or {}).get("execute") or {}
    _execute_done = bool(isinstance(_upstream_execute, dict) and _upstream_execute)
    _exec_has_evidence = (isinstance(_upstream_execute, dict)
                          and bool(_upstream_execute.get("files")
                                   or _upstream_execute.get("evidence_refs")))
    if _execution_intent and result.state == sm.CLOSED and result.settlement is not None \
            and result.settlement.settlement_class == "supported" \
            and _execute_done and not _exec_has_evidence:
        receipt = getattr(result, "receipt", None)
        if receipt is not None:
            _budget = receipt.budget_consumed if isinstance(receipt.budget_consumed, dict) else {}
            _wall = float(_budget.get("wall_clock_seconds") or 0)
            _actions = int(_budget.get("actions") or 0)
            _tool_calls = int(_budget.get("tool_calls") or 0)
            _artifacts = list(getattr(receipt, "artifacts", None) or ())
            if not (_artifacts and (_actions >= 1 or _tool_calls >= 1) and _wall >= 2.0):
                _noop = True
                _noop_reason = (f"execution_likely_noop: actions={_actions} tool_calls={_tool_calls} "
                                f"wall={_wall:.3f}s artifacts={len(_artifacts)}; "
                                f"执行型用户请求下，模板/空转动作不得结算 supported")
    settlement = result.settlement
    experience = result.experience
    noted = False
    try:
        from partner.index.job_repository import init as _init_jobs
        _init_jobs(Path(ctx.workspace)).note(
            job_id, actor="commitment.bet_execute", kind="commitment_bet_settled",
            detail={"bet_id": store.bet_id, "trace_token": token, "state": result.state,
                    "settlement_class": None if settlement is None else settlement.settlement_class,
                    "settlement_id": None if settlement is None else settlement.settlement_id,
                    "experience_id": None if experience is None else experience.experience_id,
                    "run_id": spec["run_id"], "store": str(store.root),
                    "execution_noop": _noop, "noop_reason": _noop_reason})
        noted = True
    except Exception:  # noqa: BLE001
        noted = False
    if _noop:
        return {
            "ok": False, "status": "execution_noop",
            "summary": "execute 未产生真实执行证据（模板空转）即被判 supported；按失败处理，将触发真实执行续轮。"
                       + _noop_reason,
            "semantic_output": {
                "bet_id": store.bet_id, "trace_token": token, "state": result.state,
                "reason": result.reason, "run_id": spec["run_id"], "job_id": job_id,
                "settlement_class": (None if settlement is None else settlement.settlement_class),
                "execution_noop": True, "noop_reason": _noop_reason,
                "receipt_id": None if result.receipt is None else result.receipt.receipt_id,
                "artifacts": dict(result.paths), "store": str(store.root),
            },
            "files": [], "evidence_refs": [],
            "token_usage": {},
        }
    abstained = settlement is not None and settlement.settlement_class == "abstained"
    payload = {
        "ok": is_terminal(result.state), "status": result.state,
        "summary": f"commitment bet {store.bet_id} -> {result.state}: {result.reason}",
        "semantic_output": {
            "bet_id": store.bet_id, "trace_token": token, "state": result.state,
            "reason": result.reason, "run_id": spec["run_id"], "job_id": job_id,
            "settlement_id": None if settlement is None else settlement.settlement_id,
            "settlement_class": None if settlement is None else settlement.settlement_class,
            "expectations_met": None if settlement is None else settlement.expectations_met,
            "improvement_over_baseline": (None if settlement is None
                                          else settlement.improvement_over_baseline),
            "publish_eligible": None if settlement is None else settlement.publish_eligible,
            "publish_blockers": [] if settlement is None else list(settlement.publish_blockers),
            "experience_id": None if experience is None else experience.experience_id,
            "noted_on_timeline": noted,
            "receipt_id": None if result.receipt is None else result.receipt.receipt_id,
            "measurement_id": (None if result.measurement is None
                               or not result.measurement.measurements
                               else result.measurement.measurements[0].measurement_id),
            "baseline_id": None if result.baseline_evidence is None
                           else result.baseline_evidence.baseline_id,
            "replayed": result.replayed,
            "artifacts": dict(result.paths),
            "store": str(store.root),
        },
        "files": [path for path in result.paths.values() if isinstance(path, str)],
        "evidence_refs": ([] if settlement is None else [settlement.settlement_id]),
        "token_usage": {},
    }
    if abstained:
        # An abstention is a decision the user is entitled to see: the harness declined to
        # wager on this class.  Without these two flags the notification gate would treat
        # the run as "nothing to report" and the whole message path (compose .. send) would
        # be skipped, so the reply line would never exist.  ``requires_human`` is the honest
        # flag: nothing machine-derivable moves this class forward -- only new evidence.
        reason, evidence = _abstention_reason(settlement.to_dict())
        payload["requires_human"] = True
        payload["notification_kind"] = "abstention"
        payload["abstention"] = {"reason": reason, "evidence": evidence,
                                 "rule": next((str(rule).split("=", 1)[1] for rule in
                                               settlement.machine_rules
                                               if str(rule).startswith("abstain_evidence[")),
                                              "")}
        # An abstention is not a dead end: exactly one untried action variant of the same
        # class is tried, under its own smaller budget, so that later decisions have new
        # evidence to read.  The submission goes through the Application Service and the
        # decision is written to the event log either way.
        exploration = _maybe_explore(ctx, prepared=prepared, bet_id=store.bet_id,
                                     class_key=prepared["class_key"])
        payload["exploration"] = exploration
        payload["semantic_output"]["exploration"] = exploration
    return payload


DEFINITIONS = [
    EventDefinition(
        "commitment.prior_recall", "commitment",
        "Read same-class past settlements into a prior for this bet (read-only over history)",
        commitment_prior_recall, execution_method="local", produces_artifact=True,
        timeout_seconds=120, concurrency_scope="project"),
    EventDefinition(
        "commitment.reply_reconcile", "commitment",
        "Make the commitment settlement the source of truth for the outgoing reply",
        commitment_reply_reconcile, execution_method="local", produces_artifact=True,
        timeout_seconds=120, concurrency_scope="project"),
    EventDefinition(
        "commitment.bet_run", "commitment",
        "Run one bounded commitment bet to a terminal state (idempotent on replay)",
        commitment_bet_run, execution_method="local", produces_artifact=True,
        timeout_seconds=900, concurrency_scope="project"),
    EventDefinition(
        "commitment.bet_record", "commitment",
        "Record one BetRecord for the triggering message (record-only, no execution)",
        commitment_bet_record, execution_method="local", produces_artifact=True,
        timeout_seconds=120, concurrency_scope="project"),
    EventDefinition(
        "commitment.bet_execute", "commitment",
        "Run a recorded commitment bet to a terminal state (bounded action, machine settlement)",
        commitment_bet_execute, execution_method="local", produces_artifact=True,
        timeout_seconds=300, concurrency_scope="project"),
    EventDefinition(
        "commitment.bet_state", "commitment",
        "Read-only lifecycle projection of one commitment bet",
        commitment_bet_state, execution_method="local", timeout_seconds=60),
    EventDefinition(
        "commitment.bet_settlement", "commitment",
        "Read-only settlement and experience projection of one commitment bet",
        commitment_bet_settlement, execution_method="local", timeout_seconds=60),
]

__all__ = ["DEFINITIONS", "KERNEL_STATE_EVENTS", "map_kernel_state", "commitment_bet_run",
           "commitment_bet_record", "commitment_bet_execute",
           "commitment_bet_state", "commitment_bet_settlement",
           "commitment_prior_recall", "commitment_reply_reconcile", "draft_contradicts"]
