"""Promotion gate for self-evolution candidates (task graph step 5).

Self-evolution produces candidate changes; this gate decides whether one may be
promoted.  The rule is deliberately mechanical:

* every required check runs as a deterministic subprocess (frozen contracts,
  architecture guard, test suite);
* all checks must pass -> ``promote``;
* any check fails -> ``reject``;
* the evaluator itself is unavailable/crashed/timed out -> ``inconclusive``
  (never promote on missing evidence).

Every check and the final decision are appended to the evidence ledger, and the
decision is also written to ``state/evolution/decisions/<candidate>.json`` so a
later reader (agent or human) can replay why something was promoted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from partner.eval.ledger import DEFAULT_DECISIONS_DIR, EvidenceLedger
from partner.eval.runner import EvalResult, EvalRunner

DECISION_API_VERSION = 1
PROMOTE = "promote"
REJECT = "reject"
INCONCLUSIVE = "inconclusive"
DECISIONS = (PROMOTE, REJECT, INCONCLUSIVE)
DEFAULT_REQUIRED_CHECKS = ("frozen_contracts", "architecture", "tests")
MAX_REASONS = 10


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class PromotionDecision:
    """One recorded gate decision for one candidate."""

    candidate_id: str
    decision: str = INCONCLUSIVE
    checks: List[Dict[str, Any]] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)
    created_at: str = ""
    notes: str = ""
    api_version: int = DECISION_API_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return {
            "api_version": self.api_version,
            "candidate_id": self.candidate_id,
            "decision": self.decision,
            "checks": list(self.checks),
            "reasons": list(self.reasons),
            "evidence_ids": list(self.evidence_ids),
            "created_at": self.created_at,
            "notes": self.notes,
        }

    @property
    def promoted(self) -> bool:
        return self.decision == PROMOTE


class PromotionGate:
    """Evaluate candidates against deterministic repository checks."""

    def __init__(
        self,
        workspace: Union[str, Path],
        *,
        runner: Optional[EvalRunner] = None,
        ledger: Optional[EvidenceLedger] = None,
        decisions_dir: Union[str, Path, None] = None,
        required: Sequence[str] = DEFAULT_REQUIRED_CHECKS,
    ) -> None:
        self.workspace = Path(workspace)
        self.runner = runner if runner is not None else EvalRunner(self.workspace)
        self.ledger = ledger if ledger is not None else EvidenceLedger(self.workspace)
        self.decisions_dir = (
            Path(decisions_dir)
            if decisions_dir is not None
            else self.workspace / DEFAULT_DECISIONS_DIR
        )
        self.required = tuple(str(item) for item in required)

    # -- main entry point ------------------------------------------------
    def evaluate(
        self,
        candidate_id: str,
        *,
        required: Optional[Sequence[str]] = None,
        notes: str = "",
    ) -> PromotionDecision:
        candidate = str(candidate_id or "").strip()
        if not candidate:
            raise ValueError("candidate_id is required")
        names = tuple(str(item) for item in (required or self.required))
        if not names:
            raise ValueError("at least one check is required")

        checks: List[Dict[str, Any]] = []
        reasons: List[str] = []
        evidence_ids: List[str] = []
        infrastructure_failure = False

        for name in names:
            try:
                spec = self.runner.spec(name)
            except KeyError:
                infrastructure_failure = True
                reasons.append(f"{name}: unknown eval spec")
                continue
            result: EvalResult = self.runner.run(spec)
            checks.append(result.to_payload())
            evidence = self.ledger.append(
                "eval_check",
                candidate_id=candidate,
                summary=f"{name}: {'ok' if result.ok else 'failed'} ({result.summary})",
                payload={
                    "check": name,
                    "ok": result.ok,
                    "returncode": result.returncode,
                    "elapsed_seconds": result.elapsed_seconds,
                    "metrics": dict(result.metrics),
                    "error": result.error,
                },
            )
            evidence_ids.append(evidence.evidence_id)
            if result.error:
                infrastructure_failure = True
                reasons.append(f"{name}: {result.error}")
            elif not result.ok:
                reasons.append(
                    f"{name}: returncode {result.returncode}: {result.summary[:200]}"
                )

        if infrastructure_failure:
            verdict = INCONCLUSIVE
            if not reasons:
                reasons = ["evaluator infrastructure failure"]
        elif reasons:
            verdict = REJECT
        else:
            verdict = PROMOTE

        decision = PromotionDecision(
            candidate_id=candidate,
            decision=verdict,
            checks=checks,
            reasons=reasons[:MAX_REASONS],
            evidence_ids=evidence_ids,
            created_at=_now_iso(),
            notes=str(notes or ""),
        )
        evidence = self.ledger.append(
            "promotion_decision",
            candidate_id=candidate,
            summary=f"{verdict} ({len(checks)} checks, {len(reasons)} reasons)",
            payload=decision.to_dict(),
        )
        decision.evidence_ids = list(decision.evidence_ids) + [evidence.evidence_id]
        self._write_decision(decision)
        return decision

    # -- persistence -----------------------------------------------------
    def decision_path(self, candidate_id: str) -> Path:
        return self.decisions_dir / f"{candidate_id}.json"

    def _write_decision(self, decision: PromotionDecision) -> None:
        try:
            self.decisions_dir.mkdir(parents=True, exist_ok=True)
            path = self.decision_path(decision.candidate_id)
            payload = decision.to_dict()
            payload["evidence_ids"] = list(decision.evidence_ids)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            tmp.replace(path)
        except OSError:
            # The ledger record above is the authoritative audit entry; a
            # failed convenience file must not turn a decision into an error.
            return


__all__ = [
    "DECISIONS",
    "DECISION_API_VERSION",
    "DEFAULT_REQUIRED_CHECKS",
    "INCONCLUSIVE",
    "PROMOTE",
    "PromotionDecision",
    "PromotionGate",
    "REJECT",
]
