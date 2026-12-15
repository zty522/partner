"""Partner-internal self-evolution Events.

These Events never treat a model verdict as promotion evidence.  The model may
diagnose and propose; isolated executions and machine criteria decide.
"""
from __future__ import annotations

from typing import Any
import json

from partner.event_fabric.catalog import EventDefinition
from partner.governance.evolution_loop import record_issue, start_experiment, decide_experiment
from partner.events._llm import call_model, json_object
try:
    from partner.governance.evolution_events import append_evolution_event
except Exception:  # noqa: BLE001
    append_evolution_event = None


def _workspace(ctx: Any) -> str:
    return str(getattr(ctx, "workspace", "") or "")


def _output(params: dict[str, Any], node_id: str) -> dict[str, Any]:
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    value = outputs.get(node_id)
    return dict(value) if isinstance(value, dict) else {}


def _semantic(params: dict[str, Any], node_id: str) -> dict[str, Any]:
    value = _output(params, node_id).get("semantic_output")
    return dict(value) if isinstance(value, dict) else {}


def issue_observe(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    evidence = list(params.get("evidence_refs") or params.get("evidence")
                    or (params.get('intent_contract') or {}).get('evidence_refs') or [])
    if not evidence:
        parent = params.get("parent_flow_outputs") if isinstance(params.get("parent_flow_outputs"), dict) else {}
        for row in parent.values():
            if isinstance(row, dict):
                evidence.extend(str(value) for value in row.get("evidence_refs") or row.get("files") or [])
    evidence = list(dict.fromkeys(str(value) for value in evidence if value))
    if not evidence:
        return {"ok": False, "status": "failed", "error": "self-evolution requires persisted failure evidence"}
    requested_class = str(params.get("failure_class") or "event")
    allowed_classes = {"context", "planning", "event", "environment", "verification",
                       "delivery", "scheduling", "data", "model", "unknown"}
    value = record_issue(_workspace(ctx), {
        "summary": str(params.get("summary") or params.get('request') or "observed Partner mechanism failure"),
        "category": requested_class if requested_class in allowed_classes else "event",
        "severity": str(params.get("severity") or "medium"),
        "evidence": evidence, "instance_id": str(params.get("instance_id") or ""),
        "project_id": str(params.get("project_id") or ""),
    })
    value.setdefault("status", "completed" if value.get("ok") else "failed")
    return value


def _llm(ctx: Any, params: dict[str, Any], purpose: str, instruction: str) -> dict[str, Any]:
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    contract = params.get('intent_contract') or {}
    sources = {}
    for relative in list(contract.get('target_files') or [])[:3] + list(contract.get('reproducer_tests') or [])[:3]:
        relative = str(relative).split('::',1)[0]
        path = (root / relative).resolve()
        if root in path.parents and relative.startswith(('partner/','benchmark/')) and path.suffix == '.py' and path.is_file():
            from partner.index.resource_catalog import ResourceCatalog
            sources[relative] = ResourceCatalog(_workspace(ctx)).read(path,max_bytes=20000,purpose=purpose)['text']
    params = {'actual_source_read_now':sources, 'request':params.get('request'), **params}
    raw, usage = call_model(ctx, purpose=purpose, prompt=(instruction
        + "\n只输出 JSON。必须区分业务假设失败、知识缺口、环境错误和 Partner 机制缺陷。"
          "actual_source_read_now 是本 Event 实际读取的源码与复现断言，优先于之前模型写下的未知或猜测。"
          "模型判断只是 Candidate 输入，绝不是晋升证据。\n证据="
        + json.dumps(params, ensure_ascii=False)[:64000]))
    value = json_object(raw)
    try:
        from partner.evolution.review_policy import model_source
        value.setdefault("generator_source", model_source(ctx, _workspace(ctx)))
    except Exception:  # noqa: BLE001 - provenance is best effort
        pass
    return {"ok": True, "status": "completed", "semantic_output": value,
            "summary": str(value.get("causal_mechanism") or value.get("reason") or purpose),
            "token_usage": usage, "model_output": raw}


def issue_diagnose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return _llm(ctx, params, "self_evolution_issue_diagnose",
        "重建时间线，提出至少三个竞争根因及能区分它们的反事实。字段 timeline,causal_hypotheses,disconfirming_evidence,verified_boundary,unknowns,minimum_probe。")


def _freeze_boundary_check(target_files: list[str]) -> dict[str, Any]:
    """Reject a candidate whose target_files touch frozen layers."""
    from pathlib import Path
    import fnmatch
    yaml_path = Path(__file__).resolve().parents[2] / "governance" / "freeze_boundary.yaml"
    if not yaml_path.exists():
        return {"violated": False, "reason": "freeze_boundary.yaml missing; no rule"}
    try:
        import yaml
        rule = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"violated": False, "reason": f"freeze_boundary.yaml unreadable: {exc}"}
    frozen = list(rule.get("frozen_layers") or [])
    mutable = list(rule.get("mutable_layers") or [])
    for raw in target_files:
        target = str(raw).split("::", 1)[0].strip()
        if not target:
            continue
        if any(fnmatch.fnmatch(target, pat) for pat in frozen):
            return {"violated": True, "target": target, "rule": "frozen",
                    "matched_pattern": next(p for p in frozen if fnmatch.fnmatch(target, p))}
    return {"violated": False, "frozen_count": len(frozen), "mutable_count": len(mutable)}


def candidate_propose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from pathlib import Path
    contract = params.get('intent_contract') or {}
    target_files = list(contract.get('target_files') or [])
    boundary = _freeze_boundary_check(target_files)
    if boundary.get("violated"):
        if append_evolution_event is not None:
            try:
                append_evolution_event(
                    _workspace(ctx),
                    "boundary/violation",
                    subject_id=str(contract.get('candidate_id') or boundary.get('target', '')),
                    project_id=str(params.get('project_id') or 'agent_self_evolution'),
                    payload={"target": boundary.get("target"),
                             "rule": boundary.get("rule"),
                             "matched_pattern": boundary.get("matched_pattern")},
                    idempotency_key=f"boundary-violation:{boundary.get('target')}",
                )
            except Exception:  # noqa: BLE001
                pass
        return {"ok": False, "status": "rejected",
                "semantic_output": {"boundary_violation": boundary,
                                    "decision": "boundary_violation"},
                "summary": f"candidate touches frozen layer: {boundary.get('target')}"}
    explicit = contract.get("source_candidate") if isinstance(contract.get("source_candidate"), dict) else {}
    if isinstance(explicit.get("flow_document"), dict) and explicit.get("flow_document"):
        # Explicit lab flow candidate: do not ask the model to invent another
        # flow; use the supplied document for validate -> canary -> promotion.
        semantic = dict(explicit)
        from partner.evolution.review_policy import model_source
        semantic.setdefault("generator_source", model_source(ctx, _workspace(ctx)))
        return {
            "ok": True,
            "status": "completed",
            "semantic_output": semantic,
            "summary": "explicit lab flow candidate",
            "token_usage": {"model_calls": 0},
        }
    if isinstance(explicit.get("workflow_document"), dict) and explicit.get("workflow_document"):
        semantic = dict(explicit)
        from partner.evolution.review_policy import model_source
        semantic.setdefault("generator_source", model_source(ctx, _workspace(ctx)))
        return {
            "ok": True,
            "status": "completed",
            "semantic_output": semantic,
            "summary": "explicit workflow candidate (data-driven orchestration)",
            "token_usage": {"model_calls": 0},
        }
    if explicit.get("unified_diff") and explicit.get("reproducer_tests") and explicit.get("regression_tests"):
        # (2026-12-10) Explicit lab candidate: the operator supplied a patch and
        # its reproducer/regression tests.  Do not ask the model to invent a
        # patch again — pass the supplied candidate straight to the critic and
        # the isolated runner so the evidence chain is real.
        semantic = dict(explicit)
        from partner.evolution.review_policy import model_source
        semantic.setdefault("generator_source", model_source(ctx, _workspace(ctx)))
        return {
            "ok": True,
            "status": "completed",
            "semantic_output": semantic,
            "summary": "explicit lab candidate with operator patch and tests",
            "token_usage": {"model_calls": 0},
        }
    root = Path(__file__).resolve().parents[2]
    context = {}
    for relative in target_files[:3]:
        path = (root / str(relative)).resolve()
        if root / 'partner' in path.parents and path.suffix == '.py' and path.is_file():
            from partner.index.resource_catalog import ResourceCatalog
            context[str(relative)] = ResourceCatalog(_workspace(ctx)).read(path,max_bytes=20000,purpose='candidate_source')['text']
    # Enumerate existing pytest files so the LLM can pick reproducible ones
    test_dir = root / 'benchmark'
    from partner.index.resource_catalog import ResourceCatalog
    catalog=ResourceCatalog(_workspace(ctx))
    test_paths=[Path(r['path']) for r in catalog.query('code',scope='benchmark',limit=200)]
    test_files=sorted(str(p.relative_to(root)) for p in test_paths
        if test_dir in p.parents and 'studies' not in p.relative_to(test_dir).parts
        and p.name.startswith('test_'))
    tests_catalog = "Existing pytest files you MAY pick as reproducer_tests / regression_tests:\n"
    tests_catalog += "  benchmark reliability checks (grouped by subsystem):\n    " + "\n    ".join(test_files) + "\n"
    tests_catalog += ("\nRULES:\n"
        "  - reproducer_tests MUST come from this catalog. Do NOT invent test paths.\n"
        "  - regression_tests MUST come from this catalog AND must be disjoint from reproducer_tests.\n"
        "  - reproducer_tests are tests that fail on baseline (current code) before your fix.\n"
        "  - regression_tests are tests that must continue to pass after your fix.\n"
        "  - if the bug actually reproduces in a test listed here, name it as reproducer.\n"
        "  - if no test in this catalog reproduces the bug, your candidate must declare failure_re_reproducer='inconclusive' (do not fabricate).\n")
    params = {'current_source':context,
              'tests_catalog':tests_catalog,
              'existing_reproducer_tests':contract.get('reproducer_tests') or [],
              'existing_regression_tests':contract.get('regression_tests') or [],
              'freeze_boundary':boundary, **params}
    return _llm(ctx, params, "self_evolution_candidate_propose",
        "针对已证实机制提出最小代码或配置 Candidate。字段 candidate_id,target,change,causal_hypothesis,unified_diff,reproducer_tests,regression_tests,success_criteria,rollback,risk,outcome_contract。outcome_contract 必填：metric,predicted,criterion(op/target或min/max),actual,artifact{path,sha256}；actual 从 artifact 读取并在晋升时由确定性代码核验哈希与判据。unified_diff 必须能精确应用于现有源文件。reproducer_tests / regression_tests 必须从 tests_catalog 列表里选 — 不要拼造路径。如果现有测试不覆盖该 bug, 允许 reproduction_strategy = 'inconclusive', 此时不要编造测试路径, unified_diff 仍要给出但 paired_tests=[], decision=skipped_isolated。没有源码证据时明确缺失, 不能捏造补丁。不得扩大修改面。每次 candidate 必须 1-3 个 target_files。")


def candidate_critic(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    from partner.evolution.critic_calibration import record, summary
    calibration_hint = summary(_workspace(ctx))
    instruction = (
        "攻击 Candidate 的因果隔离、reward hacking、回归风险和不可逆性。字段 accepted,problems,missing_evidence,required_changes,rollback_trigger。"
        "accepted 仅表示是否可以进入后续隔离试验，不是修复成立或生产晋升；基线/候选运行和补丁精确适用检查将在后续 Event 执行，"
        "不能把尚未运行这些后续步骤作为拒绝所有实验的循环前置条件。指出真实阻碍，不捏造与已提供源码相反的行为。")
    if calibration_hint:
        instruction += "\n【critic 校准反馈】" + calibration_hint
    out = _llm(ctx, params, "self_evolution_candidate_critic", instruction)
    sem = out.get("semantic_output")
    if not isinstance(sem, dict):
        sem = {}
    candidate = params.get("candidate")
    candidate = candidate if isinstance(candidate, dict) else {}
    generator = candidate.get("generator_source") or params.get("candidate_generator_source") or {}
    auxiliary = sem.get("generator_source") or {}
    from partner.evolution.review_policy import (RULES_SOURCE, independent_reviewer,
                                                  rule_review)
    rules = rule_review(candidate)
    accepted = bool(sem.get("accepted")) and bool(rules.get("accepted"))
    problems = str(sem.get("problems") or "")
    if not rules.get("accepted"):
        problems = (problems + "; " if problems else "") + "; ".join(rules.get("problems") or [])
    sem.update({
        "accepted": accepted,
        "problems": problems,
        "reviewer_source": dict(RULES_SOURCE),
        "independent": independent_reviewer(generator, RULES_SOURCE),
        "auxiliary_source": dict(auxiliary),
        "auxiliary_independent": independent_reviewer(generator, auxiliary),
        "rule_review": rules,
    })
    out["semantic_output"] = sem
    cid = str(sem.get("candidate_id") or "") or str(candidate.get("candidate_id") or "")
    if cid:
        record(_workspace(ctx), cid, accepted, problems, "candidate_critic")
    return out


def candidate_isolate(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    if ((params.get('intent_contract') or {}).get('execution_constraints') or {}).get('proposal_only'):
        return {'ok':False,'status':'blocked','error':'用户仅授权研究方案，不能执行候选修改或隔离实验。'}
    candidate = dict(params.get("candidate") or _semantic(params, "candidate") or {})
    observed = _output(params, "observe")
    issue = observed.get("issue") if isinstance(observed.get("issue"), dict) else {}
    value = start_experiment(_workspace(ctx), {
        "issue_id": str(params.get("issue_id") or candidate.get("issue_id") or issue.get("issue_id") or ""),
        "project_id": str(params.get("project_id") or "agent_self_evolution"),
        "hypothesis": str(candidate.get("causal_hypothesis") or ""),
        "intervention": str(candidate.get("change") or ""),
        "baseline": dict(candidate.get("baseline_probe") or {}),
        "success_criteria": list(candidate.get("success_criteria") or []),
        "tests": list(params.get("evidence_refs") or []),
    })
    value["production_effective"] = False
    artifact_type = str(candidate.get("artifact_type") or "")
    workflow_document = candidate.get("workflow_document")
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    if contract.get("workflow_execute_isolated"):
        candidate["workflow_execute_isolated"] = True
    if artifact_type == "workflow" and isinstance(workflow_document, dict) and workflow_document:
        # (2026-12-10) Data-driven orchestration candidate: validate the document
        # and compile it to a TaskGraph in an isolated artifact directory.  The
        # machine receipts (validation + compiled graph) are its execution
        # evidence; no LLM or repository copy is involved.
        validation = _validate_workflow_candidate(workflow_document)
        value["workflow_validation"] = validation
        if validation.get("ok"):
            try:
                value["isolation"] = _isolate_workflow_candidate(ctx, candidate, validation)
            except Exception as exc:  # noqa: BLE001 - isolation error is data
                value["isolation_error"] = f"{type(exc).__name__}: {exc}"[:240]
        else:
            value["isolation_error"] = "workflow validation failed"
        if value.get("isolation"):
            try:
                value["candidate_registration"] = _register_isolated_candidate(
                    ctx, params, candidate, value)
            except Exception as exc:  # noqa: BLE001 - registration is bookkeeping
                value["candidate_registration_error"] = f"{type(exc).__name__}: {exc}"[:240]
        value.setdefault("status", "completed")
        return value
    flow_document = candidate.get("flow_document")
    if artifact_type == "flow" and isinstance(flow_document, dict) and flow_document:
        from pathlib import Path as _Path

        from partner.evolution.flow_candidate import (stage_flow_candidate,
                                                      validate_flow_candidate)

        repo_root = _Path(__file__).resolve().parents[3]
        validation = validate_flow_candidate(repo_root, flow_document)
        value["flow_validation"] = validation
        if not validation.get("ok"):
            value["isolation_error"] = "flow validation failed: " + "; ".join(
                validation.get("problems") or [])[:500]
        else:
            stage = (_Path(_workspace(ctx)) / "state" / "event_runtime" / "isolated"
                     / f"experiment_flow_{str(candidate.get('candidate_id') or 'cand')[:40]}")
            try:
                receipt = stage_flow_candidate(repo_root, flow_document, stage_dir=stage)
                value["isolation"] = {
                    "experiment_id": stage.name,
                    "kind": "flow_candidate",
                    "flow_sha256": validation.get("sha256", ""),
                    "validation_sha256": __import__("hashlib").sha256(
                        __import__("json").dumps(validation, ensure_ascii=False,
                                                 sort_keys=True).encode("utf-8")).hexdigest(),
                    "manifest_sha256": __import__("hashlib").sha256(
                        __import__("json").dumps(receipt, ensure_ascii=False,
                                                 sort_keys=True).encode("utf-8")).hexdigest(),
                    "base_version": validation.get("base_version", ""),
                    "files": [receipt.get("file", ""), receipt.get("index", "")],
                    "stage_dir": str(stage),
                    "production_effective": False,
                }
            except Exception as exc:  # noqa: BLE001 - isolation error is data
                value["isolation_error"] = f"{type(exc).__name__}: {exc}"[:300]
        if value.get("isolation"):
            try:
                value["candidate_registration"] = _register_isolated_candidate(
                    ctx, params, candidate, value)
            except Exception as exc:  # noqa: BLE001
                value["candidate_registration_error"] = f"{type(exc).__name__}: {exc}"[:240]
        if validation.get("ok") and str(contract.get("flow_canary_execute") or "").lower() in {"1", "true", "yes"}:
            try:
                from partner.evolution.flow_canary import (evaluate_flow_candidate,
                                                           scenarios_for_flow)
                requested_scenarios = [str(item) for item in
                                       (contract.get("flow_canary_scenarios") or [])
                                       if str(item).strip()]
                scenario_ids = requested_scenarios or scenarios_for_flow(
                    str(validation.get("name") or ""))
                if scenario_ids:
                    value["flow_canary"] = evaluate_flow_candidate(
                        repo_root, flow_document, scenario_ids=scenario_ids,
                        workspace_root=_workspace(ctx),
                        config_source=_workspace(ctx))
                else:
                    value["flow_canary_error"] = "no canary scenario for flow"
            except Exception as exc:  # noqa: BLE001 - canary failure is data
                value["flow_canary_error"] = f"{type(exc).__name__}: {exc}"[:300]
        if append_evolution_event is not None:
            try:
                append_evolution_event(
                    _workspace(ctx),
                    "flow/candidate_validated" if validation.get("ok") else "flow/candidate_staged",
                    subject_id=str(candidate.get("candidate_id") or ""),
                    project_id=str(params.get("project_id") or "agent_self_evolution"),
                    payload={"flow_name": validation.get("name"),
                             "flow_version": validation.get("version"),
                             "base_version": validation.get("base_version"),
                             "ok": bool(validation.get("ok")),
                             "problems": list(validation.get("problems") or [])[:10],
                             "flow_sha256": validation.get("sha256"),
                             "stage_dir": str((value.get("isolation") or {}).get("stage_dir") or "")},
                    idempotency_key=f"flow-candidate:{candidate.get('candidate_id')}:{validation.get('sha256')}",
                )
            except Exception:  # noqa: BLE001 - ledger is bookkeeping
                pass
        value.setdefault("status", "completed" if validation.get("ok") else "failed")
        return value
    critic = _semantic(params, "critic")
    if critic.get("accepted") and candidate.get("unified_diff"):
        from partner.runtime.matched_execution import isolate
        held_out = (candidate.get("held_out_tests")
                    or _semantic(params, "tests").get("held_out_tests")
                    or _semantic(params, "freeze").get("held_out_tests")
                    or (contract.get("held_out_tests") or []))
        if held_out:
            candidate = {**candidate, "held_out_tests": list(held_out)}
        try:
            isolation = isolate(_workspace(ctx), candidate)
            if isolation.get("error") or isolation.get("ok") is False:
                value["isolation_error"] = str(isolation.get("reason") or isolation.get("error"))
                value["isolation_structured_error"] = isolation.get("error")
            else:
                value["isolation"] = isolation
                value["files"] = [value["isolation"]["directory"] + "/manifest.json"]
        except (OSError, ValueError) as exc:
            value["isolation_error"] = str(exc)
            # Fallback: light isolated runner still gives promotion_decide a real exit_code
            from partner.observe.isolated_runner import run_fallback_isolated
            fb = run_fallback_isolated(_workspace(ctx), candidate)
            value["fallback_isolation"] = fb
            if fb.get("applied"):
                value["isolation_error"] = None
                value["isolation"] = {
                    "directory": "<fallback>",
                    "manifest_sha256": "",
                    "experiment_id": "fallback_" + str(int(time.time())),
                    "tests": [],
                    "regression_tests": [],
                    "fallback": True,
                    "sanity_test": fb.get("sanity_test", ""),
                    "exit_code": fb.get("exit_code"),
                }
    else:
        value["isolation_error"] = "No accepted executable patch with preexisting tests"
    cid = str(candidate.get("candidate_id") or "")
    if cid:
        from partner.evolution.critic_calibration import outcome as calibration_outcome
        iso = value.get("isolation") or {}
        calibration_outcome(_workspace(ctx), cid,
                            "isolate_ok" if iso.get("experiment_id") else "isolate_failed")
    # (2026-12-10) A successfully isolated code-patch candidate becomes a
    # governed candidate record: the promotion decision must be able to load it,
    # and the isolated receipts are its execution evidence.  Best-effort: a
    # registration failure must not destroy the isolation result.
    value.setdefault("candidate_id", cid)
    if cid and (value.get("isolation") or {}).get("experiment_id"):
        try:
            value["candidate_registration"] = _register_isolated_candidate(
                ctx, params, candidate, value)
        except Exception as exc:  # noqa: BLE001 - registration is bookkeeping
            value["candidate_registration_error"] = f"{type(exc).__name__}: {exc}"[:240]
    value.setdefault("status", "completed" if value.get("ok") else "failed")
    return value


def _validate_workflow_candidate(document: Any) -> dict[str, Any]:
    """Validate a workflow document and compile it to a TaskGraph (no side effects)."""

    from partner.orchestration.workflow import Workflow, WorkflowError

    text = (document or {}).get("name") if isinstance(document, dict) else ""
    try:
        workflow = Workflow.from_dict(document)
        problems = list(workflow.validate())
        graph = workflow.to_graph()
    except (WorkflowError, ValueError, TypeError, KeyError) as exc:
        return {"ok": False, "problems": [f"{type(exc).__name__}: {exc}"[:300]],
                "name": str(text or "")[:80], "steps": 0}
    return {
        "ok": not problems,
        "problems": problems,
        "name": workflow.name,
        "version": workflow.version,
        "steps": len(workflow.steps),
        "step_kinds": sorted({str(step.kind) for step in workflow.steps}),
        "graph_tasks": len(getattr(graph, "tasks", {}) or {}),
    }


def _isolate_workflow_candidate(ctx: Any, candidate: dict[str, Any],
                                validation: dict[str, Any]) -> dict[str, Any]:
    """Persist the candidate workflow + validation receipt in an isolated dir."""

    import hashlib
    import uuid
    from pathlib import Path
    from partner.runtime.action_execution import write_json

    workspace = Path(_workspace(ctx))
    root = (workspace / "state" / "event_runtime" / "isolated"
            / f"experiment_wf_{uuid.uuid4().hex}")
    root.mkdir(parents=True, exist_ok=True)
    document = dict(candidate.get("workflow_document") or {})
    document_text = json.dumps(document, ensure_ascii=False, sort_keys=True)
    document_sha = hashlib.sha256(document_text.encode("utf-8")).hexdigest()
    (root / "candidate_workflow.json").write_text(document_text, encoding="utf-8")
    write_json(root / "validation.json", validation)
    manifest = {
        "experiment_id": root.name,
        "kind": "workflow_candidate",
        "workflow_sha256": document_sha,
        "validation_sha256": hashlib.sha256(
            json.dumps(validation, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        "validation": validation,
        "production_effective": False,
    }
    write_json(root / "manifest.json", manifest)
    execution = {"status": "skipped",
                 "reason": "workflow execute-isolated not requested"}
    if candidate.get("workflow_execute_isolated"):
        try:
            from pathlib import Path as _Path
            from partner.evolution.production_apply import repo_root_from_workspace
            from partner.orchestration.workflow import Workflow, WorkflowRunner
            from partner.runtime.matched_execution import snapshot_repo

            repo = _Path(repo_root_from_workspace(str(workspace)))
            isolated_repo = snapshot_repo(workspace, repo=repo)
            # Credentials stay in memory: the isolated subagent gets the provider
            # built from the original workspace, never a config copy in the snapshot.
            provider_holder = {}

            def _isolated_step_runner(task: Any) -> Any:
                from partner.kernel.ports import eval_task_runner
                from partner.orchestration.subagent import SubagentRunner
                from partner.llm.seam import build_provider

                kind = str(task.kind)
                budget = dict(task.input or {})
                if kind == "eval":
                    return eval_task_runner()(isolated_repo, budget)
                prompt = str(budget.get("prompt") or "").strip()
                if not prompt:
                    return ("failed", {}, {}, "prompt is required")
                if "provider" not in provider_holder:
                    provider_holder["provider"] = build_provider(str(workspace), "")
                result = SubagentRunner(isolated_repo,
                                        llm=provider_holder["provider"]).run(
                    prompt, title=str(task.title or ""))
                status = "succeeded" if result["status"] == "done" else "failed"
                return (status,
                        {"status": result["status"], "text": result["text"]},
                        {"session_id": result["session_id"], "steps": result["steps"]},
                        "" if status == "succeeded" else str(result["error"] or result["status"]))

            run = WorkflowRunner(isolated_repo, step_runner=_isolated_step_runner).run(
                Workflow.from_dict(document), dispatch="inline")
            steps = {str(sid): str((row or {}).get("status"))
                     for sid, row in (run.get("steps") or {}).items()}
            execution = {
                "status": str(run.get("status") or ""),
                "run_id": str(run.get("run_id") or ""),
                "steps": steps,
                "snapshot": str(isolated_repo),
                "ok": (str(run.get("status") or "") == "completed"
                       and all(value == "succeeded" for value in steps.values())),
            }
        except Exception as exc:  # noqa: BLE001 - execution failure is evidence
            execution = {"status": "failed", "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"[:300]}
    write_json(root / "execution.json", execution)
    return {
        "experiment_id": root.name,
        "execution": execution,
        "execution_path": str(root / "execution.json"),
        "kind": "workflow",
        "workflow_sha256": document_sha,
        "validation_sha256": manifest["validation_sha256"],
        "manifest_sha256": hashlib.sha256(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        "validation": validation,
        "document_path": str(root / "candidate_workflow.json"),
        "manifest_path": str(root / "manifest.json"),
    }


def _register_isolated_candidate(ctx: Any, params: dict[str, Any],
                                 candidate: dict[str, Any],
                                 isolate_value: dict[str, Any]) -> dict[str, Any]:
    """Dispatch registration by candidate artifact type."""

    artifact_type = str(candidate.get("artifact_type") or "")
    if artifact_type == "workflow":
        return _register_workflow_candidate(ctx, params, candidate, isolate_value)
    if artifact_type == "flow":
        return _register_flow_candidate(ctx, params, candidate, isolate_value)
    return _register_code_patch_candidate(ctx, params, candidate, isolate_value)


def _register_workflow_candidate(ctx: Any, params: dict[str, Any],
                                 candidate: dict[str, Any],
                                 isolate_value: dict[str, Any]) -> dict[str, Any]:
    from partner.governance.candidate_skills import register_candidate_skill

    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    isolation = isolate_value.get("isolation") if isinstance(isolate_value.get("isolation"), dict) else {}
    experiment_id = str((isolate_value.get("experiment") or {}).get("experiment_id") or "")
    workflow_experiment = str(isolation.get("experiment_id") or "")
    candidate_id = str(candidate.get("candidate_id") or "")
    if not candidate_id or not experiment_id or not workflow_experiment:
        raise ValueError("candidate_id, experiment and workflow experiment are required")
    refs = [str(value) for value in (contract.get("evidence_refs") or []) if str(value)]
    if not refs:
        refs = [f"job:{getattr(ctx, 'job_id', '')}" if getattr(ctx, "job_id", "") else "job:unknown"]
    target = [str(value) for value in (candidate.get("target_files") or []) if str(value)]
    if not target:
        target = [f"workflows/{str((candidate.get('workflow_document') or {}).get('name') or 'candidate')}.json"]
    instances = [str(value) for value in (contract.get("allowed_instances") or []) if str(value)] or ["01"]
    return register_candidate_skill(_workspace(ctx), {
        "candidate_id": candidate_id,
        "status": "candidate",
        "artifact_type": "workflow",
        "title": f"编排文档候选：{', '.join(target[:2])}"[:200],
        "project_id": str(params.get("project_id") or "agent_self_evolution"),
        "experiment_id": experiment_id,
        "source_episode_ids": refs[:10],
        "success_criteria": [str(value) for value in (candidate.get("success_criteria") or [])
                             if str(value)] or ["workflow validates and compiles"],
        "applicability": target[:3],
        "intervention": str(candidate.get("change") or "")[:2000],
        "baseline": {"workflow_experiment": workflow_experiment,
                     "workflow_sha256": str(isolation.get("workflow_sha256") or "")},
        "execution_contract": {
            "ready": False,
            "kind": "workflow",
            "workflow_experiment": workflow_experiment,
            "workflow_sha256": str(isolation.get("workflow_sha256") or ""),
            "validation_sha256": str(isolation.get("validation_sha256") or ""),
            "execution_status": str((isolation.get("execution") or {}).get("status") or ""),
            "execution_ok": bool((isolation.get("execution") or {}).get("ok")),
            "allowed_instances": instances,
            "default_params": {},
            "business_delta": bool(contract.get("business_delta")),
        },
        "evaluation_contract": {
            "ready": True,
            "kind": "workflow_validation",
            "workflow_experiment": workflow_experiment,
            "allowed_instances": instances,
        },
        "rollback": str(candidate.get("rollback") or "discard the workflow candidate"),
    })


def _register_flow_candidate(ctx: Any, params: dict[str, Any],
                             candidate: dict[str, Any],
                             isolate_value: dict[str, Any]) -> dict[str, Any]:
    """Register a validated, staged Event Flow candidate."""

    from partner.governance.candidate_skills import register_candidate_skill

    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    isolation = isolate_value.get("isolation") if isinstance(isolate_value.get("isolation"), dict) else {}
    experiment_id = str((isolate_value.get("experiment") or {}).get("experiment_id") or "")
    flow_experiment = str(isolation.get("experiment_id") or "")
    candidate_id = str(candidate.get("candidate_id") or "")
    if not candidate_id or not experiment_id or not flow_experiment:
        raise ValueError("candidate_id, experiment and flow experiment are required")
    refs = [str(value) for value in (contract.get("evidence_refs") or []) if str(value)]
    if not refs:
        refs = [f"job:{getattr(ctx, 'job_id', '')}" if getattr(ctx, "job_id", "") else "job:unknown"]
    target = [str(value) for value in (candidate.get("target_files") or []) if str(value)]
    instances = [str(value) for value in (contract.get("allowed_instances") or []) if str(value)] or ["01"]
    return register_candidate_skill(_workspace(ctx), {
        "candidate_id": candidate_id,
        "status": "candidate",
        "artifact_type": "flow",
        "title": f"事件流候选：{', '.join(target[:2])}"[:200],
        "project_id": str(params.get("project_id") or "agent_self_evolution"),
        "experiment_id": experiment_id,
        "source_episode_ids": refs[:10],
        "success_criteria": [str(value) for value in (candidate.get("success_criteria") or [])
                             if str(value)] or ["flow validates and loads"],
        "applicability": target[:3],
        "intervention": str(candidate.get("change") or "")[:2000],
        "baseline": {"flow_experiment": flow_experiment,
                     "base_version": str(isolation.get("base_version") or ""),
                     "flow_sha256": str(isolation.get("flow_sha256") or "")},
        "execution_contract": {
            "ready": False,
            "kind": "flow",
            "flow_experiment": flow_experiment,
            "flow_sha256": str(isolation.get("flow_sha256") or ""),
            "validation_sha256": str(isolation.get("validation_sha256") or ""),
            "base_version": str(isolation.get("base_version") or ""),
            "allowed_instances": instances,
            "default_params": {},
            "business_delta": bool(contract.get("business_delta")),
        },
        "evaluation_contract": {
            "ready": True,
            "kind": "flow_validation",
            "flow_experiment": flow_experiment,
            "allowed_instances": instances,
        },
        "rollback": str(candidate.get("rollback") or "remove the flow version and restore index.json"),
    })


def _register_code_patch_candidate(ctx: Any, params: dict[str, Any],
                                   candidate: dict[str, Any],
                                   isolate_value: dict[str, Any]) -> dict[str, Any]:
    """Register an isolated code-patch candidate with its execution evidence."""

    from partner.governance.candidate_skills import register_candidate_skill

    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    isolation = isolate_value.get("isolation") if isinstance(isolate_value.get("isolation"), dict) else {}
    experiment_id = str((isolate_value.get("experiment") or {}).get("experiment_id")
                        or isolate_value.get("experiment_id") or "")
    isolation_experiment = str(isolation.get("experiment_id") or experiment_id)
    candidate_id = str(candidate.get("candidate_id") or "")
    if not candidate_id or not experiment_id or not isolation_experiment:
        raise ValueError("candidate_id and isolation experiment are required")
    refs = [str(value) for value in (contract.get("evidence_refs") or []) if str(value)]
    if not refs:
        refs = [f"job:{getattr(ctx, 'job_id', '')}" if getattr(ctx, "job_id", "") else "job:unknown"]
    criteria = [str(value) for value in (candidate.get("success_criteria") or []) if str(value)]
    if not criteria:
        criteria = [str(value) for value in (candidate.get("reproducer_tests") or []) if str(value)]
    if not criteria:
        criteria = ["isolated reproducer passes and no new regression"]
    applicability = [str(value) for value in (candidate.get("target_files") or []) if str(value)]
    if not applicability:
        applicability = [str(candidate.get("target") or "partner/")]
    instances = [str(value) for value in (contract.get("allowed_instances") or []) if str(value)] or ["01"]
    return register_candidate_skill(_workspace(ctx), {
        "candidate_id": candidate_id,
        "status": "candidate",
        "artifact_type": "code_patch",
        "title": f"代码补丁候选：{', '.join(applicability[:2])}"[:200],
        "project_id": str(params.get("project_id") or "agent_self_evolution"),
        "experiment_id": experiment_id,
        "source_episode_ids": refs[:10],
        "success_criteria": criteria[:10],
        "applicability": applicability[:3],
        "intervention": str(candidate.get("change") or candidate.get("causal_hypothesis") or "")[:2000],
        "baseline": {"isolation_experiment": isolation_experiment,
                     "manifest_sha256": str(isolation.get("manifest_sha256") or "")},
        "execution_contract": {
            # A code-patch candidate cannot satisfy the Event execution contract;
            # its machine-run isolated receipts are the execution evidence.
            "ready": False,
            "kind": "code_patch",
            "isolation_experiment": isolation_experiment,
            "manifest_sha256": str(isolation.get("manifest_sha256") or ""),
            "allowed_instances": instances,
            "default_params": {},
            "business_delta": bool(contract.get("business_delta")),
        },
        "evaluation_contract": {
            "ready": True,
            "kind": "isolated_pytest",
            "isolation_experiment": isolation_experiment,
            "manifest_sha256": str(isolation.get("manifest_sha256") or ""),
            "allowed_instances": instances,
        },
        "rollback": str(candidate.get("rollback") or "revert only the isolated candidate"),
    })


def _execution_record(kind: str):
    def handler(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
        from partner.runtime.matched_execution import execute
        isolated = _output(params, "isolate").get("isolation") or {}
        result = {"executed": False, "exit_code": None,
                  "reason": f"{kind} has no trusted isolated runner result"}
        if isolated.get("experiment_id"):
            try:
                result = execute(_workspace(_ctx), isolated["experiment_id"], kind)
            except (OSError, ValueError, KeyError) as exc:
                result["reason"] = str(exc)
        elif isolated.get("fallback") and kind == "candidate":
            # Reuse fallback_isolation already computed in candidate_isolate
            fb = _output(params, "isolate").get("fallback_isolation") or {}
            result = {
                "executed": bool(fb.get("applied")),
                "exit_code": fb.get("exit_code"),
                "reason": "fallback_isolation reused",
                "fallback": True,
            }
        executed = result.get("executed") is True
        return {"ok": True, "status": "completed",
                "semantic_output": result,
                "summary": (f"{kind} 隔离执行结果已登记" if executed else
                            f"{kind} 缺少隔离执行证据，标记为 inconclusive"),
                "production_effective": False}
    return handler


def matched_compare(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    isolate = _output(params, "isolate")
    flow_validation = isolate.get("flow_validation")
    validation = isolate.get("workflow_validation")
    if isinstance(flow_validation, dict):
        comparison = _compare_flow_candidate(_ctx, params, flow_validation, isolate)
    elif isinstance(validation, dict):
        comparison = _compare_workflow_candidate(_ctx, params, validation, isolate)
    else:
        before = dict(params.get("baseline") or _semantic(params, "baseline") or {})
        after = dict(params.get("candidate_result") or _semantic(params, "candidate_run") or {})
        from partner.runtime.matched_execution import compare
        comparison = compare(_workspace(_ctx), before, after)
    from pathlib import Path
    from partner.runtime.action_execution import write_json
    path = Path(_workspace(_ctx)) / 'state/event_runtime/comparisons' / (str(params.get('flow_id') or 'standalone') + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, comparison)
    comparison['evidence_refs'] = comparison['evidence_refs'] + [str(path)]
    return {"ok": True, "status": "completed", "semantic_output": comparison,
            "evidence_refs": comparison["evidence_refs"],
            "summary": "隔离匹配比较：" + comparison["decision"], "production_effective": False}


def _compare_flow_candidate(ctx: Any, params: dict[str, Any],
                           validation: dict[str, Any],
                           isolate: dict[str, Any]) -> dict[str, Any]:
    """Deterministic comparison for a data-only Event Flow candidate.

    baseline = committed flow definitions validate and the default registry
    loads; candidate = the proposed version passes schema/graph/event checks.
    The validation receipts are the machine evidence; no model verdict is used.
    """

    from pathlib import Path

    from partner.kernel.ports import flow_definitions as _flow_definitions

    workspace = Path(_workspace(ctx))
    baseline_ok, baseline_problems = True, []
    try:
        active, _versions = _flow_definitions()
        if not active:
            baseline_ok = False
            baseline_problems.append("no active flow definitions")
    except Exception as exc:  # noqa: BLE001
        baseline_ok = False
        baseline_problems.append(f"{type(exc).__name__}: {exc}")
    candidate_ok = bool(validation.get("ok"))
    problems = list(validation.get("problems") or [])
    canary = isolate.get("flow_canary") if isinstance(isolate.get("flow_canary"), dict) else {}
    canary_ok = bool(canary.get("ok")) and str(canary.get("decision") or "") == "promoted"
    criteria: dict[str, Any] = {}
    if canary:
        criteria["flow_canary"] = {
            "ok": bool(canary.get("ok")),
            "decision": str(canary.get("decision") or ""),
            "baseline_seconds": canary.get("baseline_seconds"),
            "candidate_seconds": canary.get("candidate_seconds"),
            "speedup_ratio": canary.get("speedup_ratio"),
            "scenario_ids": list(canary.get("scenario_ids") or []),
            "evidence_refs": list(canary.get("evidence_refs") or [])[:5],
        }
        if not canary_ok:
            candidate_ok = False
            problems.extend(["behavioural canary: " + str(canary.get("decision") or "not promoted")])
    improved = candidate_ok and (canary_ok if canary else True)
    regression_passed = baseline_ok and (canary_ok if canary else True)
    decision = ("promoted" if improved and regression_passed
                else "rejected" if not candidate_ok
                else "inconclusive")
    isolation = isolate.get("isolation") if isinstance(isolate.get("isolation"), dict) else {}
    evidence_refs = [str(isolation.get("stage_dir") or ""),
                     str(isolation.get("document_path") or ""),
                     str(isolation.get("manifest_path") or "")]
    evidence_refs += [str(value) for value in (canary.get("evidence_refs") or [])[:5]]
    if not any(evidence_refs):
        evidence_refs = [str(workspace / "state" / "event_runtime" / "isolated")]
    evidence_refs = [row for row in evidence_refs if row]
    return {
        "decision": decision,
        "improved": improved,
        "regression_passed": regression_passed,
        "candidate_valid": candidate_ok,
        "baseline_ok": baseline_ok,
        "problems": problems,
        "baseline_problems": baseline_problems,
        "evidence_refs": evidence_refs,
        "metrics_before": {"flow_valid": 0 if not baseline_ok else 1},
        "metrics_after": {"flow_valid": 1 if candidate_ok else 0},
        "breakdown": {"workflow": {"ok": candidate_ok, "kind": "flow"}},
        "criteria_results": criteria,
        "summary": ("flow candidate validated" if candidate_ok
                    else "flow candidate rejected: " + "; ".join(problems)[:300]),
    }


def _compare_workflow_candidate(ctx: Any, params: dict[str, Any],
                                validation: dict[str, Any],
                                isolate: dict[str, Any]) -> dict[str, Any]:
    """Deterministic comparison for a workflow document candidate.

    baseline = every existing workspace workflow still validates/compiles;
    candidate = the proposed document validates/compiles.  No model verdict is
    involved; the validation receipts are the evidence.
    """

    from pathlib import Path
    workspace = Path(_workspace(ctx))
    baseline_ok, baseline_problems = True, []
    workflows_dir = workspace / "workflows"
    if workflows_dir.is_dir():
        for path in sorted(workflows_dir.glob("*.json")):
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                baseline_ok = False
                baseline_problems.append(f"{path.name}: {exc}")
                continue
            result = _validate_workflow_candidate(document)
            if not result.get("ok"):
                baseline_ok = False
                baseline_problems.extend(f"{path.name}: {row}"
                                         for row in result.get("problems") or [])
    candidate_ok = bool(validation.get("ok"))
    problems = list(validation.get("problems") or [])
    nested_isolation = isolate.get("isolation") if isinstance(isolate.get("isolation"), dict) else {}
    execution = isolate.get("execution") if isinstance(isolate.get("execution"), dict) else {}
    if not execution and isinstance(nested_isolation.get("execution"), dict):
        execution = nested_isolation["execution"]
    execution_requested = (bool(isolate.get("execution_path")
                               or nested_isolation.get("execution_path"))
                          and str(execution.get("status") or "skipped") != "skipped")
    execution_ok = (not execution_requested) or bool(execution.get("ok"))
    if execution_requested and not execution_ok:
        problems = problems + [f"isolated workflow execution failed: {execution.get('status')} "
                               f"{execution.get('error') or ''}".strip()]
    improved = candidate_ok and execution_ok
    regression_passed = baseline_ok
    decision = ("promoted" if improved and regression_passed
                else "rejected" if not candidate_ok
                else "inconclusive")
    isolation = isolate.get("isolation") if isinstance(isolate.get("isolation"), dict) else {}
    evidence_refs = [str(isolation.get("manifest_path") or ""),
                     str(isolation.get("document_path") or ""),
                     str(isolate.get("execution_path") or "")]
    evidence_refs = [row for row in evidence_refs if row]
    return {
        "decision": decision,
        "improved": improved,
        "regression_passed": regression_passed,
        "criteria_results": {
            "matched_tests": candidate_ok,
            "workflow_executed": execution_ok,
            "target_defect_fixed": improved,
            "no_new_regression": regression_passed,
        },
        "breakdown": {
            "workflow": validation,
            "baseline_problems": baseline_problems[:10],
        },
        "metrics_before": {"candidate_workflow_valid": 0,
                           "existing_workflows_valid": 1 if baseline_ok else 0},
        "metrics_after": {"candidate_workflow_valid": 1 if candidate_ok else 0,
                          "existing_workflows_valid": 1 if baseline_ok else 0},
        "evidence_refs": evidence_refs,
    }


def flow_canary_gate(requested: str, report: Any) -> tuple[str, str, Dict[str, Any]]:
    """Fail-closed promotion gate for Event Flow candidates.

    A flow candidate may be promoted only when a behavioural canary report says
    promoted (all scenarios passed and candidate is not slower).
    """

    if str(requested) != "promoted":
        return requested, "", {}
    if not isinstance(report, dict) or not report:
        return ("inconclusive",
                "事件流候选必须提供行为 canary 报告（promotion 不接收无行为证据的 flow 晋升）",
                {"ok": False, "reason": "missing canary report"})
    summary = {
        "ok": bool(report.get("ok")),
        "decision": str(report.get("decision") or ""),
        "scenario_ids": list(report.get("scenario_ids") or []),
        "baseline_seconds": report.get("baseline_seconds"),
        "candidate_seconds": report.get("candidate_seconds"),
        "speedup_ratio": report.get("speedup_ratio"),
        "evidence_refs": list(report.get("evidence_refs") or [])[:5],
    }
    if not summary["ok"] or summary["decision"] != "promoted":
        return ("inconclusive",
                "事件流行为 canary 未通过：decision=" + (summary["decision"] or "unknown"),
                summary)
    return requested, "", summary


def apply_evidence_gate_to_promotion(
    workspace: str | Path, *, params: dict[str, Any], comparison: dict[str, Any],
    value: dict[str, Any], evidence_paths: list[str], metrics_before: dict[str, Any],
    metrics_after: dict[str, Any], requested: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply the evidence-gate verdict at the real promotion call site.

    record_only (default) records the verdict/divergence without changing the
    existing promotion decision.  enforce may only downgrade a promotion to
    rejected/inconclusive; it never upgrades or weakens the existing gates.
    """

    try:
        from partner.events.evidence_gate import (
            apply_to_promotion, contract_from_experiment, load_settings,
        )
        settings = load_settings(workspace)
        if not settings.get("enabled", True):
            return value, {"skipped": "disabled"}
        decision = value.get("decision") if isinstance(value.get("decision"), dict) else {}
        candidate = _semantic(params, "candidate")
        candidate_id = str(params.get("candidate_id") or candidate.get("candidate_id") or "")
        experiment_id = str(decision.get("experiment_id") or value.get("experiment_id")
                            or params.get("experiment_id") or candidate_id or "")
        if not experiment_id:
            return value, {"skipped": "no_experiment_id"}
        review = params.get("critic") if isinstance(params.get("critic"), dict) else _semantic(params, "critic")
        comparison_metrics = comparison.get("metrics") if isinstance(comparison.get("metrics"), dict) else {}
        b_metrics = comparison_metrics.get("baseline") if isinstance(comparison_metrics.get("baseline"), dict) else {}
        a_metrics = comparison_metrics.get("candidate") if isinstance(comparison_metrics.get("candidate"), dict) else {}
        held_out = {
            "tests": list(comparison.get("held_out_tests") or []),
            "baseline": {"total": int(b_metrics.get("held_out_total") or 0),
                         "passed": int(b_metrics.get("held_out_passed") or 0)},
            "candidate": {"total": int(a_metrics.get("held_out_total") or 0),
                          "passed": int(a_metrics.get("held_out_passed") or 0)},
        }
        payload = {
            "experiment_id": experiment_id,
            "candidate_id": candidate_id,
            "project_id": str(params.get("project_id") or "agent_self_evolution"),
            "decision": str(requested or value.get("status") or ""),
            "evidence": [str(p) for p in evidence_paths],
            "baseline_metrics": dict(metrics_before),
            "candidate_metrics": dict(metrics_after),
            "review": review if isinstance(review, dict) else {},
            "counterfactual": comparison.get("counterfactual"),
            "held_out": held_out,
            "outcome_contract": (params.get("outcome_contract")
                                 if isinstance(params.get("outcome_contract"), dict)
                                 else candidate.get("outcome_contract") or {}),
        }
        contract = contract_from_experiment(workspace, payload)
        if not isinstance(contract, dict) or not contract:
            return value, {"skipped": "no_contract"}
        gate = apply_to_promotion(
            value, contract, workspace=workspace, mode=str(settings.get("mode") or "record_only"),
            anchor_dir=settings.get("anchor_dir") or None,
            existing_promotion=str(value.get("status") or requested or ""),
        )
        new_value = dict(gate.get("promotion") or value)
        verdict = gate.get("verdict") if isinstance(gate.get("verdict"), dict) else {}
        info = {
            "mode": gate.get("mode"),
            "contract_id": str(contract.get("contract_id") or ""),
            "verdict": verdict.get("verdict"),
            "promotion_allowed": verdict.get("promotion_allowed"),
            "blocked": bool(gate.get("blocked")),
            "reasons": list(verdict.get("reasons") or [])[:6],
            "divergence": gate.get("divergence"),
            "counterfactual": contract.get("counterfactual") or {},
        }
        new_value["evidence_gate"] = info
        if info["blocked"]:
            new_value["production_effective"] = False
            new_value["reason"] = ((str(new_value.get("reason") or "") + "；" if new_value.get("reason") else "")
                                   + "evidence_gate enforce 拦截："
                                   + "；".join(str(r) for r in info["reasons"][:3])).strip("；")
        return new_value, info
    except Exception as exc:  # noqa: BLE001 - gate must not crash the host; record the failure
        return value, {"error": f"{type(exc).__name__}: {exc}"[:300]}


def promotion_decide(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    if ((params.get('intent_contract') or {}).get('execution_constraints') or {}).get('proposal_only'):
        return {'ok':False,'status':'blocked','error':'用户仅授权研究方案，不能晋升或应用修改。'}
    comparison = _semantic(params, "compare")
    requested = str(comparison.get("decision") or "inconclusive")
    isolate = _output(params, "isolate")
    experiment = isolate.get("experiment") if isinstance(isolate.get("experiment"), dict) else {}
    candidate = _semantic(params, "candidate")
    registered = None
    if requested == 'promoted':
        from partner.governance.candidate_execution import load_candidate, validate_execution_contract
        registered = load_candidate(_workspace(ctx), str(candidate.get('candidate_id') or ''))
        contract_ready, contract_reason = (
            validate_execution_contract(registered.get('execution_contract'))
            if registered else (False, "candidate not registered"))
        execution_contract = (registered or {}).get('execution_contract') or {}
        artifact_type = str((registered or {}).get('artifact_type') or "")
        isolation_experiment = str(execution_contract.get("isolation_experiment")
                                   or execution_contract.get("workflow_experiment")
                                   or execution_contract.get("flow_experiment") or "")
        isolation_contract = bool(registered and execution_contract
                                  and isolation_experiment
                                  and artifact_type in {"code_patch", "workflow", "flow"})
        if not (registered and (contract_ready or isolation_contract)):
            requested = 'inconclusive'
            params = {**params, 'reason': (contract_reason or '') +
                      '；隔离候选通过匹配测试，但尚未绑定可治理的执行契约；保留候选，未应用生产代码。'}
        elif isolation_contract and not contract_ready:
            criteria = dict(comparison.get("criteria_results") or {})
            criteria["execution_evidence"] = {
                "kind": ("isolated_workflow" if artifact_type == "workflow"
                         else "isolated_flow" if artifact_type == "flow"
                         else "isolated_code_patch"),
                "experiment": isolation_experiment,
                "manifest_sha256": (execution_contract.get("manifest_sha256")
                                    or execution_contract.get("validation_sha256")),
                "workflow_sha256": execution_contract.get("workflow_sha256", ""),
            }
            params = {**params, 'criteria_results': criteria}
    criteria = dict(params.get("criteria_results") or comparison.get("criteria_results") or {})
    if requested == "promoted" and str((registered or {}).get("artifact_type") or "") == "flow":
        intent_contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
        canary_report = (params.get("canary_report") or params.get("flow_canary")
                         or intent_contract.get("flow_canary")
                         or isolate.get("flow_canary"))
        requested, canary_reason, canary_summary = flow_canary_gate(requested, canary_report)
        if canary_summary:
            criteria["flow_canary"] = canary_summary
        if canary_reason:
            params = {**params, "reason": ((params.get("reason") or "") + "；" + canary_reason).strip("；")}
    # E1: promotion depends on deterministic evidence, not on the model's self-
    # assessment.  Expose an explicit deterministic-pass summary: regression
    # tests passed (machine run) + evidence files actually exist.
    evidence_paths = [str(ref) for ref in (comparison.get("evidence_refs") or [])]
    deterministic_pass = bool(comparison.get("regression_passed"))
    try:
        from pathlib import Path
        existing = [p for p in evidence_paths if Path(p).is_file()]
    except Exception:
        existing = []
    deterministic = {
        "regression_passed": bool(comparison.get("regression_passed")),
        "evidence_files_exist": len(existing),
        "evidence_files_total": len(evidence_paths),
        "model_verdict_only": False,
        "pass": deterministic_pass and len(existing) > 0,
    }
    criteria["deterministic_evidence"] = deterministic
    # C2 (CREAM, arXiv 2410.12735): refuse an overconfident promote when the
    # supporting signals contradict each other or metrics are near-equal/missing.
    from partner.evolution.promotion_consistency import check as pc_check
    from partner.evolution.promotion_consistency import record as pc_record
    from partner.evolution.promotion_consistency import history_conflict as pc_conflict
    # (2026-12-10) Derive deterministic before/after metrics from the isolated
    # comparison when the caller did not supply any: otherwise CREAM flags
    # "missing_metrics_comparison" and every promoted comparison is downgraded.
    metrics_before = dict(params.get("metrics_before")
                          or comparison.get("metrics_before") or {})
    metrics_after = dict(params.get("metrics_after")
                         or comparison.get("metrics_after") or {})
    if not metrics_before and not metrics_after:
        breakdown = comparison.get("breakdown") if isinstance(comparison.get("breakdown"), dict) else {}
        workflow_validation = breakdown.get("workflow") if isinstance(breakdown.get("workflow"), dict) else None
        if workflow_validation is not None:
            metrics_before = {"candidate_workflow_valid": 0}
            metrics_after = {"candidate_workflow_valid": 1 if workflow_validation.get("ok") else 0}
            breakdown = {}
        fixed = len(breakdown.get("target_fixed") or [])
        target_regressed = len(breakdown.get("target_regressed") or [])
        new_regressions = len(breakdown.get("new_regressions") or [])
        blockers = len(breakdown.get("existing_blockers") or [])
        metrics_before = {"failing_cases": fixed + blockers,
                          "new_regressions": 0,
                          "target_regressions": 0}
        metrics_after = {"failing_cases": target_regressed + new_regressions + blockers,
                         "new_regressions": new_regressions,
                         "target_regressions": target_regressed}
    pc_flags, pc_existing = pc_check(comparison, metrics_before, metrics_after,
                                     evidence_paths)
    criteria["consistency_regularization"] = {"flags": pc_flags, "pass": not pc_flags,
                                              "evidence_files_exist": pc_existing}
    pc_reason = ""
    if pc_flags and requested == "promoted":
        requested = "inconclusive"
        pc_reason = ("CREAM 一致性约束：低一致性证据不支持晋升（" + ",".join(pc_flags)
                     + "），保留候选未应用生产代码。")
    prev_decision = pc_conflict(_workspace(ctx), str(params.get("candidate_id")
                                                     or candidate.get("candidate_id") or ""), requested)
    if prev_decision and requested == "promoted":
        requested = "inconclusive"
        pc_reason += ("历史判定冲突（上次=" + prev_decision + "），按低一致性降级。")
    # C3 (arXiv 2604.18131): structured outcome contract + paired held-out metrics.
    from partner.evolution.outcome_gate import outcome_gate_for, paired_metrics_gate
    if requested == "promoted":
        paired_ok, paired_reason = paired_metrics_gate(comparison)
        criteria["paired_metrics"] = {"ok": paired_ok, "reason": paired_reason}
        if not paired_ok:
            requested = "inconclusive"
            pc_reason += ("C3 同题对照：" + paired_reason + "；保留候选未应用生产代码。")
    if requested == "promoted":
        reg_contract = (registered or {}).get("execution_contract") or {}
        intent_contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
        bd = params.get("business_delta")
        if bd is None:
            bd = reg_contract.get("business_delta")
        if bd is None:
            bd = intent_contract.get("business_delta")
        outcome_refs = list(evidence_paths) + [str(value) for value in
                                               (intent_contract.get("outcome_evidence") or [])
                                               if str(value)]
        outcome_contract = params.get("outcome_contract")
        if outcome_contract is None:
            outcome_contract = candidate.get("outcome_contract")
        if outcome_contract is None:
            outcome_contract = reg_contract.get("outcome_contract")
        if outcome_contract is None:
            outcome_contract = intent_contract.get("outcome_contract")
        c3_ok, c3_reason = outcome_gate_for(
            comparison, bd, outcome_refs, outcome_contract=outcome_contract,
            workspace=_workspace(ctx))
        criteria["outcome_based"] = {"ok": c3_ok, "reason": c3_reason}
        if not c3_ok:
            requested = "inconclusive"
            pc_reason += ("C3 outcome 主判据：" + c3_reason + "；保留候选未应用生产代码。")
    # C5: review must be independent from the candidate generator.
    if requested == "promoted":
        review = params.get("critic") if isinstance(params.get("critic"), dict) else _semantic(params, "critic")
        generator = candidate.get("generator_source") or {}
        from partner.evolution.review_policy import review_allows_promotion
        review_ok, review_reason = review_allows_promotion(review, generator)
        criteria["independent_review"] = {
            "ok": review_ok,
            "reason": review_reason,
            "reviewer_source": (review or {}).get("reviewer_source"),
            "auxiliary_source": (review or {}).get("auxiliary_source"),
        }
        if not review_ok:
            requested = "inconclusive"
            pc_reason += ("C5 独立审查：" + review_reason + "；保留候选未应用生产代码。")
    if pc_reason:
        params = {**params, 'reason': ((params.get('reason') or '') + pc_reason).strip()}
    pc_record(_workspace(ctx), str(params.get("candidate_id") or candidate.get("candidate_id") or ""),
              requested, pc_flags)
    # C4 (arXiv 2507.21046): what/when/how trace for every evolution decision.
    from partner.evolution.evolution_trace import append as et_append, infer_component
    _chg = str(candidate.get("change") or params.get("change") or params.get("reason") or "")
    et_append(_workspace(ctx), kind="promotion", component=infer_component(_chg),
              phase="continuous", method="isolation_experiment",
              scope=str(params.get("candidate_id") or ""),
              detail={"decision": requested, "flags": pc_flags})
    # D3 (EMNLP 2024 Findings, DiVE): discover -> verify -> evolve the world
    # dynamics ledger.  Every decision becomes one demonstration; validated
    # dynamics accumulate in world_dynamics.json (evidence-bound, conflict-
    # filtered, duplicate-merged), mirroring DiVE's Discoverer/Verifier/Evolver.
    from partner.evolution.dynamics_evolve import discover as dv_discover
    from partner.evolution.dynamics_evolve import verify as dv_verify
    from partner.evolution.dynamics_evolve import evolve as dv_evolve
    from partner.evolution.dynamics_evolve import load as dv_load
    _dv_known = dv_load(_workspace(ctx))
    _dv_samples = [{
        "demo_id": str(params.get("candidate_id") or candidate.get("candidate_id") or "round_demo"),
        "cause_effect": (_chg or str(candidate.get("causal_hypothesis") or "round_change"))[:400],
        "condition": ("regression_passed=" + str(bool(comparison.get("regression_passed")))
                      + ";decision=" + requested),
        "evidence": evidence_paths,
    }]
    _dv_cands = dv_discover(_dv_samples)
    _dv_acc, _dv_rej = dv_verify(_dv_cands, _dv_known["dynamics"], _workspace(ctx))
    _dv_res = dv_evolve(_workspace(ctx), _dv_acc, _dv_known["dynamics"],
                        source=str(params.get("candidate_id") or ""),
                        tag="promotion_decision")
    criteria["dynamics_evolved"] = {"discovered": len(_dv_cands),
                                    "accepted": len(_dv_acc),
                                    "rejected": len(_dv_rej),
                                    "ledger_total": _dv_res.get("dynamics_total"),
                                    "ledger_added": _dv_res.get("added"),
                                    "ledger_bumped": _dv_res.get("bumped")}
    value = decide_experiment(_workspace(ctx), {
        "experiment_id": str(params.get("experiment_id") or experiment.get("experiment_id") or ""),
        "candidate_id": str(params.get("candidate_id") or candidate.get("candidate_id") or ""),
        "project_id": str(params.get("project_id") or "agent_self_evolution"),
        "decision": requested, "criteria_results": criteria,
        "regression_passed": bool(comparison.get("regression_passed")),
        "metrics_before": dict(metrics_before),
        "metrics_after": dict(metrics_after),
        "evidence": list(comparison.get("evidence_refs") or []),
        "reason": str(params.get("reason") or "matched Event Flow decision"),
    })
    # G9: benchmark scorecard is part of the promotion evidence.  A supplied
    # report gates the promotion; ``require_benchmark_gate`` makes a missing
    # report an automatic downgrade.  Production apply enforces its own gate too.
    intent_contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    _constraints = intent_contract.get("execution_constraints") if isinstance(
        intent_contract.get("execution_constraints"), dict) else {}
    _require_gate = bool(params.get("require_benchmark_gate")
                         or _constraints.get("require_benchmark_gate"))
    _benchmark_report = (params.get("benchmark_report")
                         or candidate.get("benchmark_report")
                         or intent_contract.get("benchmark_report"))
    if str(value.get("status") or "") == "promoted" and (
            isinstance(_benchmark_report, dict) or _require_gate):
        from partner.evolution.benchmark_gate import apply_gate

        value = apply_gate(value, _benchmark_report if isinstance(_benchmark_report, dict) else None,
                           require=_require_gate)
        if isinstance(value.get("benchmark_gate"), dict):
            criteria["benchmark_gate"] = value["benchmark_gate"]
    # T5: evidence_gate is evaluated at the real promotion call site.  It is
    # record-only by default; enforce can only downgrade (never upgrade).
    value, gate_effect = apply_evidence_gate_to_promotion(
        _workspace(ctx), params=params, comparison=comparison, value=value,
        evidence_paths=evidence_paths, metrics_before=metrics_before,
        metrics_after=metrics_after, requested=requested,
    )
    value["production_effective"] = False  # shadow approval does not apply code to production
    value["evolution_delta"] = bool(value.get("status") == "promoted")
    intent_contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    if value.get("status") == "promoted" and intent_contract.get("production_apply"):
        # This is the only path that actually applies a candidate to production;
        # it is opt-in per lab run, applies+commits, runs the candidate's tests in
        # the production repo, and reverts on failure.
        try:
            from partner.evolution.production_apply import apply_promoted_candidate
            apply_result = apply_promoted_candidate(_workspace(ctx), candidate)
            value["production_apply"] = apply_result
            value["production_effective"] = bool(apply_result.get("production_effective"))
            if append_evolution_event is not None:
                try:
                    append_evolution_event(
                        _workspace(ctx),
                        "apply/outcome_recorded",
                        subject_id=str(candidate.get("candidate_id") or ""),
                        project_id=str(params.get("project_id") or "agent_self_evolution"),
                        payload={
                            "candidate_id": candidate.get("candidate_id"),
                            "applied": bool(apply_result.get("applied")),
                            "rolled_back": bool(apply_result.get("rolled_back")),
                            "production_effective": bool(apply_result.get("production_effective")),
                            "tests_ok": bool((apply_result.get("tests") or {}).get("ok")),
                            "business_status": (apply_result.get("business") or {}).get("status"),
                            "artifact_type": str(candidate.get("artifact_type") or "code_patch"),
                            "flow_name": str(((apply_result.get("flow") or {}).get("validation") or {}).get("name") or ""),
                            "flow_version": str(((apply_result.get("flow") or {}).get("validation") or {}).get("version") or ""),
                            "flow_sha256": str(((apply_result.get("flow") or {}).get("validation") or {}).get("sha256") or ""),
                            "reason": str(apply_result.get("reason") or "")[:500],
                        },
                    )
                    if str(candidate.get("artifact_type") or "") == "flow":
                        flow_validation = (apply_result.get("flow") or {}).get("validation") or {}
                        append_evolution_event(
                            _workspace(ctx),
                            "flow/applied" if apply_result.get("applied") and not apply_result.get("rolled_back")
                            else "flow/rolled_back",
                            subject_id=str(candidate.get("candidate_id") or ""),
                            project_id=str(params.get("project_id") or "agent_self_evolution"),
                            payload={
                                "candidate_id": candidate.get("candidate_id"),
                                "flow_name": str(flow_validation.get("name") or ""),
                                "flow_version": str(flow_validation.get("version") or ""),
                                "base_version": str(flow_validation.get("base_version") or ""),
                                "flow_sha256": str(flow_validation.get("sha256") or ""),
                                "applied": bool(apply_result.get("applied")),
                                "rolled_back": bool(apply_result.get("rolled_back")),
                                "production_effective": bool(apply_result.get("production_effective")),
                                "reason": str(apply_result.get("reason") or "")[:500],
                            },
                            idempotency_key=f"flow-apply:{candidate.get('candidate_id')}",
                        )
                except Exception:  # noqa: BLE001 - event ledger is bookkeeping
                    pass
            if not apply_result.get("applied"):
                value["status"] = "inconclusive"
                value["reason"] = "晋升已记录，但生产应用未完成：" + str(apply_result.get("reason") or "")[:300]
            elif intent_contract.get("auto_business_outcome", True):
                # The apply handler runs inside the executor Job, so a real
                # post-apply user turn must be collected by a detached process
                # after this Job is terminal (it restarts the services first).
                try:
                    from partner.evolution.outcome_collector import (
                        DEFAULT_MESSAGE, schedule_business_outcome)
                    value["business_outcome_collection"] = schedule_business_outcome(
                        _workspace(ctx), str(candidate.get("candidate_id") or ""),
                        job_id=str(getattr(ctx, "job_id", "") or ""),
                        message=str(intent_contract.get("business_message") or DEFAULT_MESSAGE))
                except Exception as exc:  # noqa: BLE001 - collection is best effort
                    value["business_outcome_collection_error"] = f"{type(exc).__name__}: {exc}"[:240]
        except Exception as exc:  # noqa: BLE001 - apply failure is data, not a crash
            value["production_apply_error"] = f"{type(exc).__name__}: {exc}"[:300]
            value["status"] = "inconclusive"
    # (2026-12-10) Reflect a promoted isolated code-patch candidate back into the
    # governed registry (with the policy event as promotion decision id).  This
    # never applies the patch to production; production_effective stays False.
    if value.get("status") == "promoted" and registered and \
            str(registered.get("artifact_type") or "") in {"code_patch", "workflow", "flow"}:
        try:
            policy_event_id = next(
                (str(event.get("event_id") or "")
                 for event in reversed(value.get("events") or [])
                 if str(event.get("event_type") or "").startswith("policy/")), "")
            if policy_event_id:
                from partner.governance.candidate_skills import register_candidate_skill
                fields = ("candidate_id", "title", "project_id", "experiment_id",
                          "source_episode_ids", "success_criteria", "applicability",
                          "intervention", "baseline", "execution_contract",
                          "evaluation_contract", "rollback")
                payload = {key: registered.get(key) for key in fields}
                payload.update({"status": "promoted",
                                "promotion_decision_id": policy_event_id})
                value["candidate_promotion"] = register_candidate_skill(
                    _workspace(ctx), payload)
        except Exception as exc:  # noqa: BLE001 - registry update is bookkeeping
            value["candidate_promotion_error"] = f"{type(exc).__name__}: {exc}"[:240]
    value.setdefault("status", "completed" if value.get("ok") else "failed")
    return value




def proximity_check(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Before a candidate patch enters the event stream, check it against
    recent committed experiment interventions. If the unified_diff is too
    similar to a recent patch (same target files + overlapping change),
    reject the candidate and record a proximity.rejected evolution event
    so a human can audit the duplicate-detection rule later.

    Rejection is an automatic down-weight, not a hard fail. The flow
    runner treats this event's verdict as a vote; the candidate_critic
    event still decides whether the proposal is acceptable to test.
    """
    candidate = dict(params.get("candidate") or _semantic(params, "candidate") or {})
    target = str(candidate.get("target") or "")
    diff = str(candidate.get("unified_diff") or "")
    hypothesis = str(candidate.get("causal_hypothesis") or "")
    if not target or not diff:
        return {"ok": True, "status": "completed",
                "semantic_output": {"decision": "skipped",
                                    "reason": "no target/unified_diff in candidate"},
                "summary": "Proximity check skipped: incomplete candidate"}
    from pathlib import Path
    root = Path(_workspace(ctx))
    experiments_path = root / "share" / "mind" / "governance" / "experiments"
    threshold = float((params.get("intent_contract") or {}).get("proximity_threshold") or 0.55)
    history = []
    from partner.index.resource_catalog import ResourceCatalog
    if experiments_path.exists():
        for item in ResourceCatalog(root).query('experiment',limit=20):
            path=Path(item['path'])
            try:
                import json as _json
                rec = _json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            history.append({
                "experiment_id": rec.get("experiment_id", ""),
                "intervention": str(rec.get("intervention") or ""),
                "hypothesis": str(rec.get("hypothesis") or ""),
                "status": str(rec.get("status") or ""),
                "outcome": str(rec.get("outcome") or ""),
                "occurred_at": str(rec.get("started_at") or ""),
            })
    def _lines(text: str) -> set[str]:
        out = set()
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith(("#","//","diff","---","+++","@@","index","=")):
                continue
            if s.startswith(("+","-","!")) and len(s) > 1:
                out.add(s[1:].strip())
        return out
    new_lines = _lines(diff)
    new_targets = set(target.split(","))
    scored = []
    for h in history:
        old_targets = set(str(h.get("intervention","")).split("==")[0].split(","))
        target_overlap = len(new_targets & old_targets) / max(1, len(new_targets | old_targets))
        line_overlap = len(new_lines & _lines(h["intervention"])) / max(1, len(new_lines))
        score = 0.6 * target_overlap + 0.4 * line_overlap
        scored.append({"experiment_id": h["experiment_id"], "score": round(score, 3),
                       "target_overlap": round(target_overlap, 3),
                       "line_overlap": round(line_overlap, 3),
                       "outcome": h["outcome"]})
    scored.sort(key=lambda x: x["score"], reverse=True)
    top = scored[:3]
    accepted = not top or top[0]["score"] < threshold
    decision = "accepted" if accepted else "rejected"
    if not accepted:
        from partner.governance.evolution_events import append_evolution_event
        try:
            append_evolution_event(
                _workspace(ctx),
                "proximity/rejected",
                subject_id=str(candidate.get("candidate_id") or ""),
                project_id=str(params.get("project_id") or "agent_self_evolution"),
                payload={
                    "candidate_target": target,
                    "candidate_hypothesis": hypothesis,
                    "neighbors": top,
                    "threshold": threshold,
                    "decision": decision,
                },
                evidence_refs=[str(experiments_path)],
                idempotency_key=f"proximity-rejected:{candidate.get('candidate_id') or target}",
            )
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "status": "completed",
            "semantic_output": {"decision": decision, "score": top[0]["score"] if top else 0.0,
                                "threshold": threshold, "neighbors": top},
            "summary": (f"Proximity: {decision}; top score "
                        f"{round(top[0]['score'],3) if top else 0.0} "
                        f"< threshold {threshold}")}


DEFINITIONS = [
    EventDefinition("self_evolution.issue_observe", "self_evolution", "从真实 Episode 登记 Partner 机制问题", issue_observe),
    EventDefinition("self_evolution.issue_diagnose", "self_evolution", "三类边界与反事实根因诊断", issue_diagnose, execution_method="llm"),
    EventDefinition("self_evolution.candidate_propose", "self_evolution", "提出最小可回滚机制 Candidate", candidate_propose, execution_method="llm"),
    EventDefinition("self_evolution.proximity_check", "self_evolution", "candidate 与历史 patch 距离判定，过近自动降权并记 proximity/rejected 事件", proximity_check),
    EventDefinition("self_evolution.candidate_critic", "self_evolution", "独立反驳 Candidate 与 reward hacking", candidate_critic, execution_method="llm"),
    EventDefinition("self_evolution.candidate_isolate", "self_evolution", "建立 production_effective=false 的隔离实验", candidate_isolate, produces_artifact=True),
    EventDefinition("self_evolution.baseline_execute", "self_evolution", "登记冻结基线隔离执行结果", _execution_record("baseline"), idempotent=False),
    EventDefinition("self_evolution.candidate_execute", "self_evolution", "登记 Candidate 隔离执行结果", _execution_record("candidate"), idempotent=False),
    EventDefinition("self_evolution.matched_compare", "self_evolution", "同输入同预算比较基线与 Candidate", matched_compare),
    EventDefinition("self_evolution.promotion_decide", "self_evolution", "由机器证据决定拒绝、保留或晋升", promotion_decide, idempotent=False),
]
