"""Tests for the promotion gate and the eval task executor (step 5)."""

from __future__ import annotations

import json
from typing import Sequence

from partner.eval.gate import (
    INCONCLUSIVE,
    PROMOTE,
    REJECT,
    PromotionDecision,
    PromotionGate,
)
from partner.eval.ledger import EvidenceLedger
from partner.eval.runner import EvalRunner
from partner.eval.task import run_eval_task


class _FakeCommandRunner:
    """Deterministic subprocess double keyed by command content."""

    def __init__(self, outcomes: dict[str, tuple[int, str, str]] | None = None) -> None:
        self.outcomes = outcomes or {}
        self.calls: list[list[str]] = []

    def __call__(self, command: Sequence[str], *, cwd: str, timeout: float):
        cmd = [str(part) for part in command]
        self.calls.append(cmd)
        joined = " ".join(cmd)
        for needle, outcome in self.outcomes.items():
            if needle in joined:
                return outcome
        return (0, "301 passed in 30s", "")


def _gate(tmp_path, runner) -> PromotionGate:
    eval_runner = EvalRunner(tmp_path, runner=runner, python="python")
    return PromotionGate(tmp_path, runner=eval_runner, ledger=EvidenceLedger(tmp_path),
                         decisions_dir=tmp_path / "decisions")


def test_all_checks_pass_promotes(tmp_path):
    runner = _FakeCommandRunner()
    gate = _gate(tmp_path, runner)

    decision = gate.evaluate("cand_ok")

    assert decision.decision == PROMOTE
    assert decision.promoted is True
    assert len(decision.checks) == 3
    assert decision.reasons == []
    assert len(decision.evidence_ids) == 4  # 3 checks + decision
    assert gate.decision_path("cand_ok").is_file()


def test_failed_check_rejects(tmp_path):
    runner = _FakeCommandRunner({"pytest tests -q": (1, "1 failed, 300 passed", "")})
    gate = _gate(tmp_path, runner)

    decision = gate.evaluate("cand_bad")

    assert decision.decision == REJECT
    assert any("tests:" in reason for reason in decision.reasons)
    stored = json.loads(gate.decision_path("cand_bad").read_text(encoding="utf-8"))
    assert stored["decision"] == REJECT


def test_evaluator_error_is_inconclusive(tmp_path):
    runner = _FakeCommandRunner({"check_architecture.py": (124, "", "timed out after 300s")})
    gate = _gate(tmp_path, runner)

    decision = gate.evaluate("cand_unknown")

    assert decision.decision == INCONCLUSIVE
    assert any("timed out" in reason for reason in decision.reasons)


def test_unknown_check_name_is_inconclusive(tmp_path):
    gate = _gate(tmp_path, _FakeCommandRunner())
    decision = gate.evaluate("cand_ok", required=("frozen_contracts", "nope"))
    assert decision.decision == INCONCLUSIVE
    assert any("unknown eval spec" in reason for reason in decision.reasons)


def test_candidate_id_is_required(tmp_path):
    gate = _gate(tmp_path, _FakeCommandRunner())
    try:
        gate.evaluate("   ")
    except ValueError as exc:
        assert "candidate_id" in str(exc)
    else:  # pragma: no cover - assertion helper
        raise AssertionError("expected ValueError")


def test_eval_task_succeeds_on_promote(tmp_path):
    gate = _gate(tmp_path, _FakeCommandRunner())
    status, output, evidence, error = run_eval_task(
        tmp_path, {"candidate_id": "cand_ok", "checks": ["tests"]}, gate=gate
    )
    assert status == "succeeded"
    assert output["decision"] == PROMOTE
    assert evidence["evidence_ids"]
    assert error == ""


def test_eval_task_fails_on_reject(tmp_path):
    gate = _gate(tmp_path, _FakeCommandRunner({"pytest tests -q": (1, "1 failed", "")}))
    status, output, _evidence, error = run_eval_task(
        tmp_path, {"candidate_id": "cand_bad", "checks": ["tests"]}, gate=gate
    )
    assert status == "failed"
    assert output["decision"] == REJECT
    assert "rejected" in error


def test_eval_task_requires_candidate_id(tmp_path):
    status, output, evidence, error = run_eval_task(tmp_path, {})
    assert status == "failed"
    assert "candidate_id" in error
    assert output == {} and evidence == {}


def test_decision_payload_roundtrip():
    decision = PromotionDecision(candidate_id="c", decision=PROMOTE)
    payload = decision.to_dict()
    assert payload["api_version"] == 1
    assert payload["decision"] == PROMOTE
    assert payload["candidate_id"] == "c"
