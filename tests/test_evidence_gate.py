"""Evidence gate component: schemas, deterministic checks, modes, audit, adapter."""
from __future__ import annotations

import ast
import hashlib
import os
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.components.evidence_gate import component as gate
from partner.components.evidence_gate.audit import main as audit_main
from partner.components.evidence_gate.audit import render
from partner.components.evidence_gate.json_schema import validate as schema_validate
from partner.events.evidence_gate import (
    apply_to_promotion,
    build_adapter,
    contract_from_replay,
)

FIXTURES = Path(__file__).resolve().parents[1] / "partner/components/evidence_gate/fixtures"
SCHEMA_DIR = Path(__file__).resolve().parents[1] / "partner/components/evidence_gate"


def _schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_fixture(name: str, tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    shutil.copytree(FIXTURES / name, ws)
    return ws


def _component(ws: Path, tmp_path: Path, *, mode: str = "record_only", anchor_dir: Path | None = None,
               emit=None) -> gate.EvidenceGateComponent:
    ctx = SimpleNamespace(workspace=str(ws), settings={
        "mode": mode, "anchor_dir": str(anchor_dir or (tmp_path / "anchors"))}, emit=emit)
    return gate.EvidenceGateComponent(ctx)


def _run_fixture(name: str, tmp_path: Path, *, mode: str = "record_only", write_ledger: bool = True):
    ws = _copy_fixture(name, tmp_path)
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    emitted = []
    comp = _component(ws, tmp_path, mode=mode, emit=lambda n, p: emitted.append((n, p)))
    verdict = comp.evaluate(contract, mode=mode, write_ledger=write_ledger)
    return ws, contract, verdict, comp, emitted


def _refresh_contract_hashes(ws: Path, contract: dict) -> None:
    for row in contract.get("evidence") or []:
        path = ws / row["path"]
        if path.is_file():
            row["sha256"] = _sha(path)
    artifact = (contract.get("outcome_contract") or {}).get("artifact")
    if artifact and (ws / artifact["path"]).is_file():
        artifact["sha256"] = _sha(ws / artifact["path"])


def _write_contract(ws: Path, contract: dict) -> None:
    (ws / "contract.json").write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")


# ── component protocol + boundary ──────────────────────────────────────
def test_registry_discovers_and_starts_component(tmp_path):
    from partner.agent.registry import ComponentRegistry

    registry = ComponentRegistry(workspace=tmp_path, root=SCHEMA_DIR.parent)
    registry.discover()
    info = [row for row in registry.list() if row.name == "evidence_gate"][0]
    assert info.status == "discovered"
    report = registry.start_all().value
    assert report["failed"] == 0
    info = [row for row in registry.list() if row.name == "evidence_gate"][0]
    assert info.status == "started"
    component = registry.get("evidence_gate")
    assert component.health()["status"] == "ok"
    assert component.describe()["mode"] == "record_only"


def test_component_files_do_not_import_partner():
    for name in ("component.py", "json_schema.py", "audit.py"):
        tree = ast.parse((SCHEMA_DIR / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(not alias.name.startswith("partner") for alias in node.names), name
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("partner"), name


# ── fixtures and schemas ────────────────────────────────────────────────
def test_valid_fixture_promotes_and_matches_all_schemas(tmp_path):
    ws, contract, verdict, comp, emitted = _run_fixture("valid", tmp_path)
    assert schema_validate(contract, _schema("contract.schema.json")) == []
    assert verdict["verdict"] == "promoted"
    assert verdict["mode"] == "record_only" and verdict["effect"] == "recorded_only"
    assert verdict["blocked"] is False and verdict["promotion_allowed"] is True
    assert all(check["status"] == "pass" for check in verdict["checks"])
    assert schema_validate(verdict, _schema("verdict.schema.json")) == []
    ledger_path = ws / "state/evidence_gate/ledger.jsonl"
    entries = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines()]
    assert [entry["kind"] for entry in entries] == ["evidence.recorded", "promotion.verdict"]
    for entry in entries:
        assert schema_validate(entry, _schema("ledger-entry.schema.json")) == []
    chain = gate.verify_ledger_chain(ledger_path, ws.parent / "anchors" / f"evidence-gate-{hashlib.sha256(str(ws.resolve()).encode()).hexdigest()[:16]}.jsonl")
    assert chain["ok"] is True
    assert [name for name, _ in emitted] == ["evidence.recorded", "promotion.verdict"]
    assert comp.health()["evaluations"] == 1


def test_missing_evidence_is_inconclusive(tmp_path):
    _, _, verdict, _, _ = _run_fixture("missing_evidence", tmp_path)
    assert verdict["verdict"] == "inconclusive"
    failed = {c["name"]: c["status"] for c in verdict["checks"] if c["status"] != "pass"}
    assert failed["evidence_sha256"] == "missing" and failed["outcome_contract"] == "missing"
    assert verdict["promotion_allowed"] is False and verdict["blocked"] is False


def test_fingerprint_mismatch_is_rejected(tmp_path):
    _, _, verdict, _, _ = _run_fixture("fingerprint_mismatch", tmp_path)
    assert verdict["verdict"] == "rejected"
    arm = [c for c in verdict["checks"] if c["name"] == "paired_arms"][0]
    assert arm["status"] == "fail" and "model_fingerprint" in arm["reason"]


def test_same_source_review_is_rejected(tmp_path):
    _, _, verdict, _, _ = _run_fixture("same_source_review", tmp_path)
    assert verdict["verdict"] == "rejected"
    review = [c for c in verdict["checks"] if c["name"] == "independent_review"][0]
    assert review["status"] == "fail" and "same-source" in review["reason"]


# ── tamper / criterion negatives ───────────────────────────────────────
def test_evidence_sha_tamper_is_rejected(tmp_path):
    ws, contract, _, _, _ = _run_fixture("valid", tmp_path, write_ledger=False)
    with (ws / "artifacts/run.log").open("a", encoding="utf-8") as handle:
        handle.write("tampered\n")
    verdict = _component(ws, tmp_path).evaluate(contract, write_ledger=False)
    assert verdict["verdict"] == "rejected"
    assert any(c["name"] == "evidence_sha256" and c["status"] == "fail" for c in verdict["checks"])


@pytest.mark.parametrize("mutation", ["outcome_hash", "declared_actual", "criterion", "held_out", "budget", "task", "feature"])
def test_contract_tamper_is_rejected_or_inconclusive(tmp_path, mutation):
    ws = _copy_fixture("valid", tmp_path)
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    if mutation == "outcome_hash":
        contract["outcome_contract"]["artifact"]["sha256"] = "0" * 64
    elif mutation == "declared_actual":
        contract["outcome_contract"]["actual"] = 0.5
    elif mutation == "criterion":
        artifact = ws / "artifacts/outcome.json"
        artifact.write_text(json.dumps({"metrics": {"copy_acceptance_pass_rate": 0.4}}), encoding="utf-8")
        _refresh_contract_hashes(ws, contract)
        contract["outcome_contract"]["actual"] = 0.4
    elif mutation == "held_out":
        contract["held_out"]["baseline"] = {"total": 2, "passed": 2}
        contract["held_out"]["candidate"] = {"total": 2, "passed": 1}
    elif mutation == "budget":
        contract["candidate"]["budget_fingerprint"] = "budget-other"
    elif mutation == "task":
        contract["candidate"]["task_digest"] = "task-other"
    elif mutation == "feature":
        contract["feature_acceptance"]["checks"][0]["candidate_passed"] = False
    _write_contract(ws, contract)
    verdict = _component(ws, tmp_path).evaluate(contract, write_ledger=False)
    assert verdict["verdict"] == "rejected", (mutation, [c for c in verdict["checks"] if c["status"] != "pass"])


def test_ledger_tamper_and_full_recompute_are_detected(tmp_path):
    ws, contract, _, _, _ = _run_fixture("valid", tmp_path, write_ledger=False)
    ledger = ws / "ledger.jsonl"
    anchor = ws / "anchor.jsonl"
    lines = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    original = json.dumps(lines, ensure_ascii=False)
    lines[0]["payload"] = {"candidate": "cand_fixture", "tampered": True}
    ledger.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in lines) + "\n", encoding="utf-8")
    verdict = _component(ws, tmp_path).evaluate(contract, write_ledger=False)
    assert verdict["verdict"] == "rejected"

    # Recompute the entire chain locally; the external anchor still catches it.
    rows = json.loads(original)
    rows[0]["payload"] = {"candidate": "cand_fixture", "tampered": True}
    prev = ""
    for index, row in enumerate(rows, 1):
        row["seq"] = index
        row["prev_hash"] = prev
        body = {key: value for key, value in row.items() if key != "event_hash"}
        row["event_hash"] = hashlib.sha256((prev + json.dumps(body, ensure_ascii=False, sort_keys=True)).encode()).hexdigest()
        prev = row["event_hash"]
    ledger.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    verdict = _component(ws, tmp_path).evaluate(contract, write_ledger=False)
    assert verdict["verdict"] == "rejected"
    ledger_check = [c for c in verdict["checks"] if c["name"] == "ledger_chain_anchor"][0]
    assert "anchor" in ledger_check["reason"]

    # Missing anchor is insufficient evidence, not a pass.
    anchor.unlink()
    verdict = _component(ws, tmp_path).evaluate(contract, write_ledger=False)
    assert verdict["verdict"] == "inconclusive"
    assert [c for c in verdict["checks"] if c["name"] == "ledger_chain_anchor"][0]["status"] == "missing"


def test_gate_anchor_write_failure_degrades_with_reason(tmp_path):
    ws = _copy_fixture("valid", tmp_path)
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    verdict = _component(ws, tmp_path, anchor_dir=blocker).evaluate(contract)
    assert verdict["verdict"] == "inconclusive"
    assert verdict["gate_ledger"]["anchor_ok"] is False
    assert "anchor" in verdict["gate_ledger"].get("error", "")


def test_malformed_contract_is_inconclusive(tmp_path):
    ws = _copy_fixture("valid", tmp_path)
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    contract.pop("outcome_contract")
    verdict = _component(ws, tmp_path).evaluate(contract, write_ledger=False)
    assert verdict["verdict"] == "inconclusive"
    assert any(c["name"] == "contract_completeness" and c["status"] == "missing" for c in verdict["checks"])


def test_llm_notes_are_auxiliary_only(tmp_path):
    ws = _copy_fixture("valid", tmp_path)
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    contract["llm_notes"] = ["LLM says reject"]
    verdict = _component(ws, tmp_path).evaluate(contract, write_ledger=False)
    assert verdict["verdict"] == "promoted"
    assert verdict["auxiliary"]["llm_notes"] == ["LLM says reject"]

    bad = _copy_fixture("fingerprint_mismatch", tmp_path / "bad")
    bad_contract = json.loads((bad / "contract.json").read_text(encoding="utf-8"))
    bad_contract["llm_notes"] = ["LLM says approve"]
    verdict = _component(bad, tmp_path).evaluate(bad_contract, write_ledger=False)
    assert verdict["verdict"] == "rejected"


# ── modes and divergence ───────────────────────────────────────────────
def test_enforce_mode_blocks_non_promoted_and_allows_promoted(tmp_path):
    ws = _copy_fixture("valid", tmp_path)
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    ok = _component(ws, tmp_path, mode="enforce").evaluate(contract, write_ledger=False)
    assert ok["verdict"] == "promoted" and ok["blocked"] is False and ok["effect"] == "allowed"

    bad = _copy_fixture("fingerprint_mismatch", tmp_path / "bad")
    bad_contract = json.loads((bad / "contract.json").read_text(encoding="utf-8"))
    blocked = _component(bad, tmp_path / "bad", mode="enforce").evaluate(bad_contract, write_ledger=False)
    assert blocked["verdict"] == "rejected"
    assert blocked["blocked"] is True and blocked["effect"] == "blocked"
    assert blocked["enforced"] is True and blocked["promotion_allowed"] is False


def test_apply_to_promotion_record_only_records_divergence_enforce_blocks(tmp_path):
    ws = _copy_fixture("fingerprint_mismatch", tmp_path / "rec")
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    existing = {"status": "promoted", "production_effective": True}
    recorded = apply_to_promotion(existing, contract, workspace=ws, mode="record_only",
                                  anchor_dir=tmp_path / "anchors-rec",
                                  existing_promotion="promoted")
    assert recorded["promotion"]["status"] == "promoted"
    assert recorded["blocked"] is False
    assert recorded["divergence"]["differs"] is True
    assert recorded["verdict"]["verdict"] == "rejected"

    ws2 = _copy_fixture("fingerprint_mismatch", tmp_path / "enf")
    contract2 = json.loads((ws2 / "contract.json").read_text(encoding="utf-8"))
    enforced = apply_to_promotion(existing, contract2, workspace=ws2, mode="enforce",
                                  anchor_dir=tmp_path / "anchors-enf",
                                  existing_promotion="promoted")
    assert enforced["blocked"] is True
    assert enforced["promotion"]["status"] == "rejected"
    assert enforced["promotion"]["production_effective"] is False
    assert enforced["promotion"]["evidence_gate_blocked"] is True
    assert enforced["promotion"]["evidence_gate_verdict"] == "rejected"


# ── audit CLI ──────────────────────────────────────────────────────────
def test_audit_cli_markdown_and_text(tmp_path):
    ws, _, verdict, _, _ = _run_fixture("valid", tmp_path)
    path = tmp_path / "verdict.json"
    path.write_text(json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = render(path, "markdown")
    assert "# Evidence Gate Verdict" in markdown and "`promoted`" in markdown
    assert "| evidence_sha256 | pass |" in markdown
    text = render(path, "text")
    assert text.startswith("EVIDENCE GATE VERDICT: promoted")
    assert "contract_sha256=" in text

    ledger = ws / "state/evidence_gate/ledger.jsonl"
    ledger_md = render(ledger, "markdown")
    assert "# Evidence Gate Ledger" in ledger_md and "promotion.verdict" in ledger_md
    ledger_txt = render(ledger, "text")
    assert ledger_txt.startswith("EVIDENCE GATE LEDGER: 2 records")

    out = tmp_path / "audit.md"
    rc = audit_main([str(path), "--format", "markdown", "--out", str(out)])
    assert rc == 0 and out.read_text(encoding="utf-8") == markdown
    proc = subprocess.run(
        [sys.executable, "-m", "partner.components.evidence_gate.audit", str(path), "--format", "text"],
        cwd=str(Path(__file__).resolve().parents[1]), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "EVIDENCE GATE VERDICT: promoted" in proc.stdout


# ── event adapter ──────────────────────────────────────────────────────
def _event_workspace(tmp_path: Path, contract: dict, *, existing: str = "promoted") -> Path:
    ws = tmp_path / "event-ws"
    shutil.copytree(FIXTURES / "valid", ws)
    for name in ("artifacts", "ledger.jsonl", "anchor.jsonl"):
        source = ws / name
        if source.exists():
            continue
    (ws / "state/event_fabric").mkdir(parents=True, exist_ok=True)
    row = {"record_kind": "event_created", "event_type": "promotion.requested",
           "payload": {"contract": contract, "existing_promotion": existing}}
    (ws / "state/event_fabric/events.jsonl").write_text(
        json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    return ws


def test_adapter_subscribes_real_events_emits_and_dedupes(tmp_path):
    ws = _copy_fixture("valid", tmp_path / "fixture")
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    event_ws = _event_workspace(tmp_path, contract)
    adapter = build_adapter(event_ws, mode="record_only", anchor_dir=tmp_path / "anchors")
    verdicts = adapter.poll_once()
    assert len(verdicts) == 1 and verdicts[0]["verdict"] == "promoted"
    events_path = event_ws / "state/evidence_gate/events.jsonl"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert [row["name"] for row in events] == ["evidence.recorded", "promotion.verdict"]
    assert events[1]["payload"]["verdict"] == "promoted"
    # Cursor prevents duplicate evaluation.
    assert adapter.poll_once() == []
    # Adapter only wrote its own state dir, not a host production ledger.
    assert not (event_ws / "share").exists()


def test_adapter_enforce_blocks_bad_event_without_touching_host_ledger(tmp_path):
    ws = _copy_fixture("fingerprint_mismatch", tmp_path / "fixture")
    contract = json.loads((ws / "contract.json").read_text(encoding="utf-8"))
    event_ws = _event_workspace(tmp_path, contract)
    adapter = build_adapter(event_ws, mode="enforce", anchor_dir=tmp_path / "anchors")
    verdicts = adapter.poll_once()
    assert len(verdicts) == 1
    assert verdicts[0]["verdict"] == "rejected" and verdicts[0]["blocked"] is True
    assert not (event_ws / "share").exists()
    emitted = [json.loads(line) for line in
               (event_ws / "state/evidence_gate/events.jsonl").read_text(encoding="utf-8").splitlines()]
    verdict_event = [row for row in emitted if row["name"] == "promotion.verdict"][0]
    assert verdict_event["payload"]["blocked"] is True
    # The isolated host ledger is untouched; gate writes only state/evidence_gate.
    assert (event_ws / "ledger.jsonl").read_text(encoding="utf-8").count("tampered") == 0


def test_contract_from_real_replay_promotes_when_replay_exists(tmp_path):
    workspace = Path(os.environ.get("PARTNER_WORKSPACE") or (Path.home() / "partner_workspace"))
    replay = workspace / "state/evolution/replays/replay_code_copy/replay.json"
    if not replay.is_file():
        pytest.skip("real replay evidence not present in this environment")
    contract = contract_from_replay(replay)
    ws = tmp_path / "real"
    ws.mkdir()
    verdict = _component(ws, tmp_path).evaluate(contract, write_ledger=True,
                                                existing_promotion="promoted")
    assert verdict["verdict"] == "promoted"
    assert verdict["divergence"]["differs"] is False
    assert verdict["gate_ledger"]["chain_ok"] is True
    assert verdict["gate_ledger"]["anchor_ok"] is True


def test_composition_root_binds_evidence_gate_adapter_factory(tmp_path):
    from partner.boot import composer
    from partner.kernel import ports

    composer.install(force=True)
    bundle = ports.provider("evidence_gate")
    factory = bundle["adapter_factory"]()
    adapter = factory(tmp_path / "boot-ws", anchor_dir=tmp_path / "anchors")
    assert adapter.mode == "record_only"
    assert adapter.component.describe()["name"] == "evidence_gate"


def test_startup_subscription_is_env_gated(monkeypatch, tmp_path):
    from partner.events.evidence_gate import maybe_start_from_env, stop_subscription

    monkeypatch.delenv("PARTNER_EVIDENCE_GATE_SUBSCRIBE", raising=False)
    assert maybe_start_from_env(tmp_path) is None
    stop_subscription()
