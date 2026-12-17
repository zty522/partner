"""Explicit self-evolution lab.

Normal turns must never spawn a self-evolution run: improving the harness is a
different ledger from finishing a user task (RSI evidence: generation is cheap,
verification is expensive, so self-modification needs an explicit lab run with a
deterministic verifier and human review).  ``reflect_to_evolve`` is therefore
default-off in ordinary flows and points here.

A lab run creates exactly one ``self_evolution`` flow plus one internal Job so
the isolated candidate goes through observe -> diagnose -> candidate -> critic ->
isolate -> baseline -> candidate_run -> compare -> decision.  Nothing is
promoted automatically; the flow's own decision gate writes promote/reject.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

ACTIVE_STATUSES = {"queued", "running", "dispatched", "pending"}
DEFAULT_ASPECT = "iteration"
LAB_PROJECT_ID = "agent_self_evolution"


def _workspace(workspace: str | Path) -> Path:
    return Path(str(workspace))


def _jobs_dir(workspace: str | Path) -> Path:
    return _workspace(workspace) / "state/application/jobs"


def _job_files(workspace: str | Path) -> list[Path]:
    root = _jobs_dir(workspace)
    if not root.is_dir():
        return []
    return sorted(root.glob("job_*.json"), key=lambda path: path.stat().st_mtime, reverse=True)


def active_lab_jobs(workspace: str | Path) -> list[str]:
    """Ids of self_evolution jobs that are still queued/running.

    The job repository is the authoritative ledger; the JSON projection under
    ``state/application/jobs`` is written asynchronously through the outbox, so
    the database is consulted first and the projection scan is only a fallback
    for workspaces whose index has not been initialised.
    """
    found: list[str] = []
    try:
        from partner.index.job_repository import init as init_jobs

        rows = init_jobs(_workspace(workspace)).list_by_status(
            sorted(ACTIVE_STATUSES), limit=200) or []
    except Exception:
        rows = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("project_id") or "") != LAB_PROJECT_ID:
            continue
        job_id = str(row.get("job_id") or "")
        if job_id:
            found.append(job_id)
    if found:
        return found
    for path in _job_files(workspace):
        try:
            row = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if row.get("flow_type") == "self_evolution" and row.get("status") in ACTIVE_STATUSES:
            found.append(str(row.get("job_id") or path.stem))
    return found


def _job_error(row: Mapping[str, Any]) -> str:
    return str(row.get("error") or "").strip()


def latest_evidence(workspace: str | Path, limit: int = 5) -> list[str]:
    """Collect persisted failure evidence from the most recent jobs.

    The self_evolution flow refuses to start without ``evidence_refs``: a
    candidate must point at a real, reproducible failure instead of a story.
    """
    rows: list[str] = []
    for path in _job_files(workspace)[:20]:
        try:
            row = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if row.get("status") not in {"failed", "cancelled"}:
            continue
        job_id = str(row.get("job_id") or path.stem)
        error = _job_error(row)
        title = str(row.get("title") or row.get("request") or "").strip()
        rows.append(f"{job_id}: {title[:160]}" + (f" | error={error[:300]}" if error else ""))
        if len(rows) >= limit:
            break
    return rows


def _candidate_from_args(*, reason: str, hypothesis: str, target_files: Iterable[str],
                         improvement_focus: str, rollback: str, risk: str,
                         patch: str = "", reproducer_tests: Iterable[str] = (),
                         regression_tests: Iterable[str] = (),
                         workflow_document: dict[str, Any] | None = None,
                         flow_definition: dict[str, Any] | None = None) -> dict[str, Any]:
    files = [str(item) for item in (target_files or []) if str(item).strip()]
    tests = [str(item) for item in (reproducer_tests or []) if str(item).strip()]
    regression = [str(item) for item in (regression_tests or []) if str(item).strip()]
    candidate = {
        "target_files": files,
        "causal_hypothesis": str(hypothesis or f"explicit lab run: {reason}")[:2000],
        "expected_improvement": str(improvement_focus or reason)[:1000],
        "rollback": str(rollback or "revert only the isolated candidate; keep the current behavior")[:1000],
        "risk": str(risk or "isolated candidate, never promoted without a passing comparison")[:800],
        "reason": str(reason or "manual lab run")[:800],
    }
    if isinstance(flow_definition, dict) and flow_definition:
        name = str(flow_definition.get("name") or "candidate_flow")[:80]
        version = str(flow_definition.get("version") or "")[:20]
        candidate.update({
            "candidate_id": f"cand_flow_{uuid.uuid4().hex[:12]}",
            "artifact_type": "flow",
            "target_files": [f"partner/event_flows/definitions/{name}__{version}.json",
                             "partner/event_flows/definitions/index.json"],
            "change": f"flow candidate: {name}@{version}",
            "flow_document": dict(flow_definition),
            "reproducer_tests": [],
            "regression_tests": [],
            "success_criteria": [
                "flow 文档通过 schema/依赖/事件注册/版本单调校验",
                "benchmark 确定性门禁保持通过",
                "flow 定义与 index 一致且可被默认 registry 加载",
            ],
        })
    elif isinstance(workflow_document, dict) and workflow_document:
        name = str(workflow_document.get("name") or "candidate_workflow")[:60]
        candidate.update({
            "candidate_id": f"cand_wf_{uuid.uuid4().hex[:12]}",
            "artifact_type": "workflow",
            "target_files": [f"workflows/{name}.json"],
            "change": f"workflow candidate: {name}",
            "workflow_document": dict(workflow_document),
            "reproducer_tests": [],
            "regression_tests": [],
            "success_criteria": [
                "workflow 文档通过校验并能编译成 TaskGraph",
                "已有 workspace workflow 仍然有效（无回归）",
            ],
        })
    elif str(patch or "").strip():
        # (2026-12-10) Explicit lab patches make the isolate -> baseline ->
        # candidate_run chain produce real evidence instead of "inconclusive
        # because no accepted executable patch with preexisting tests".
        candidate.update({
            "candidate_id": f"cand_lab_{uuid.uuid4().hex[:12]}",
            "change": str(hypothesis or reason)[:1000],
            "unified_diff": str(patch),
            "reproducer_tests": tests,
            "regression_tests": regression,
            "success_criteria": [
                "候选补丁在隔离副本中通过全部 reproducer 测试",
                "regression 测试在候选与基线均通过（无新回归）",
            ],
        })
    return candidate


def start_lab(workspace: str | Path, *, reason: str = "manual lab run",
              aspect: str = DEFAULT_ASPECT, evidence: Iterable[str] | None = None,
              hypothesis: str = "", target_files: Iterable[str] = (),
              improvement_focus: str = "", rollback: str = "", risk: str = "",
              patch: str = "", patch_file: str = "",
              contract: Mapping[str, Any] | None = None,
              rival_patch: str = "", rival_patch_file: str = "",
              control: bool = False, arms: Iterable[str] = (),
              workflow_document: dict[str, Any] | None = None,
              flow_definition: dict[str, Any] | None = None,
              reproducer_tests: Iterable[str] = (),
              regression_tests: Iterable[str] = (),
              business_delta: bool = False,
              outcome_evidence: Iterable[str] = (),
              apply_production: bool = False,
              auto_business_outcome: bool = True,
              business_message: str = "",
              run_workflow_isolated: bool = False,
              run_flow_canary: bool = False,
              flow_canary_scenarios: Iterable[str] = (),
              instance_id: str = "self_evolution",
              sender_id: str = "evolution_lab",
              require_actionable_candidate: bool = False) -> dict[str, Any]:
    """Create one explicit self-evolution run.  Returns a small receipt dict."""
    from partner.event_fabric import EventFlowController, EventFlowStore
    from partner.event_fabric.catalog import build_catalog
    from partner.index.job_repository import init as init_jobs
    from partner.kernel.jobs import JobRecord
    from partner.kernel.ports import flow_registry as build_flow_registry

    ws = _workspace(workspace)
    if not ws.is_dir():
        return {"started": False, "reason": "workspace_missing", "workspace": str(ws)}
    running = active_lab_jobs(ws)
    if running:
        return {"started": False, "reason": "already_running", "job_ids": running}

    if not str(patch or "").strip() and str(patch_file or "").strip():
        patch = Path(str(patch_file)).expanduser().read_text(encoding="utf-8")
    if contract is not None:
        from partner.evolution.evidence_gate_adapter import UNAVAILABLE_PREFIX, gate_available
        if not gate_available():
            return {"started": False, "reason": "gate_adapter_unavailable",
                    "detail": UNAVAILABLE_PREFIX, "mode": "evidence_contract"}
        from partner.evolution.evidence_gate_experiment import run_contract
        contract_doc = dict(contract)
        arms_spec = contract_doc.get("arms") if isinstance(contract_doc.get("arms"), dict) else {}
        claim_patch = str(patch or (arms_spec.get("A") or {}).get("diff") or "")
        rival = str(rival_patch or (arms_spec.get("B") or {}).get("diff") or "")
        if not rival and str(rival_patch_file or "").strip():
            rival = Path(str(rival_patch_file)).expanduser().read_text(encoding="utf-8")
        traces = [str(item) for item in (reproducer_tests or []) if str(item).strip()]
        regressions = [str(item) for item in (regression_tests or []) if str(item).strip()]
        if not claim_patch or not rival:
            return {"started": False, "reason": "contract_requires_claim_and_rival_patches",
                    "detail": "pass --patch-file/--rival-patch-file or fill arms A/B diff"}
        if not traces or not regressions:
            return {"started": False, "reason": "contract_requires_tests",
                    "detail": "pass --reproducer-test and --regression-test"}
        if arms and not {"A", "B", "C"}.issubset({str(a).upper() for a in arms}):
            return {"started": False, "reason": "contract_requires_all_three_arms",
                    "detail": "A/B/C are mandatory for the evidence gate; partial arms cannot yield a verdict"}
        result = run_contract(ws, contract_doc, claim_patch=claim_patch, rival_patch=rival,
                              trace_tests=traces, regression_tests=regressions,
                              repo=None)
        return {"started": True, "mode": "evidence_contract", "claim_id": result.get("claim_id"),
                "verdict": result.get("verdict"), "effect": result.get("effect"),
                "evidence_dir": result.get("evidence_dir"), "experiment_id": result.get("experiment_id"),
                "control": bool(control), "arms": ["A", "B", "C"]}
    candidate = _candidate_from_args(
        reason=reason, hypothesis=hypothesis, target_files=target_files,
        improvement_focus=improvement_focus, rollback=rollback, risk=risk,
        patch=str(patch or ""), reproducer_tests=reproducer_tests,
        regression_tests=regression_tests,
        workflow_document=workflow_document,
        flow_definition=flow_definition,
    )
    if require_actionable_candidate:
        actionable = bool(candidate.get("target_files") or candidate.get("flow_document")
                          or candidate.get("workflow_document")
                          or candidate.get("unified_diff") or candidate.get("patch"))
        if not actionable:
            return {"started": False, "reason": "no_actionable_candidate",
                    "detail": "auto-lab needs a concrete candidate; failure evidence alone is not enough"}
    outcome_refs = [str(item) for item in (outcome_evidence or []) if str(item).strip()]
    refs = [str(item) for item in (evidence or []) if str(item).strip()] or latest_evidence(ws)
    if not refs:
        return {"started": False, "reason": "no_evidence",
                "detail": "self-evolution needs persisted failure evidence; run a failing job first"}
    intent_contract = {
        "target_files": candidate["target_files"],
        "causal_hypothesis": candidate["causal_hypothesis"],
        "improvement_focus": candidate["expected_improvement"],
        "rollback": candidate["rollback"],
        "risk": candidate["risk"],
        "aspect": str(aspect or DEFAULT_ASPECT),
        "business_delta": bool(business_delta),
        "outcome_evidence": outcome_refs[:10],
        "production_apply": bool(apply_production),
        "auto_business_outcome": bool(auto_business_outcome),
        "business_message": str(business_message or ""),
        "workflow_execute_isolated": bool(run_workflow_isolated),
        "flow_canary_execute": bool(run_flow_canary),
        "flow_canary_scenarios": [str(item) for item in (flow_canary_scenarios or []) if str(item).strip()],
        "source_candidate": candidate,
        "artifact_type": str(candidate.get("artifact_type") or "code_patch"),
        "reproducer_tests": list(candidate.get("reproducer_tests") or []),
        "regression_tests": list(candidate.get("regression_tests") or []),
        "evidence_refs": refs[:10],
        "failure_class": "event",
        "severity": "medium",
        "lab_run": True,
    }
    catalog = build_catalog(workspace=str(ws))
    catalog.snapshot(ws / "state/event_catalog" / f"catalog_{catalog.version}.json")
    definition = build_flow_registry().get("self_evolution")
    controller = EventFlowController(EventFlowStore(str(ws)))
    flow_state = controller.start(
        definition, catalog_version=catalog.version,
        task_id=f"lab_{uuid.uuid4().hex[:16]}",
        project_id=LAB_PROJECT_ID,
        instance_id=instance_id,
    )
    EventFlowStore(str(ws)).save(flow_state)

    now = datetime.now(timezone.utc).isoformat()
    job = JobRecord(
        job_id=f"job_{uuid.uuid4().hex[:16]}",
        project_id=LAB_PROJECT_ID,
        title="自进化实验（显式 lab 运行）",
        request=(f"【自进化 lab】对候选机制缺陷执行隔离验证：{candidate['causal_hypothesis'][:300]}。"
                 "observe→diagnose→candidate→critic→isolate→baseline→candidate_run→compare→decision，"
                 "产出 promote/reject 结论与前后对照证据。"),
        route="enqueue_work", channel="internal",
        sender_id=str(sender_id or ""), origin_instance=instance_id,
        assigned_instance=instance_id, intake_instance_id=instance_id,
        status="queued", created_at=now, updated_at=now,
        report_policy="none", root_event_id=f"root_{uuid.uuid4().hex[:16]}",
        intent_contract=dict(intent_contract),
    )
    job.flow_id = flow_state.flow_id
    job.flow_type = flow_state.flow_type
    job.ready_event_ids = list(flow_state.ready_node_ids)
    jobs_dir = _jobs_dir(ws)
    jobs_dir.mkdir(parents=True, exist_ok=True)
    init_jobs(ws).upsert_from_record(
        job.to_dict(), actor="evolution.lab.start_lab",
        projection_path=jobs_dir / f"{job.job_id}.json",
    )
    # The outbox projection is emitted by the runtime emitter; write the local
    # JSON projection eagerly so a lab run is visible even before the next tick.
    (jobs_dir / f"{job.job_id}.json").write_text(
        json.dumps(job.to_dict(), ensure_ascii=False), encoding="utf-8")
    return {
        "started": True,
        "job_id": job.job_id,
        "flow_id": flow_state.flow_id,
        "flow_type": flow_state.flow_type,
        "aspect": intent_contract["aspect"],
        "evidence_refs": intent_contract["evidence_refs"],
        "target_files": intent_contract["target_files"],
    }


__all__ = ["active_lab_jobs", "latest_evidence", "start_lab"]
