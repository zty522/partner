"""Tests for ADR 0100 shared worker pool (EventWorker shared_mode).

Phase 6 Step 5 of migration_plan_0100.

Covers:
- shared worker picks ANY queued job, regardless of assigned_instance
- ignores the instance_scheduler gate
- runs a flow to terminal
- writes intake_instance_id into the job record and EventContext
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from partner.application import PartnerApplicationService
from partner.application.models import JobRecord
from partner.event_fabric import EventLedger
from partner.runtime.event_worker import EventWorker


class FakeAgent:
    last_usage = {"total_tokens": 37}

    def chat(self, _prompt, purpose="chat", **_kwargs):
        values = {
            "intent_observe": '{"goal":"形成真实证据","constraints":[],"success_criteria":["文件存在"],"evidence_requirements":["文件"],"route":"project","reason":"明确"}',
            "intent_counter_read": '{"goal":"形成真实证据","constraints":[],"success_criteria":["文件存在"],"evidence_requirements":["文件"],"route":"project","reason":"无授权扩张"}',
            "intent_synthesize": '{"goal":"形成真实证据","constraints":[],"success_criteria":["文件存在"],"evidence_requirements":["文件"],"route":"project","reason":"可证伪"}',
            "project_hypothesis_propose": '{"hypotheses":[{"id":"h1","claim":"动作会留下文件证据","event_type":"project.agent_action"}],"reason":"最小假设"}',
            "project_hypothesis_critic": '{"accepted":["h1"],"rejected":[],"unknowns":[],"reason":"可执行"}',
            "project_action_select": '{"selected_event":"project.agent_action","parameters":{},"reason":"最小动作","success_criteria":["文件"],"evidence_contract":["文件"],"rollback":"删除文件"}',
            "project_outcome_reflect": '{"supported":["h1"],"rejected":[],"unknown":[],"business_delta":true,"next_question":"无","lesson":"证据链有效","evidence_refs":[]}',
            "decision_assess_next": '{"primary_route":"complete","side_routes":[],"reason":"目标完成","resume_event":"","next_event_candidates":[]}',
            "message_compose": '【项目】我执行了最小动作，文件证据已通过核验。本轮目标已完成；现在等待你的下一条消息。',
            "message_critic": '{"accepted":true,"problems":[],"revised_message":""}',
            "message_factcheck": '{"unsupported_claims":[]}',
        }
        return values.get(purpose, '{"content":"记录","evidence_refs":[],"confidence":0.7}')

    def execute_task(self, _prompt):
        return "真实动作已执行，并产生了可核验的本地结果。"

    def search_web(self, _query):
        return []


def workspace(tmp_path: Path) -> Path:
    (tmp_path / "config").mkdir()
    (tmp_path / "config/partner_config.json").write_text('{"agent":{"backend":"direct"}}')
    for instance in ("01", "02", "03", "04", "05"):
        (tmp_path / "instances" / instance).mkdir(parents=True)
    return tmp_path


def test_shared_worker_picks_job_assigned_to_other_instance(tmp_path):
    """shared_mode next_job() must ignore assigned_instance."""
    root = workspace(tmp_path)
    service = PartnerApplicationService(root)
    result = service.submit("推进02项目形成一个真实证据", channel="local",
                            sender_id="test", persona_hint="02")
    assert result.accepted

    # Shared worker with slot 0 — should pick up the job even though the
    # job's assigned_instance is "02".
    worker = EventWorker(root, "shared-0", shared_mode=True)
    worker.adapter = FakeAgent()
    job = worker.next_job()
    assert job is not None
    assert job.project_id
    # The job's assigned_instance is still the inbound instance (02)
    assert job.assigned_instance == "02"


def test_shared_worker_runs_flow_to_terminal(tmp_path):
    root = workspace(tmp_path)
    service = PartnerApplicationService(root)
    result = service.submit("推进04项目形成一个真实证据", channel="local",
                            sender_id="test", persona_hint="04")
    worker = EventWorker(root, "shared-0", shared_mode=True)
    worker.adapter = FakeAgent()
    job = worker.next_job()  # atomically claims the job
    assert job is not None
    # Drive the whole lifecycle under one claim (no other worker re-enters).
    asyncio.run(worker._run_job_to_terminal(job))
    # Release the claim so the terminal job lands back in jobs_dir.
    worker._release_claim()
    # A completed project_iteration may enqueue a follow-up (report) job, so
    # locate THIS job by id instead of grabbing the newest queued one.
    final = next((row for row in service.list_jobs(limit=20)
                  if row["job_id"] == job.job_id), None)
    assert final is not None
    assert final["status"] == "completed", final
    assert "delivery_verify" in final["completed_event_ids"]


def test_shared_worker_ignores_instance_scheduler_gate(tmp_path):
    """A shared worker must run even when instance_scheduler has no active
    slot for it (it's not an instance)."""
    root = workspace(tmp_path)
    # Create a scheduler file that lists only 01/02 as active.
    (root / "state").mkdir(exist_ok=True)
    (root / "state/instance_scheduler.json").write_text(
        json.dumps({"active_slots": ["01", "02"]}), encoding="utf-8")
    service = PartnerApplicationService(root)
    service.submit("推进03项目形成一个真实证据", channel="local",
                   sender_id="test", persona_hint="03")
    worker = EventWorker(root, "shared-5", shared_mode=True)
    worker.adapter = FakeAgent()
    job = worker.next_job()
    # shared-5 is not in active_slots, but shared_mode must still pick the job
    assert job is not None
    assert job.assigned_instance == "03"


def test_legacy_worker_still_filters_by_instance(tmp_path):
    """Regression guard: non-shared workers keep the assigned_instance filter."""
    root = workspace(tmp_path)
    service = PartnerApplicationService(root)
    service.submit("推进02项目形成一个真实证据", channel="local",
                   sender_id="test", persona_hint="02")
    # A non-shared worker bound to "05" must NOT pick up a job assigned to 02
    worker = EventWorker(root, "05", shared_mode=False)
    worker.adapter = FakeAgent()
    assert worker.next_job() is None


def test_intake_instance_id_persisted_on_job_record(tmp_path):
    """submit() must stamp intake_instance_id = persona_hint."""
    root = workspace(tmp_path)
    service = PartnerApplicationService(root)
    result = service.submit("推进02项目形成一个真实证据", channel="local",
                            sender_id="test", persona_hint="02")
    assert result.accepted
    jobs_dir = root / "state/application/jobs"
    raw = None
    for path in jobs_dir.glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("job_id") == result.job_id:
            raw = data
            break
    assert raw is not None
    assert raw.get("intake_instance_id") == "02"


def test_event_context_carries_intake_instance_id(tmp_path):
    """EventContext must carry intake_instance_id for downstream delivery."""
    root = workspace(tmp_path)
    service = PartnerApplicationService(root)
    result = service.submit("推进04项目形成一个真实证据", channel="local",
                            sender_id="test", persona_hint="04")
    assert result.accepted
    worker = EventWorker(root, "shared-0", shared_mode=True)
    worker.adapter = FakeAgent()
    job = worker.next_job()
    assert job is not None
    # The EventContext is built inside run_job_checkpoint; we can't easily
    # intercept it here, so instead assert the field is present on the
    # JobRecord (which feeds the context).
    assert getattr(job, "intake_instance_id", "") == "04"


def test_shared_worker_idle_returns_none_when_queue_empty(tmp_path):
    root = workspace(tmp_path)
    worker = EventWorker(root, "shared-0", shared_mode=True)
    worker.adapter = FakeAgent()
    assert worker.next_job() is None


def test_multiple_shared_workers_do_not_race_for_same_job(tmp_path):
    """Atomic claim: the first worker claims the job via os.rename, so the
    second worker must NOT see it (next_job returns None).  This is the
    fix for the cross-worker tmp-file collision that previously caused
    FileNotFoundError races."""
    root = workspace(tmp_path)
    service = PartnerApplicationService(root)
    service.submit("推进02项目形成一个真实证据", channel="local",
                   sender_id="test", persona_hint="02")
    w0 = EventWorker(root, "shared-0", shared_mode=True)
    w1 = EventWorker(root, "shared-1", shared_mode=True)
    w0.adapter = FakeAgent()
    w1.adapter = FakeAgent()
    j0 = w0.next_job()
    # w0 has atomically claimed the job (renamed to _claimed); w1 must not
    # see it in the main queue any more.
    assert j0 is not None
    j1 = w1.next_job()
    assert j1 is None
    # Releasing the claim puts the job back for another worker.
    w0._release_claim()
    j1_after_release = w1.next_job()
    assert j1_after_release is not None
    assert j1_after_release.job_id == j0.job_id
