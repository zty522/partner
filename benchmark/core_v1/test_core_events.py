from types import SimpleNamespace
from pathlib import Path
import json

from partner.events import core_v1


def _params():
    return {
        "flow_id": "flow_test", "project_id": "project_test", "instance_id": "01",
        "request": "run one verified project experiment",
        "intent_contract": {"original_request": "run one verified project experiment"},
        "domain": "project",
        "flow_outputs": {
            "plan": {"ok": True, "semantic_output": {
                "candidates": [
                    {"id": "safe", "event_type": "project.agent_action",
                     "description": "small matched run", "expected_observation": "new metric",
                     "disproof": "no metric", "risk": "low"},
                    {"id": "large", "event_type": "project.agent_action",
                     "description": "large run", "risk": "high"},
                ],
                "selected": {"id": "safe", "event_type": "project.agent_action",
                             "reason": "bounded", "success_criteria": ["verified artifact"]},
            }}
        },
    }


def test_core_events_freeze_execute_evidence_settle_and_route(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/partner_config.json").write_text("{}", encoding="utf-8")
    ctx = SimpleNamespace(workspace=str(tmp_path))
    params = _params()
    state = core_v1.state_build(ctx, params)
    params["flow_outputs"]["core_state"] = state
    commit = core_v1.commitment_freeze(ctx, params)
    params["flow_outputs"]["core_commit"] = commit
    assert commit["semantic_output"]["decision"]["selected"]["candidate_id"] == "safe"
    assert commit["semantic_output"]["decision"]["failure_conditions"]

    artifact = tmp_path / "measured.json"
    artifact.write_text('{"metric": 1}', encoding="utf-8")
    params["evaluated_node"] = "verify"
    params["flow_outputs"]["verify"] = {
        "ok": True, "status": "completed", "business_delta": True,
        "evidence_refs": [str(artifact)], "semantic_output": {"verified": True},
    }
    params["flow_outputs"]["reflect"] = {
        "ok": True, "semantic_output": {
            "next_question": "run the declared follow-up", "objective_complete": False,
            "failure_class": "project",
        },
    }
    settled = core_v1.settlement(ctx, params)
    params["flow_outputs"]["core_settlement"] = settled
    assert settled["semantic_output"]["settlement"]["outcome"] == "supported"
    routed = core_v1.route(ctx, params)
    assert routed["semantic_output"]["primary_route"] == "continue_project"
    assert routed["next_event_candidates"][0]["goal"] == "run the declared follow-up"


def test_flow_registry_places_commitment_before_real_execution():
    from partner.event_flows import build_flow_registry
    registry = build_flow_registry()
    for name, execute_node in (("project_iteration", "execute"),
                               ("active_learning", "matched"),
                               ("self_evolution", "isolate")):
        flow = registry.get(name)
        assert "core_commit" in flow.node(execute_node).depends_on
        assert flow.node("core_settlement").event_type == "core.settlement"


def test_instance_worker_claims_authoritative_lease_before_returning_job(tmp_path, monkeypatch):
    from partner.application import PartnerApplicationService
    from partner.runtime.event_worker import EventWorker
    from partner.events import interaction
    def intent(ctx, params):
        return {"semantic_output": {"route": "project_iteration",
                "dispatch_target": "project", "warm_reply": "received"}}
    for name in ("intent_observe", "intent_counter_read", "intent_synthesize"):
        monkeypatch.setattr(interaction, name, intent)
    (tmp_path / "config").mkdir()
    (tmp_path / "config/partner_config.json").write_text('{"agent":{"backend":"direct"}}')
    for identifier in ("01", "02", "03", "04", "05"):
        (tmp_path / "instances" / identifier).mkdir(parents=True)
    result = PartnerApplicationService(tmp_path).submit(
        "推进04项目", channel="local", sender_id="test", persona_hint="04")
    assert result.accepted
    worker = EventWorker(tmp_path, "04")
    job = worker.next_job()
    assert job is not None
    assert worker._db_lease_job_id == job.job_id
    assert worker._db_lease_owner
    worker._release_claim()


def test_explicit_second_phase_is_a_deterministic_cycle_floor(tmp_path, monkeypatch):
    from partner.events import cycle
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="j", instance_id="02")
    params = {"project_id":"p", "request":"第一轮建立基线，后一轮增加x2",
              "intent_contract":{"original_request":"第一轮建立基线，后一轮增加x2",
                  "execution_constraints":{"max_rounds":2}}}
    cycle.initialize(ctx, params)
    root = tmp_path / "state/cycles/j"
    (root / "round_one.json").write_text(json.dumps({"status":"completed",
        "node_outputs":{"plan":{"semantic_output":{"selected":{}}},
        "verify":{"business_delta":True,"semantic_output":{"verified":True}},
        "reflect":{"semantic_output":{}},"core_settlement":{"semantic_output":{}}}}))
    monkeypatch.setattr(cycle, "call_model", lambda *a, **k: (json.dumps({
        "route":"complete", "objective_complete":True, "reason":"baseline passed"}), {}))
    result = cycle.round_settle(ctx, {"round_number":1})
    assert result["primary_route"] == "continue_project"
    assert result["semantic_output"]["explicit_protocol_floor"] == 2


def test_fresh_first_round_rejects_foreign_job_provenance(tmp_path):
    from partner.events.project import outcome_verify
    from partner.runtime.artifact_checks import check_file
    artifact = tmp_path / "candidate.json"
    artifact.write_text(json.dumps({"value":1,
        "source":"/state/event_runtime/work/job_old123/flow_x/data.csv"}))
    checked = check_file(artifact)
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_current")
    result = outcome_verify(ctx, {"previous":{"business_delta":True,
        "semantic_output":{"artifact_checks":[checked]}},
        "intent_contract":{"round_number":1,
            "original_request":"第一轮生成基线，后一轮建立候选"}})
    assert result["business_delta"] is False
    assert result["semantic_output"]["provenance_violations"] == ["job_old123"]


def test_candidate_metric_record_offers_executable_scalar_figure(tmp_path):
    from partner.presentation.figure_plan import executable_choices
    source = tmp_path / "model_candidate.json"
    source.write_text(json.dumps({"features":["x1","x2"],
        "baseline_rmse":12.8, "test_rmse":0.5}))
    sources = [{"evidence_id":"E01", "path":str(source), "exists":True}]
    plan = next(row["plan"] for row in executable_choices(sources)
                if row["plan"]["kind"] == "scalar_bar")
    assert plan["values"] == {"Baseline":"baseline_rmse", "Candidate":"test_rmse"}


def test_read_only_commitment_fails_if_executor_creates_business_artifact(tmp_path):
    from partner.events.project import action_execute_inline

    class Adapter:
        def execute_task(self, prompt, **kwargs):
            work = Path(prompt.split("工作目录=", 1)[1].split("\n", 1)[0])
            (work / "candidate.json").write_text('{"trained": true}')
            return (f'【业务产物】{work / "candidate.json"} [bytes=17]\n'
                    '【执行动作】trained\n【真实发现】x\n【未解决】none')

    workspace = tmp_path / "workspace"
    ctx = SimpleNamespace(workspace=str(workspace), job_id="j", project_id="p", adapter=Adapter())
    result = action_execute_inline(ctx, {"flow_id":"f", "request":"verify existing files",
        "selected":{"event_type":"file_read_and_hash_check",
                    "parameters":{"action":"verify_only"}, "rollback":"N/A"},
        "flow_outputs":{"core_commit":{"semantic_output":{"decision":{
            "decision_id":"d", "content_hash":"h"}}}}})
    assert result["status"] == "failed" and result["business_delta"] is False
    contract = result["semantic_output"]["execution_contract"]
    assert contract["read_only"] is True and contract["conformant"] is False


def test_explicit_user_work_directory_binds_executor_and_contract(tmp_path):
    from partner.events.project import action_execute_inline

    target = tmp_path / "projects" / "experiment"

    class Adapter:
        def execute_task(self, prompt, **kwargs):
            work = Path(prompt.split("工作目录=", 1)[1].split("\n", 1)[0])
            (work / "metrics.json").write_text('{"score": 1}')
            execution = work / ".execution"
            execution.mkdir()
            (execution / "command_000.json").write_text(json.dumps({"exit_code":0}))
            return (f'【业务产物】{work / "metrics.json"} [bytes=12]\n'
                    '【执行动作】run\n【真实发现】score\n【未解决】none')

    workspace = tmp_path / "partner_workspace"
    workspace.mkdir()
    ctx = SimpleNamespace(workspace=str(workspace), job_id="j", project_id="p", adapter=Adapter())
    result = action_execute_inline(ctx, {"flow_id":"f",
        "request":f"工作目录限定为 {target}",
        "selected":{"event_type":"project.action_execute", "parameters":{"action":"train"}}})
    contract = result["semantic_output"]["execution_contract"]
    assert result["ok"] and contract["conformant"]
    assert contract["required_output_root"] == str(target.resolve())
    assert (target / "metrics.json").is_file()


def test_output_root_outside_shared_tree_fails_before_execution(tmp_path):
    from partner.events.project import action_execute_inline

    class Adapter:
        called = False
        def execute_task(self, prompt, **kwargs):
            self.called = True
            raise AssertionError("executor must not start for a forbidden output root")

    workspace = tmp_path / "shared" / "partner_workspace"
    workspace.mkdir(parents=True)
    adapter = Adapter()
    ctx = SimpleNamespace(workspace=str(workspace), job_id="j", project_id="p", adapter=adapter)
    result = action_execute_inline(ctx, {"flow_id":"f",
        "request":"工作目录限定为 /tmp/outside_partner",
        "selected":{"event_type":"project.agent_action", "parameters":{"action":"train"}}})
    contract = result["semantic_output"]["execution_contract"]
    assert result["status"] == "failed" and adapter.called is False
    assert contract["execution_started"] is False and contract["conformant"] is False


def test_natural_language_project_root_is_machine_bound(tmp_path):
    from partner.events.project import _declared_output_root

    workspace = tmp_path / "shared" / "partner_workspace"
    workspace.mkdir(parents=True)
    target = tmp_path / "shared" / "projects" / "study"
    parsed, error = _declared_output_root(
        f"在 {target} 推进一个回归研究", str(workspace),
        {"constraints":[f"指定路径 {target} 可创建"]})
    assert error == "" and parsed == target.resolve()


def test_project_plan_replaces_read_only_choice_for_experimental_goal(monkeypatch):
    from partner.events import project

    monkeypatch.setattr(project, "_deliberate", lambda *a, **k: {
        "ok":True, "status":"completed", "semantic_output":{
            "candidates":[
                {"id":"check", "event_type":"file_read_and_hash_check",
                 "parameters":{"action":"verify_only"}},
                {"id":"train", "event_type":"project.agent_action",
                 "parameters":{"action":"train candidate"}},
            ],
            "selected":{"id":"check", "event_type":"file_read_and_hash_check",
                        "parameters":{"action":"verify_only"}},
        }})
    result = project.plan_propose(SimpleNamespace(), {
        "request":"训练 candidate 并比较 RMSE", "intent_contract":{}})
    semantic = result["semantic_output"]
    assert semantic["selected"]["id"] == "train"
    assert semantic["selection_repaired"] == "read_only_action_rejected_for_experimental_goal"


def test_project_plan_binds_llm_choice_to_current_round_blueprint(monkeypatch):
    from partner.events import project

    monkeypatch.setattr(project, "_deliberate", lambda *a, **k: {
        "ok":True, "status":"completed", "semantic_output":{
            "candidates":[],
            "selected":{"id":"future", "event_type":"project.agent_action",
                        "parameters":{"action":"train round 2 candidate"}},
        }})
    blueprint = {
        "round_number":1,
        "round_goal":"generate frozen data and train the x1 baseline only",
        "required_evidence":["data hash", "baseline RMSE"],
        "failure_conditions":["candidate executed in round 1"],
        "expected_effect":"a reproducible baseline",
    }
    result = project.plan_propose(SimpleNamespace(), {
        "request":"run a two-round experiment",
        "intent_contract":{"original_request":"run a two-round experiment",
                           "round_blueprint":blueprint},
    })
    semantic = result["semantic_output"]
    assert semantic["planner_selected"]["id"] == "future"
    assert semantic["selected"]["parameters"]["action"] == blueprint["round_goal"]
    assert semantic["selected"]["parameters"]["round_number"] == 1
    assert semantic["selected"]["evidence_contract"]["forbidden_future_round_execution"] is True
    assert semantic["selection_repaired"] == "selected_action_bound_to_frozen_round_blueprint"


def test_action_execution_separates_business_cwd_from_runtime_audit(tmp_path, monkeypatch):
    from partner.runtime.action_execution import execute
    from partner.adapters import direct_api

    replies = iter([
        "<bash>echo '{\"score\": 1}' > metrics.json</bash>",
        "【业务产物】metrics.json [bytes=13]\n【执行动作】run\n【真实发现】score\n【未解决】none",
    ])
    monkeypatch.setattr(direct_api, "chat", lambda *a, **k: next(replies))
    monkeypatch.setattr(direct_api, "get_last_usage", lambda: {})
    work, audit = tmp_path / "project", tmp_path / "runtime"
    class Adapter:
        workspace = str(tmp_path)
        task_id = "j"
        project_id = "p"

        @staticmethod
        def _extract_commands(raw):
            import re
            return re.findall(r"<bash>(.*?)</bash>", raw, re.S)

    adapter = Adapter()
    execute(adapter, f"工作目录={work}\n运行时审计目录={audit}\n", seconds=30)
    assert (work / "metrics.json").is_file()
    assert not (work / ".execution").exists()
    assert (audit / ".execution/command_000.json").is_file()


def test_partner_audit_adds_deterministic_execution_contract_issue(tmp_path, monkeypatch):
    from partner.events import cycle
    cycle_dir = tmp_path / "state/cycles/j"
    cycle_dir.mkdir(parents=True)
    round_path = cycle_dir / "round_one.json"
    round_path.write_text(json.dumps({"node_outputs":{"execute":{"semantic_output":{
        "execution_contract":{"conformant":False,
            "violations":["read-only action wrote files"],
            "required_output_root":"", "changed_paths":["/tmp/result.json"]}}}}}))
    (cycle_dir / "sealed_cycle.json").write_text(json.dumps({"files":[{"path":str(round_path)}]}))
    monkeypatch.setattr(cycle, "call_model",
        lambda *a, **k: (json.dumps({"aspects":[], "issues":[]}), {}))
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="j")
    result = cycle.partner_audit(ctx, {})["semantic_output"]
    issue = result["issues"][0]
    assert issue["id"] == "execution_contract_violation_round_one"
    assert issue["scope_valid"] is True and issue["reproducible"] is True


def test_fact_audit_does_not_treat_explicitly_supported_claims_as_unsupported():
    from partner.events.presentation import _normalize_unsupported_claims

    value = [
        {"claim":"rounded metric", "reason":"来源数值支持该断言，四舍五入符合事实。"},
        {"claim":"invented mechanism", "reason":"来源缺少该机制，无法推出。"},
        "plain unsupported finding",
    ]
    assert _normalize_unsupported_claims(value) == [value[1], value[2]]


def test_benchmark_message_critic_has_verified_deterministic_parse_fallback(monkeypatch):
    from partner.events import presentation

    monkeypatch.setattr(presentation, "call_model",
                        lambda *a, **k: ("not json", {"total_tokens": 1}))
    result = presentation.message_critic(SimpleNamespace(), {
        "previous":{"message":"candidate message"},
        "flow_outputs":{
            "benchmark_settlement":{"semantic_output":{"decision":"confirmed"}},
            "benchmark_report_verify":{"ok":True},
        },
    })
    assert result["ok"] is True and result["format_degraded"] is True
    assert "达到预先声明的效果门槛" in result["message"]


def test_matched_split_guard_rejects_repartitioned_candidate_rows(tmp_path):
    from partner.events.project import _matched_split_violations

    source = tmp_path / "data.csv"
    source.write_text("id,x,y,split\n1,1,10,train\n2,2,20,test\n3,3,30,test\n")
    predictions = tmp_path / "predictions_candidate.csv"
    predictions.write_text("id,x,y_true,y_pred\n1,1,10,10\n2,2,20,20\n")
    comparison = tmp_path / "comparison.json"
    comparison.write_text('{"split_info":{"method":"train_test_split"}}')
    params = {"intent_contract":{"round_blueprint":{
        "round_number":2, "round_goal":"reuse the same frozen split"}}}
    evidence = [{"path":str(path), "valid":True}
                for path in (source, predictions, comparison)]
    assert _matched_split_violations(params, evidence) == [
        "candidate evaluation rows do not match explicit frozen split in data.csv"]


def test_matched_split_guard_accepts_exact_explicit_test_rows(tmp_path):
    from partner.events.project import _matched_split_violations

    source = tmp_path / "data.csv"
    source.write_text("id,x,y,split\n1,1,10,train\n2,2,20,test\n3,3,30,test\n")
    predictions = tmp_path / "predictions_candidate.csv"
    predictions.write_text("id,x,y_true,y_pred\n2,2,20,20\n3,3,30,30\n")
    comparison = tmp_path / "comparison.json"
    comparison.write_text('{"split_info":{"method":"explicit split label column"}}')
    params = {"intent_contract":{"round_blueprint":{
        "round_number":2, "round_goal":"reuse the same frozen split"}}}
    evidence = [{"path":str(path), "valid":True}
                for path in (source, predictions, comparison)]
    assert _matched_split_violations(params, evidence) == []


def test_autoevolution_fills_missing_existing_regression_from_real_catalog(tmp_path, monkeypatch):
    from partner.events import autonomous_evolution as evolution

    design = {"target_files":["partner/presentation/figure_plan.py"],
              "verification_files":[], "expectations":[{
                  "description":"repair behavior", "kind":"repair",
                  "test_name":"test_repair"}]}
    monkeypatch.setattr(evolution, "saved", lambda _ctx, name: design if name == "design" else {})
    monkeypatch.setattr(evolution, "source_records", lambda _ctx: {
        "files":{}, "existing_tests":["benchmark/presentation/test_illustrated_presentation.py"]})
    monkeypatch.setattr(evolution, "ask", lambda *a, **k: {
        "semantic_output":{"test_code":"def test_repair(): assert True",
            "reproducer_names":["test_repair"], "regression_tests":[],
            "expectations":design["expectations"]}, "token_usage":{}})
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_test")
    result = evolution.tests(ctx, {"node_id":"tests"})
    semantic = result["semantic_output"]
    assert semantic["regression_tests"] == ["benchmark/presentation/test_illustrated_presentation.py"]
    assert semantic["regression_selection"]["mode"] == "deterministic_existing_test_fallback"
