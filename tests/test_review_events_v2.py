"""P2: protocol-evolve v2 review.* events, review_* flows, component switch, hook.

Everything runs in temp workspaces with copied rules; no production state, no
network, and no real LLM call.  Curiosity/external sources are exercised with
injected fakes (or the real module's own honest-failure path without a fetcher).
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.events import review
from partner.evolution import review_checks, review_items, review_store

REPO = Path(__file__).resolve().parents[1]
RULES = REPO / "rules"
COMPONENTS = REPO / "partner" / "components"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _seed_workspace(tmp_path: Path) -> Path:
    """Temp workspace with isolated rules + review state (never production)."""

    shutil.copytree(RULES, tmp_path / "rules")
    (tmp_path / "share/review").mkdir(parents=True)
    return tmp_path


@pytest.fixture()
def ws(tmp_path: Path) -> Path:
    return _seed_workspace(tmp_path)


def _ctx(ws: Path, job_id: str = "job_review_test") -> SimpleNamespace:
    return SimpleNamespace(
        workspace=str(ws), instance_workspace=str(ws), instance_id="01",
        project_id="partner_review", job_id=job_id, channel="internal",
        sender_id="", adapter=None, intake_instance_id="01",
        job_deadline_epoch=0.0,
    )


def _env(event_id: str, actor: str = "runner", correlation_id: str = "corr_test", **extra):
    return {"event_id": event_id, "correlation_id": correlation_id,
            "actor": actor, "version": "1.0.0", **extra}


def _call(ws: Path, handler, params, *, job_id: str = "job_review_test"):
    return handler(_ctx(ws, job_id), params)


def _runner(ws: Path):
    from partner.event_fabric import (
        EventFlowController, EventFlowRunner, EventFlowStore, EventLedger, build_catalog,
    )
    from partner.event_flows.registry import build_flow_registry

    catalog = build_catalog(workspace=str(ws))
    flows = build_flow_registry(str(ws))
    store = EventFlowStore(str(ws))
    controller = EventFlowController(store)
    runner = EventFlowRunner(catalog=catalog, ledger=EventLedger(ws), controller=controller)
    return catalog, flows, store, controller, runner


def _drive(ws: Path, definition, state, runner, ctx, initial):
    outputs: dict[str, dict] = {}
    timings: list[dict] = []
    for _ in range(20):
        if not state.ready_node_ids:
            break
        node_id = state.ready_node_ids[0]
        t0 = time.perf_counter()
        result = asyncio.run(runner.run_ready_node(state, definition, node_id, ctx, initial))
        timings.append({"node": node_id,
                        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        "ok": bool(result.output.get("ok")),
                        "status": result.output.get("status")})
        outputs[node_id] = result.output
        state = result.flow_state
    return state, outputs, timings


def _run_flow(ws: Path, flow_name: str, payload: dict | None = None, *,
              initial: dict | None = None, run_context: dict | None = None,
              job_id: str | None = None):
    payload = dict(payload or {})
    job_id = job_id or f"job_{uuid.uuid4().hex[:12]}"
    catalog, flows, store, controller, runner = _runner(ws)
    definition = flows.get(flow_name)
    rc = {
        "correlation_id": payload.get("correlation_id") or job_id,
        "actor": payload.get("actor") or "runner",
        "review_flow": flow_name,
        "review_payload": payload,
    }
    rc.update(run_context or {})
    state = controller.start(
        definition, catalog_version=catalog.version,
        builtin_catalog_version=catalog.builtin_version, task_id=job_id,
        project_id="partner_review", instance_id="01", run_context=rc,
    )
    store.save(state)
    init = {
        "request": f"review flow {flow_name}", "channel": "internal",
        "job_id": job_id, "project_id": "partner_review", "instance_id": "01",
        "intent_contract": {"correlation_id": rc["correlation_id"], "review_payload": payload},
    }
    if initial:
        init.update(initial)
    return _drive(ws, definition, state, runner, _ctx(ws, job_id), init)


def _run_enqueued_job(ws: Path, job_id: str):
    """Execute a queued review Job the way a worker would (same catalog/flow)."""

    job = json.loads((ws / "state/application/jobs" / f"{job_id}.json").read_text(encoding="utf-8"))
    from partner.event_fabric import EventFlowStore
    from partner.event_flows.registry import build_flow_registry

    flow_state = EventFlowStore(str(ws)).load(job["flow_id"])
    definition = build_flow_registry(str(ws)).get(flow_state.flow_type)
    catalog, flows, store, controller, runner = _runner(ws)
    initial = {
        "request": job.get("request") or "", "channel": job.get("channel") or "internal",
        "job_id": job_id, "project_id": job.get("project_id") or "partner_review",
        "instance_id": job.get("instance_id") or "01",
        "intent_contract": job.get("intent_contract") or {},
    }
    return _drive(ws, definition, flow_state, runner, _ctx(ws, job_id), initial)


def _first_item(ws: Path) -> dict:
    rows = review_items.load_items(ws)
    assert rows, "expected at least one candidate item"
    return rows[0]


# ---------------------------------------------------------------------------
# definitions / registration
# ---------------------------------------------------------------------------
def test_review_events_registered_with_envelope_contract():
    from partner.event_fabric.catalog import build_catalog

    assert len(review.DEFINITIONS) == 13
    assert len(review.EVENT_TYPES) == 13
    assert {d.name for d in review.DEFINITIONS} == set(review.EVENT_TYPES)

    catalog = build_catalog()
    for name in review.EVENT_TYPES:
        definition = catalog.get(name)
        assert definition is not None, f"{name} not registered in the Event catalog"
        assert definition.series == "review"
        assert callable(definition.handler)
        assert definition.idempotent is True
        assert definition.execution_method == "local"
        schema = definition.input_schema
        for required in ("event_id", "correlation_id", "actor", "version"):
            assert required in schema["required"], f"{name} payload must require {required}"
            assert required in schema["properties"]
        assert schema["properties"]["actor"]["enum"] == ["user", "agent", "runner"]
        assert definition.output_schema["required"][:6] == [
            "ok", "status", "event_id", "correlation_id", "actor", "version"]

    # Placement convention: every review serial is review.*; the protocol
    # promotion event is the single documented exception in this module.
    exceptions = [n for n in review.EVENT_TYPES if not n.startswith("review.")]
    assert exceptions == ["protocol.version.promoted"]

    # EVENT_SERIES accepts the review series so EventLedger.create can run flows.
    from partner.event_fabric.models import EVENT_SERIES
    assert "review" in EVENT_SERIES


def test_review_flows_registered_with_explicit_dependencies():
    from partner.event_flows.registry import REVIEW_FLOW_NAMES, build_flow_registry

    assert REVIEW_FLOW_NAMES == review.REVIEW_FLOW_NAMES
    registry = build_flow_registry("")
    names = set(registry.names())
    expected_nodes = {
        "review_candidate": [("signal", "review.signal", []), ("item_created", "review.item.created", ["signal"])],
        "review_label_gate": [("item_labeled", "review.item.labeled", []),
                              ("check_saturated", "review.check.saturated", ["item_labeled"])],
        "review_contract": [("contract_requested", "review.contract.requested", []),
                            ("verdict_recorded", "review.verdict.recorded", ["contract_requested"])],
        "review_promote": [("verdict_recorded", "review.verdict.recorded", []),
                           ("protocol_promoted", "protocol.version.promoted", ["verdict_recorded"])],
        "review_reval": [("reval_requested", "review.item.reval_requested", []),
                         ("reval_done", "review.item.reval_done", ["reval_requested"])],
        "review_check_proposal": [("curiosity_requested", "review.curiosity.requested", []),
                                  ("external_requested", "review.external.requested", ["curiosity_requested"]),
                                  ("check_proposed", "review.check.proposed", ["external_requested"])],
    }
    for name in review.REVIEW_FLOW_NAMES:
        assert name in names, f"{name} missing from flow registry"
        definition = registry.get(name)
        assert definition.version == "1.0.0"
        rows = [[node.node_id, node.event_type, list(node.depends_on)] for node in definition.nodes]
        assert rows == [list(row) for row in expected_nodes[name]]
        # Every node declares depends_on explicitly (roots use []).
        for node in definition.nodes:
            assert isinstance(node.depends_on, tuple)
        # Every event type is registered in the catalog.
        from partner.event_fabric.catalog import build_catalog
        catalog = build_catalog()
        for node in definition.nodes:
            assert catalog.get(node.event_type) is not None, node.event_type
        # Committed JSON exists and index pins it.
        path = REPO / "partner/event_flows/definitions" / f"{name}__1.0.0.json"
        assert path.is_file()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["name"] == name and data["version"] == "1.0.0"
        assert all("depends_on" in row for row in data["nodes"])
    index = json.loads((REPO / "partner/event_flows/definitions/index.json").read_text(encoding="utf-8"))
    for name in review.REVIEW_FLOW_NAMES:
        assert index["active"][name] == "1.0.0"
        assert f"{name}__1.0.0.json" in index["files"]

    # The legacy Python-authoring registry path still gets the data-only flows.
    import os
    old = os.environ.get("PARTNER_FLOWS_FROM_PYTHON")
    os.environ["PARTNER_FLOWS_FROM_PYTHON"] = "1"
    try:
        py_registry = build_flow_registry("")
        for name in review.REVIEW_FLOW_NAMES:
            assert name in set(py_registry.names())
    finally:
        if old is None:
            os.environ.pop("PARTNER_FLOWS_FROM_PYTHON", None)
        else:
            os.environ["PARTNER_FLOWS_FROM_PYTHON"] = old


# ---------------------------------------------------------------------------
# flow enqueue / worker bridge
# ---------------------------------------------------------------------------
def test_enqueue_review_flow_creates_job_and_dedupes(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    payload = _env("evt_enq_1", "runner", "corr_enq",
                   user_msg="解释一下递归", reply="就是这样。",
                   conversation_id="conv_enq", message_id="msg_enq", turn_id="msg_enq")
    first = review.enqueue_review_flow(ws, "review_candidate", payload=payload,
                                       correlation_id="corr_enq", actor="runner")
    assert first["ok"] and first["enqueued"] and first["flow_type"] == "review_candidate"
    job_path = ws / "state/application/jobs" / f"{first['job_id']}.json"
    assert job_path.is_file()
    job = json.loads(job_path.read_text(encoding="utf-8"))
    assert job["route"] == "review" and job["channel"] == "internal"
    assert job["intent_contract"]["review_payload"]["message_id"] == "msg_enq"
    assert job["flow_id"] == first["flow_id"]
    flow_state = __import__("partner.event_fabric", fromlist=["EventFlowStore"]).EventFlowStore(str(ws)).load(first["flow_id"])
    assert flow_state.flow_type == "review_candidate"
    assert flow_state.ready_node_ids == ["signal"]

    # Idempotent enqueue: same dedupe key reuses the active job.
    second = review.enqueue_review_flow(ws, "review_candidate", payload=payload,
                                        correlation_id="corr_enq", actor="runner")
    assert second["ok"] and not second["enqueued"] and second["duplicate"] is True
    assert second["job_id"] == first["job_id"]
    assert len(list((ws / "state/application/jobs").glob("job_*.json"))) == 1

    # Unknown flow is rejected.
    bad = review.enqueue_review_flow(ws, "project_iteration", payload=payload)
    assert bad["ok"] is False and bad["enqueued"] is False
    # Callable payloads (provider/fetcher) cannot cross a queued Job boundary.
    bad_callable = review.enqueue_review_flow(
        ws, "review_check_proposal", payload={"fetcher": lambda url: ""})
    assert bad_callable["ok"] is False
    assert "payload_not_json_serializable" in bad_callable["error"]

    # Executing the queued job (worker semantics) creates the candidate item.
    state, outputs, _ = _run_enqueued_job(ws, first["job_id"])
    assert state.status == "completed"
    assert "signal" in state.completed_node_ids and "item_created" in state.completed_node_ids
    assert outputs["item_created"]["semantic_output"]["created"]
    items = review_items.load_items(ws)
    assert len(items) == 1 and items[0]["check_id"] == "too_brief_reply"
    assert items[0]["user_label"] in (None, "")


def test_review_candidate_flow_end_to_end_via_runner(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    payload = _env("evt_cand_flow", "runner", "corr_flow",
                   user_msg="解释一下递归", reply="就是这样。",
                   conversation_id="conv_flow", message_id="msg_flow", turn_id="msg_flow")
    state, outputs, _ = _run_flow(ws, "review_candidate", payload)
    assert state.status == "completed"
    assert state.completed_node_ids == ["signal", "item_created"]
    signal_out = outputs["signal"]
    assert signal_out["event_id"] and signal_out["correlation_id"] == "corr_flow"
    assert signal_out["actor"] == "runner" and signal_out["version"] == "1.0.0"
    created = outputs["item_created"]["semantic_output"]["created"]
    assert created and review_items.get_item(ws, created[0])["check_id"] == "too_brief_reply"
    assert review_store.verify_audit_chain(ws)["ok"] is True
    # Rerunning the same flow (new event ids) dedupes by (check_id, message_id).
    before = review_items.items_hash(ws)
    _run_flow(ws, "review_candidate", payload)
    assert review_items.items_hash(ws) == before
    assert len(review_items.load_items(ws)) == 1


# ---------------------------------------------------------------------------
# label gate
# ---------------------------------------------------------------------------
def test_review_label_gate_flow_user_only_label(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    review_checks.detect_turn(ws, user_msg="解释一下递归", reply="就是这样。",
                              conversation_id="conv_lbl", message_id="msg_lbl", turn_id="msg_lbl")
    item = _first_item(ws)
    item_id = item["item_id"]

    # Agent cannot label (user-only gate): the flow fails at item_labeled and
    # no label is written.
    denied_state, denied_out, _ = _run_flow(ws, "review_label_gate", _env(
        "evt_lbl_agent", "agent", "corr_lbl_agent", item_id=item_id, label="brief", source="user"))
    assert "item_labeled" in denied_state.failed_node_ids
    assert denied_out["item_labeled"]["ok"] is False
    assert denied_out["item_labeled"]["status"] == "denied"
    assert not review_items.get_item(ws, item_id)["user_label"]

    # User label succeeds; check_saturated runs the read-time lifecycle refresh.
    state, outputs, _ = _run_flow(ws, "review_label_gate", _env(
        "evt_lbl_user", "user", "corr_lbl_user", item_id=item_id, label="brief", source="user"))
    assert state.status == "completed"
    assert state.completed_node_ids == ["item_labeled", "check_saturated"]
    labeled = outputs["item_labeled"]["semantic_output"]
    assert labeled["label"] == "brief" and labeled["item"]["user_label"] == "brief"
    assert labeled["check"]["check_id"] == "too_brief_reply"
    assert outputs["check_saturated"]["semantic_output"]["saturated"] is False
    assert review_items.get_item(ws, item_id)["label_source"] == "user"
    assert review_store.verify_audit_chain(ws)["ok"] is True


# ---------------------------------------------------------------------------
# reval flow (deterministic replay)
# ---------------------------------------------------------------------------
def test_review_reval_flow_runs_deterministic_replay(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    review_checks.detect_turn(ws, user_msg="解释一下递归", reply="就是这样。",
                              conversation_id="conv_rv", message_id="msg_rv", turn_id="msg_rv")
    item = _first_item(ws)
    item_id = item["item_id"]
    review_items.label_item_once(ws, item_id, "brief", source="user")

    state, outputs, _ = _run_flow(ws, "review_reval", _env(
        "evt_reval", "runner", "corr_rv", item_id=item_id, replay=True))
    assert state.status == "completed"
    assert state.completed_node_ids == ["reval_requested", "reval_done"]
    requested = outputs["reval_requested"]["semantic_output"]
    assert requested["item_ids"] == [item_id]
    done = outputs["reval_done"]["semantic_output"]
    assert done["applied"], f"expected replay to apply observed: {done}"
    updated = review_items.get_item(ws, item_id)
    assert updated["observed"], "observed entry must be recorded after reval"
    assert updated["status"] in {"fixed", "open", "regressed"}
    # The request marker is cleared once current observed exists (status wins).
    assert not updated.get("needs_review")
    audit = [json.loads(line) for line in
             (ws / "share/review/audit.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row["event"] == "review.item.reval_done" for row in audit)
    assert review_store.verify_audit_chain(ws)["ok"] is True


# ---------------------------------------------------------------------------
# contract / verdict / promote
# ---------------------------------------------------------------------------
_VALID_DESIGN = {
    "issue": {"id": "misattach"},
    "claim_id": "misattach-claim",
    "causal_hypothesis": "只在明确要求文件时才附产物，可降低误附率。",
    "target_files": ["partner/protocol/artifact_policy.py"],
    "rival": {"name": "rival-policy", "hypothesis": "回复正文声明产物时才附，可降低误附率。",
              "scope": ["rules/artifact_policy.md"]},
    "evidence_traces": ["trace-1"],
    "change_design": "explicit request only",
}


def _add_draft_rule(ws: Path, rule_id: str = "review_probe") -> None:
    (ws / "rules" / f"{rule_id}.md").write_text(
        "---\n"
        f"id: {rule_id}\n"
        "title: 重评探针\n"
        "version: 1\n"
        "status: draft\n"
        "---\n\n"
        "## 规则\n当用户要求重评时，先核对协议版本。\n",
        encoding="utf-8",
    )


def test_review_contract_flow_builds_contract_and_skips_missing_verdict(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    payload = _env("evt_contract", "runner", "corr_contract", design=_VALID_DESIGN,
                   check_id="misattached_artifact")
    state, outputs, _ = _run_flow(ws, "review_contract", payload)
    assert state.status == "completed"
    assert state.completed_node_ids == ["contract_requested", "verdict_recorded"]
    contract = outputs["contract_requested"]["semantic_output"]
    assert contract["claim_id"] == "misattach-claim"
    assert contract["contract"]["claim"]["arm"] == "A"
    assert contract["auto_promoted"] is False
    # verdict_recorded has no verdict/arms in this flow payload -> clean skip.
    verdict = outputs["verdict_recorded"]["semantic_output"]
    assert verdict["skipped"] is True and verdict["reason"] == "no_verdict_supplied"
    assert json.loads((ws / "rules/protocol.json").read_text(encoding="utf-8"))["protocol_version"] == 1


def test_review_promote_flow_requires_supported_verdict_and_user(tmp_path, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)

    # 1) supported verdict + actor=user + draft rule -> protocol version bumps.
    ws_ok = _seed_workspace(tmp_path / "ok")
    _add_draft_rule(ws_ok)
    state, outputs, _ = _run_flow(ws_ok, "review_promote", _env(
        "evt_promote_ok", "user", "corr_promote_ok", verdict="supported",
        check_id="misattached_artifact", claim_id="misattach-claim",
        rule_ids=["review_probe"], note="user approval"))
    assert state.status == "completed"
    assert outputs["verdict_recorded"]["semantic_output"]["verdict"] == "supported"
    promoted = outputs["protocol_promoted"]["semantic_output"]
    assert promoted["promoted"] is True and promoted["protocol_version"] == 2
    proto = json.loads((ws_ok / "rules/protocol.json").read_text(encoding="utf-8"))
    assert proto["protocol_version"] == 2 and "review_probe" in proto["approved_rules"]
    # Re-running the same payload (same caller event_id) is idempotent: no
    # second round accounting and no second protocol bump.
    loop_state_path = ws_ok / "share/review/loop_state.json"
    rounds_after_first = json.loads(loop_state_path.read_text(encoding="utf-8"))["rounds_today"]
    state2, outputs2, _ = _run_flow(ws_ok, "review_promote", _env(
        "evt_promote_ok", "user", "corr_promote_ok", verdict="supported",
        check_id="misattached_artifact", claim_id="misattach-claim",
        rule_ids=["review_probe"], note="user approval"))
    assert outputs2["verdict_recorded"].get("duplicate") is True
    assert outputs2["protocol_promoted"].get("duplicate") is True
    assert json.loads((ws_ok / "rules/protocol.json").read_text(encoding="utf-8"))["protocol_version"] == 2
    assert json.loads(loop_state_path.read_text(encoding="utf-8"))["rounds_today"] == rounds_after_first

    # 2) refuted verdict cannot promote, even for actor=user.
    ws_ref = _seed_workspace(tmp_path / "refuted")
    _add_draft_rule(ws_ref)
    state, outputs, _ = _run_flow(ws_ref, "review_promote", _env(
        "evt_promote_ref", "user", "corr_promote_ref", verdict="refuted",
        check_id="misattached_artifact", rule_ids=["review_probe"]))
    assert "protocol_promoted" in state.failed_node_ids
    denied = outputs["protocol_promoted"]
    assert denied["ok"] is False and denied["status"] == "denied"
    assert "verdict_not_supported" in denied["error"]
    assert json.loads((ws_ref / "rules/protocol.json").read_text(encoding="utf-8"))["protocol_version"] == 1

    # 3) agent cannot promote even with a supported verdict.
    ws_agent = _seed_workspace(tmp_path / "agent")
    _add_draft_rule(ws_agent)
    state, outputs, _ = _run_flow(ws_agent, "review_promote", _env(
        "evt_promote_agent", "agent", "corr_promote_agent", verdict="supported",
        check_id="misattached_artifact", rule_ids=["review_probe"]))
    assert "protocol_promoted" in state.failed_node_ids
    assert "user_only_promotion" in outputs["protocol_promoted"]["error"]
    assert json.loads((ws_agent / "rules/protocol.json").read_text(encoding="utf-8"))["protocol_version"] == 1


# ---------------------------------------------------------------------------
# check proposal sources
# ---------------------------------------------------------------------------
def _spec(name: str) -> dict:
    return {
        "name": name,
        "definition": "检测某一类回复问题（测试用）",
        "detect": {"type": "rule", "rule": f"rule_{name}", "summary": "测试规则"},
        "label_kind": "decision",
        "direction": "false_positive",
        "labels": ["yes", "no"],
    }


def test_review_check_proposal_flow_with_fake_curiosity_source(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    rc = pytest.importorskip("partner.evolution.review_curiosity")
    checks_before = (ws / "rules/checks.json").read_text(encoding="utf-8")

    def fake_curiosity(workspace, *, reason="saturated", scope="", budget=3, provider=None):
        out = review_checks.propose_check(workspace, _spec("好奇检查"), source="curiosity", actor="agent")
        assert out["status"] == "proposed"
        return {"ok": True, "source": "curiosity", "reason": reason, "budget": budget,
                "proposed": [out], "proposal_ids": [out["proposal_id"]],
                "dropped": [], "skipped": [], "auto_approved": False, "attempt_id": "att_test"}

    monkeypatch.setattr(rc, "propose_from_curiosity", fake_curiosity)
    state, outputs, _ = _run_flow(
        ws, "review_check_proposal",
        _env("evt_prop_cur", "agent", "corr_prop_cur", source="curiosity", reason="user_ask"),
        run_context={"review_source": "curiosity"},
    )
    assert state.status == "completed"
    assert state.completed_node_ids == ["curiosity_requested", "external_requested", "check_proposed"]
    assert outputs["curiosity_requested"]["semantic_output"]["proposed"]
    assert outputs["external_requested"]["semantic_output"]["skipped"] is True
    assert outputs["external_requested"]["semantic_output"]["reason"] == "flow_source_curiosity"
    confirmed = outputs["check_proposed"]["semantic_output"]
    assert confirmed["proposed_count"] == 1
    assert confirmed["proposed"][0]["status"] == "proposed"
    assert confirmed["auto_approved"] is False
    # Proposal only: rules/checks.json (active/proposed checks) is untouched.
    assert (ws / "rules/checks.json").read_text(encoding="utf-8") == checks_before
    proposals = review_checks.list_proposals(ws)
    assert proposals and proposals[0]["status"] == "proposed"


def test_review_external_requested_passes_fetcher_but_never_approves(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    rc = pytest.importorskip("partner.evolution.review_curiosity")
    seen: dict = {}

    def fake_external(workspace, *, reason="internal_exhausted", sources=None, budget=3,
                      provider=None, fetcher=None):
        seen.update({"reason": reason, "sources": sources, "budget": budget,
                     "provider": provider, "fetcher": fetcher})
        out = review_checks.propose_check(workspace, _spec("外部检查"), source="external", actor="agent")
        assert out["status"] == "proposed"
        return {"ok": True, "source": "external", "reason": reason, "budget": budget,
                "proposed": [out], "proposal_ids": [out["proposal_id"]],
                "dropped": [], "skipped": [], "dropped_sources": [],
                "references": ["https://docs.python.org/3/"], "auto_approved": False,
                "attempt_id": "att_ext"}

    monkeypatch.setattr(rc, "propose_from_external", fake_external)

    def fetcher(url: str) -> str:
        return "documentation page content"

    sentinel_provider = object()
    out = _call(ws, review.external_requested, _env(
        "evt_ext", "agent", "corr_ext", reason="user_ask",
        sources=[{"url": "https://docs.python.org/3/"}], budget=2,
        fetcher=fetcher, provider=sentinel_provider))
    assert out["ok"] is True and out["semantic_output"]["auto_approved"] is False
    assert seen["reason"] == "user_ask" and seen["budget"] == 2
    assert seen["fetcher"] is fetcher and seen["provider"] is sentinel_provider
    assert seen["sources"] == [{"url": "https://docs.python.org/3/"}]
    proposals = review_checks.list_proposals(ws)
    assert proposals and proposals[0]["status"] == "proposed"
    assert proposals[0]["source"] == "external"
    # Never activated: the check is not in the active set.
    assert all(c["check_id"] != proposals[0]["check_id"]
               for c in review_checks.active_checks(ws))


# ---------------------------------------------------------------------------
# idempotency / gates / fail-safe
# ---------------------------------------------------------------------------
def test_handlers_idempotent_by_event_id_and_item_id(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)

    # review.signal records a governed signal exactly once (event_id idempotent).
    sig_params = _env("evt_sig", "user", "corr_sig", signal={
        "kind": "interaction_feedback", "summary": "回复太短，希望展开",
        "consent": "improve", "privacy": "workspace", "source": "user"})
    sig1 = _call(ws, review.signal, sig_params)
    assert sig1["ok"] and sig1["semantic_output"]["recorded"]["recorded"] is True
    signal_id = sig1["semantic_output"]["recorded"]["signal_id"]
    assert signal_id
    sig2 = _call(ws, review.signal, sig_params)
    assert sig2["duplicate"] is True and sig2["semantic_output"]["recorded"]["signal_id"] == signal_id
    signals_file = ws / "state/user_signals/signals.jsonl"
    assert len(signals_file.read_text(encoding="utf-8").splitlines()) == 1

    # Explicit item: append once; same event id replays; same item id is idempotent.
    item_payload = {
        "item_id": "item_manual_1", "case_id": "item_manual_1",
        "check_id": "too_brief_reply", "class_id": "too_brief_reply",
        "user_msg": "解释一下递归", "reply": "就是这样。",
        "conversation_id": "conv_idem", "message_id": "msg_idem",
        "artifacts": [], "context_ref": "conv_idem",
    }
    ic = _call(ws, review.item_created, _env("evt_item", "runner", "corr_item", item=item_payload))
    assert ic["ok"] and ic["semantic_output"]["created"] == ["item_manual_1"]
    items_hash = review_items.items_hash(ws)
    ic_dup = _call(ws, review.item_created, _env("evt_item", "runner", "corr_item", item=item_payload))
    assert ic_dup["duplicate"] is True
    ic_again = _call(ws, review.item_created, _env("evt_item_2", "runner", "corr_item", item=item_payload))
    assert ic_again["idempotent"] is True and ic_again["semantic_output"]["created"] == []
    assert review_items.items_hash(ws) == items_hash

    # Label once by user; repeat is idempotent; a different label conflicts.
    lb = _call(ws, review.item_labeled, _env(
        "evt_lb", "user", "corr_lb", item_id="item_manual_1", label="brief", source="user"))
    assert lb["ok"] and lb["semantic_output"]["item"]["user_label"] == "brief"
    lb_dup = _call(ws, review.item_labeled, _env(
        "evt_lb", "user", "corr_lb", item_id="item_manual_1", label="brief", source="user"))
    assert lb_dup["duplicate"] is True
    lb_same = _call(ws, review.item_labeled, _env(
        "evt_lb_2", "user", "corr_lb", item_id="item_manual_1", label="brief", source="user"))
    assert lb_same["idempotent"] is True
    lb_conflict = _call(ws, review.item_labeled, _env(
        "evt_lb_3", "user", "corr_lb", item_id="item_manual_1", label="adequate", source="user"))
    assert lb_conflict["ok"] is False and lb_conflict["status"] == "conflict"
    assert review_items.get_item(ws, "item_manual_1")["user_label"] == "brief"

    # Reval request + observed result are idempotent by event_id/item_id.
    rr = _call(ws, review.item_reval_requested, _env(
        "evt_rr", "runner", "corr_rr", item_id="item_manual_1", reason="test"))
    assert rr["ok"] and rr["semantic_output"]["item_ids"] == ["item_manual_1"]
    assert rr["semantic_output"]["idempotent"] is False
    rr2 = _call(ws, review.item_reval_requested, _env(
        "evt_rr_2", "runner", "corr_rr", item_id="item_manual_1", reason="test"))
    assert rr2["semantic_output"]["idempotent"] is True
    rd = _call(ws, review.item_reval_done, _env(
        "evt_rd", "runner", "corr_rd", item_id="item_manual_1", observed_value="brief"))
    assert rd["ok"] and rd["semantic_output"]["applied"]
    assert review_items.get_item(ws, "item_manual_1")["user_label"] == "brief"
    rd2 = _call(ws, review.item_reval_done, _env(
        "evt_rd_2", "runner", "corr_rd", item_id="item_manual_1", observed_value="brief"))
    assert rd2["idempotent"] is True and rd2["semantic_output"]["applied"] == []

    # Proposal: duplicate spec -> skipped/idempotent, never active.
    cp = _call(ws, review.check_proposed, _env(
        "evt_cp", "agent", "corr_cp", spec=_spec("幂等检查"), source="curiosity"))
    assert cp["ok"] and cp["semantic_output"]["proposal_status"] == "proposed"
    check_id = cp["semantic_output"]["check_id"]
    cp_dup = _call(ws, review.check_proposed, _env(
        "evt_cp_2", "agent", "corr_cp", spec=_spec("幂等检查"), source="curiosity"))
    assert cp_dup["idempotent"] is True and cp_dup["semantic_output"]["proposal_status"] == "duplicate"
    assert review_checks.check_by_id(ws, check_id) is None  # not active yet

    # User approval activates once; re-approval is idempotent.
    ca = _call(ws, review.check_approved, _env("evt_ca", "user", "corr_ca", check_id=check_id))
    assert ca["ok"] and ca["semantic_output"]["approved"] is True
    assert review_checks.check_by_id(ws, check_id)["status"] == "active"
    assert review_checks.check_by_id(ws, check_id)["trial"]["required"] == 20
    ca2 = _call(ws, review.check_approved, _env("evt_ca_2", "user", "corr_ca", check_id=check_id))
    assert ca2["idempotent"] is True and ca2["semantic_output"]["approved"] is False
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_saturation_event_uses_refresh_lifecycle_and_is_idempotent(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    # A completed trial with one old fixed label is enough for read-time saturation.
    checks_path = ws / "rules/checks.json"
    data = json.loads(checks_path.read_text(encoding="utf-8"))
    for row in data["checks"]:
        if row["check_id"] == "too_brief_reply":
            row["trial"] = {"required": 1, "labeled": 1, "completed": True}
    checks_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    review_items.append_or_update_item(ws, {
        "item_id": "item_old", "case_id": "item_old", "check_id": "too_brief_reply",
        "class_id": "too_brief_reply", "user_msg": "解释一下递归", "reply": "就是这样。",
        "conversation_id": "conv_old", "message_id": "msg_old",
    })
    review_items.label_item_once(ws, "item_old", "brief", source="user")
    fp = review_store.current_observed_fingerprint(ws)
    review_items.apply_observed(ws, "item_old", {
        "value": "brief", "protocol_version": int(fp["protocol_version"]),
        "protocol_fingerprint": fp["protocol_fingerprint"],
        "code_fingerprint": fp["code_fingerprint"], "policy": "test",
    })
    row = review_items.get_item(ws, "item_old")
    row["user_label_at"] = "2026-01-01T00:00:00"
    review_items.append_or_update_item(ws, row)

    first = _call(ws, review.check_saturated, _env(
        "evt_sat_1", "runner", "corr_sat", check_id="too_brief_reply"))
    assert first["ok"] and first["semantic_output"]["saturated"] is True
    assert review_checks.check_by_id(ws, "too_brief_reply")["status"] == "saturated"
    second = _call(ws, review.check_saturated, _env(
        "evt_sat_2", "runner", "corr_sat", check_id="too_brief_reply"))
    assert second["idempotent"] is True and second["semantic_output"]["saturated"] is True
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_handler_gates_and_optional_module_failsafe(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    review_checks.detect_turn(ws, user_msg="解释一下递归", reply="就是这样。",
                              conversation_id="conv_gate", message_id="msg_gate", turn_id="msg_gate")
    item_id = _first_item(ws)["item_id"]

    # User-only gates: agent denied, nothing written.
    denied_label = _call(ws, review.item_labeled, _env(
        "evt_g_lb", "agent", "corr_gate", item_id=item_id, label="brief", source="user"))
    assert denied_label["ok"] is False and denied_label["status"] == "denied"
    assert review_items.get_item(ws, item_id)["user_label"] in (None, "")
    denied_approve = _call(ws, review.check_approved, _env(
        "evt_g_ca", "agent", "corr_gate", check_id="missing_attachment"))
    assert denied_approve["ok"] is False and denied_approve["status"] == "denied"
    denied_promote = _call(ws, review.version_promoted, _env(
        "evt_g_vp", "agent", "corr_gate", rule_ids=["artifact_policy"]))
    assert denied_promote["ok"] is False and denied_promote["status"] == "denied"

    # Invalid verdict and unknown approval target fail safely (no exception).
    bad_verdict = _call(ws, review.verdict_recorded, _env(
        "evt_g_v", "runner", "corr_gate", verdict="maybe"))
    assert bad_verdict["ok"] is False and "invalid verdict" in bad_verdict["error"]
    unknown = _call(ws, review.check_approved, _env(
        "evt_g_unk", "user", "corr_gate", check_id="no_such_check"))
    assert unknown["ok"] is False and "unknown check/proposal" in unknown["error"]

    # No workspace -> skipped, never raises.
    missing_ws = review.item_created(SimpleNamespace(workspace="", job_id=""), _env(
        "evt_g_nows", "runner", "corr_gate"))
    assert missing_ws["ok"] is True and missing_ws["skipped"] is True
    assert missing_ws["semantic_output"]["reason"] == "missing_workspace"

    # Optional modules absent -> skipped result, no crash, no receipt recorded.
    monkeypatch.setitem(sys.modules, "partner.evolution.review_curiosity", None)
    cur = _call(ws, review.curiosity_requested, _env(
        "evt_g_cur", "agent", "corr_gate", reason="user_ask"))
    assert cur["ok"] is True and cur["skipped"] is True
    assert cur["semantic_output"]["reason"] == "review_curiosity_unavailable"
    monkeypatch.setitem(sys.modules, "partner.evolution.review_items", None)
    ic = _call(ws, review.item_created, _env(
        "evt_g_ic", "runner", "corr_gate", user_msg="解释", reply="就是这样。"))
    assert ic["ok"] is True and ic["skipped"] is True
    assert ic["semantic_output"]["reason"] == "review_items_unavailable"
    receipts = (ws / "state/review/event_receipts.jsonl").read_text(encoding="utf-8")
    assert "evt_g_cur" not in receipts and "evt_g_ic" not in receipts


# ---------------------------------------------------------------------------
# post-delivery hook + latency evidence
# ---------------------------------------------------------------------------
def _verify_params(user_msg: str, reply: str, *, message_id: str, conversation_id: str):
    return {
        "request": user_msg,
        "intent_contract": {
            "original_request": user_msg,
            "web_conversation_id": conversation_id,
            "web_message_id": message_id,
            "correlation_id": message_id,
        },
        "previous": {"message": reply, "web_visible": True, "status": "completed",
                     "delivery_kind": "text", "files": []},
        "flow_outputs": {"compose": {"semantic_output": {"message": reply, "answer": reply}}},
    }


def test_after_delivery_hook_creates_candidate_and_latency(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    # 1) Direct_answer flow: compose -> send -> verify.  No item exists before
    #    verify runs; the candidate appears only after the delivery event.
    from partner.events import delivery

    catalog, flows, store, controller, runner = _runner(ws)
    definition = flows.get("direct_answer")
    state = controller.start(
        definition, catalog_version=catalog.version,
        builtin_catalog_version=catalog.builtin_version, task_id="job_direct_hook",
        project_id="partner_review", instance_id="01",
        run_context={"correlation_id": "corr_hook", "actor": "runner"})
    store.save(state)
    ctx = _ctx(ws, "job_direct_hook")
    initial = {
        "request": "解释一下递归", "channel": "web", "job_id": "job_direct_hook",
        "intent_contract": {
            "entry": "turn", "original_request": "解释一下递归",
            "entry_reply": "就是这样。", "web_conversation_id": "conv_hook",
            "web_message_id": "msg_hook", "correlation_id": "msg_hook",
            "recent_messages": [],
        },
    }
    outputs: dict[str, dict] = {}
    for node_id in ("compose", "send"):
        result = asyncio.run(runner.run_ready_node(state, definition, node_id, ctx, initial))
        outputs[node_id] = result.output
        state = result.flow_state
    assert review_items.load_items(ws) == [], "no candidate before delivery is confirmed"
    assert outputs["send"]["message"] == "就是这样。"

    verify_t0 = time.perf_counter()
    result = asyncio.run(runner.run_ready_node(state, definition, "delivery_verify", ctx, initial))
    verify_total_ms = round((time.perf_counter() - verify_t0) * 1000.0, 2)
    outputs["delivery_verify"] = result.output
    state = result.flow_state
    assert state.status == "completed"
    verify = outputs["delivery_verify"]
    assert verify["ok"] is True and verify["status"] == "completed"
    hook = verify["semantic_output"]["review_candidate"]
    assert hook["ran"] is True and hook["created"], hook
    assert hook["checks"] >= 1 and hook["detected"] >= 1
    assert hook["message_id"] == "msg_hook" and hook["event_type"] == "review.item.created"
    items = review_items.load_items(ws)
    assert len(items) == 1 and items[0]["check_id"] == "too_brief_reply"
    assert items[0]["user_label"] in (None, ""), "prelabel must never become a user label"
    assert review_store.verify_audit_chain(ws)["ok"] is True

    # 2) Warm latency numbers: direct verify calls with unique turn ids.  The
    #    hook is pure rules; delivery verdict and reply text are untouched.
    samples_ms: list[float] = []
    for index in range(5):
        msg_id = f"msg_lat_{index}"
        reply = "就是这样。"
        params = _verify_params("解释一下递归", reply, message_id=msg_id,
                                conversation_id="conv_lat")
        out = delivery.verify(_ctx(ws, f"job_lat_{index}"), params)
        assert out["ok"] is True and out["status"] == "completed"
        hook_row = out["semantic_output"]["review_candidate"]
        assert hook_row["ran"] is True and hook_row["created"]
        samples_ms.append(float(hook_row["ms"]))
        # Reply text (from send) is unchanged by the hook.
        assert params["previous"]["message"] == reply
    samples_ms.sort()
    median_ms = samples_ms[len(samples_ms) // 2]
    assert all(ms < 100.0 for ms in samples_ms), f"hook too slow: {samples_ms}"
    assert median_ms < 20.0, f"median hook latency too high: {samples_ms}"

    # 3) Disabled switch: same call is a cheap no-op, no new items/side effects.
    monkeypatch.setenv("PARTNER_REVIEW_EVENTS", "0")
    before_hash = review_items.items_hash(ws)
    before_audit = len((ws / "share/review/audit.jsonl").read_text(encoding="utf-8").splitlines())
    disabled = delivery.verify(_ctx(ws, "job_disabled"), _verify_params(
        "解释一下递归", "就是这样。", message_id="msg_disabled", conversation_id="conv_disabled"))
    hook_off = disabled["semantic_output"]["review_candidate"]
    assert hook_off["ran"] is False and hook_off["reason"] == "review_events_disabled"
    assert hook_off["ms"] < 5.0
    assert review_items.items_hash(ws) == before_hash
    assert len((ws / "share/review/audit.jsonl").read_text(encoding="utf-8").splitlines()) == before_audit

    # Evidence for the report: median hook ms and verify total ms.
    print(f"P2_LATENCY verify_total_ms={verify_total_ms} hook_samples_ms={samples_ms} median_hook_ms={median_ms}")


def test_turn_finalize_hook_covers_replies_without_verify(ws, monkeypatch):
    """Flows without delivery.verify (research_explain, project_cycle, ...) get
    candidates from the background finalize hook; verify-covered turns skip."""

    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    from partner.index.job_repository import init as init_jobs
    from partner.kernel.jobs import JobRecord
    from partner.web import chat as chat_store
    from partner.web import turn

    conv_id = chat_store.new_conversation_id()
    (ws / "conversations").mkdir(parents=True, exist_ok=True)
    (ws / "conversations" / f"{conv_id}.json").write_text(json.dumps({
        "conversation_id": conv_id, "title": "t",
        "created_at": "2026-12-16T00:00:00", "updated_at": "2026-12-16T00:00:00",
        "messages": [],
    }), encoding="utf-8")
    value = chat_store.post_pending_message(workspace=ws, conversation_id=conv_id,
                                            text="解释一下递归")
    message_id = value["message_id"]
    job_id = "job_finalize_fallback"
    job = JobRecord(
        job_id=job_id, project_id="partner_review", title="t",
        request="解释一下递归", route="review", channel="web",
        status="completed", created_at="2026-12-16T00:00:00+00:00",
        updated_at="2026-12-16T00:00:01+00:00",
        intent_contract={"protocol_version": 1,
                         "web_conversation_id": conv_id, "web_message_id": message_id},
        metadata={"turn_reply": "就是这样。"}, flow_type="direct_answer",
        sender_id="web:local:01",
    )
    jobs_dir = ws / "state/application/jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    init_jobs(ws).upsert_from_record(
        job.to_dict(), actor="test.finalize", projection_path=jobs_dir / f"{job_id}.json")
    chat_store.update_message(
        workspace=ws, conversation_id=conv_id, message_id=message_id,
        text="", status="running",
        extra={"kind": "chat", "job_id": job_id, "flow_type": "direct_answer",
               "route": "review", "finalized": False},
    )
    assert review_items.load_items(ws) == []
    finalized = turn.finalize_work_message(ws, conv_id, message_id)
    assert finalized is not None and finalized["status"] == "done"
    assert finalized["text"] == "就是这样。"
    items = review_items.load_items(ws)
    assert len(items) == 1 and items[0]["check_id"] == "too_brief_reply"
    assert items[0]["message_id"] == message_id
    assert items[0]["user_label"] in (None, "")
    assert review_store.verify_audit_chain(ws)["ok"] is True
    # Same turn again: verify hook already produced the candidate -> skip.
    again = review.review_after_finalize(
        ws, user_msg="解释一下递归", reply="就是这样。",
        conversation_id=conv_id, message_id=message_id, job_id=job_id)
    assert again["ran"] is False and again["reason"] == "already_detected"
    # A different turn (no verify path) is detected by the finalize helper.
    fresh = review.review_after_finalize(
        ws, user_msg="解释一下递归", reply="就是这样。",
        conversation_id=conv_id, message_id="msg_no_verify", job_id="job_no_verify")
    assert fresh["ran"] is True and fresh["created"]
    assert len(review_items.load_items(ws)) == 2


def test_hook_failure_never_blocks_delivery(ws, monkeypatch):
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    from partner.events import delivery

    # Simulated hook failure: verify still succeeds; error is recorded as metadata.
    monkeypatch.setattr(review, "review_after_delivery",
                        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom")))
    ok_out = delivery.verify(_ctx(ws, "job_fail_hook"), _verify_params(
        "解释一下递归", "就是这样。", message_id="msg_fail_1", conversation_id="conv_fail"))
    assert ok_out["ok"] is True and ok_out["status"] == "completed"
    assert ok_out["semantic_output"]["review_candidate"]["reason"] == "hook_failed"
    assert "boom" in ok_out["semantic_output"]["review_candidate"]["error"]

    # Simulated detector failure inside the hook (no monkeypatched wrapper).
    monkeypatch.undo()
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    monkeypatch.setattr(review_checks, "detect_turn",
                        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("detect boom")))
    fail_out = delivery.verify(_ctx(ws, "job_fail_detect"), _verify_params(
        "解释一下递归", "就是这样。", message_id="msg_fail_2", conversation_id="conv_fail"))
    assert fail_out["ok"] is True and fail_out["status"] == "completed"
    hook_row = fail_out["semantic_output"]["review_candidate"]
    assert hook_row["ran"] is False and hook_row["reason"] == "detect_failed"
    assert "detect boom" in hook_row["error"]
    assert review_items.load_items(ws) == []


# ---------------------------------------------------------------------------
# component protocol / disable switch
# ---------------------------------------------------------------------------
def test_component_discovery_lifecycle_and_disable_switch(ws, tmp_path, monkeypatch):
    from partner.agent.component import load_manifest
    from partner.agent.registry import ComponentRegistry

    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)
    manifest = load_manifest(COMPONENTS / "review/manifest.json")
    assert manifest.name == "review" and manifest.kind == "capability"
    assert manifest.enabled is True
    assert set(manifest.emits) == set(review.EVENT_TYPES)
    assert manifest.provides.get("review_events") and manifest.provides.get("review_flows")

    # Install/discover/start: the component is a working capability surface.
    registry = ComponentRegistry(workspace=ws, root=COMPONENTS)
    registry.discover()
    info = registry.get("review").info
    assert info.status == "discovered" and info.error is None
    report = registry.start_all().value
    assert report["failed"] == 0
    loaded = registry.get("review")
    assert loaded.info.status == "started"
    health = loaded.health()
    assert health["status"] == "ok" and health["enabled"] is True
    assert health["events"] == 13 and health["flows"] == 6
    assert sorted(loaded.flow_names()) == sorted(review.REVIEW_FLOW_NAMES)
    assert loaded.run("status")["ok"] is True
    status = loaded.run("status")
    assert status["enabled"] is True and status["review_health"]["total"] == 8
    # detect action creates a candidate after the hook-style call.
    detected = loaded.run("detect", user_msg="解释一下递归", reply="就是这样。",
                          conversation_id="conv_comp", message_id="msg_comp_1")
    assert detected["ran"] is True and detected["created"]
    # enqueue action delegates to the existing Job/Flow mechanism.
    enq = loaded.run("enqueue_flow", flow_name="review_candidate",
                     payload=_env("evt_comp_enq", "runner", "corr_comp",
                                  user_msg="解释一下递归", reply="就是这样。",
                                  message_id="msg_comp_2", turn_id="msg_comp_2"))
    assert enq["ok"] and enq["enqueued"] and enq["flow_type"] == "review_candidate"
    registry.stop_all()
    assert registry.get("review").info.status == "stopped"

    # Disable switch 1: env override makes the component and hook no-ops.
    monkeypatch.setenv("PARTNER_REVIEW_EVENTS", "0")
    assert loaded.enabled() is False
    assert loaded.health()["enabled"] is False
    refused = loaded.run("enqueue_flow", flow_name="review_candidate", payload={"user_msg": "x"})
    assert refused["ok"] is True and refused["enqueued"] is False
    assert refused["reason"] == "review_events_disabled"
    before = review_items.items_hash(ws)
    assert loaded.run("detect", user_msg="解释一下递归", reply="就是这样。")["reason"] == "review_events_disabled"
    assert review_items.items_hash(ws) == before
    monkeypatch.delenv("PARTNER_REVIEW_EVENTS", raising=False)

    # Disable switch 2: manifest "enabled": false -> registry lists/starts it as
    # disabled and the hook in partner/events/review.py becomes a no-op.
    disabled_root = tmp_path / "components_disabled"
    shutil.copytree(COMPONENTS / "review", disabled_root / "review")
    disabled_manifest_path = disabled_root / "review/manifest.json"
    data = json.loads(disabled_manifest_path.read_text(encoding="utf-8"))
    data["enabled"] = False
    disabled_manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    disabled_registry = ComponentRegistry(workspace=ws, root=disabled_root)
    disabled_registry.discover()
    assert disabled_registry.get("review").info.status == "disabled"
    d_report = disabled_registry.start_all().value
    assert d_report["failed"] == 0 and d_report["disabled"] == 1 and d_report["started"] == 0
    assert review.review_events_enabled(ws, manifest_path=disabled_manifest_path) is False

    # Point the real switch at the disabled manifest; hook + verify unchanged.
    monkeypatch.setattr(review, "_COMPONENT_MANIFEST", disabled_manifest_path)
    from partner.events import delivery
    fresh_ws = _seed_workspace(tmp_path / "fresh_disabled")
    disabled_out = delivery.verify(_ctx(fresh_ws, "job_disabled_manifest"), _verify_params(
        "解释一下递归", "就是这样。", message_id="msg_dis_manifest", conversation_id="conv_dis"))
    assert disabled_out["ok"] is True and disabled_out["status"] == "completed"
    assert disabled_out["semantic_output"]["review_candidate"]["reason"] == "review_events_disabled"
    assert review_items.load_items(fresh_ws) == []
    assert not (fresh_ws / "state/review/event_receipts.jsonl").exists()
    assert not (fresh_ws / "state/application/jobs").exists()
    refused_again = review.enqueue_review_flow(fresh_ws, "review_candidate",
                                               payload={"user_msg": "x", "reply": "y"})
    assert refused_again["ok"] and refused_again["enqueued"] is False

    # Disable switch 3: workspace config/review.json events_enabled=false.
    cfg_ws = _seed_workspace(tmp_path / "cfg_disabled")
    (cfg_ws / "config").mkdir()
    (cfg_ws / "config/review.json").write_text(
        json.dumps({"events_enabled": False}), encoding="utf-8")
    assert review.review_events_enabled(cfg_ws) is False
    (cfg_ws / "config/review.json").write_text(
        json.dumps({"events_enabled": True}), encoding="utf-8")
    assert review.review_events_enabled(cfg_ws) is True
    monkeypatch.setenv("PARTNER_REVIEW_EVENTS", "0")
    assert review.review_events_enabled(cfg_ws) is False  # env wins

    # Removal: a components root without review/ still discovers cleanly and
    # the missing manifest means the switch is off.
    removed_root = tmp_path / "components_removed"
    shutil.copytree(COMPONENTS / "event_catalog", removed_root / "event_catalog")
    removed_registry = ComponentRegistry(workspace=ws, root=removed_root)
    removed_registry.discover()
    assert "review" not in {row.name for row in removed_registry.list()}
    assert removed_registry.report()["ok"] is True
    assert review._manifest_enabled(removed_root / "review/manifest.json") is False


# ---------------------------------------------------------------------------
# frozen contracts
# ---------------------------------------------------------------------------
def test_frozen_contracts_include_review_surface():
    frozen = json.loads((REPO / "scripts/frozen_contracts.json").read_text(encoding="utf-8"))
    assert set(review.REVIEW_FLOW_NAMES) <= set(frozen["flow_names"])
    assert set(review.EVENT_TYPES) <= set(frozen["event_names"])
    from partner.event_flows.registry import REVIEW_FLOW_NAMES
    assert set(REVIEW_FLOW_NAMES) <= set(frozen["flow_names"])
