"""Evidence, evaluation and promotion for self-evolution (task graph step 5)."""

from partner.eval.gate import (
    INCONCLUSIVE,
    PROMOTE,
    REJECT,
    PromotionDecision,
    PromotionGate,
)
from partner.eval.ledger import EvidenceLedger, EvidenceRecord
from partner.eval.runner import EvalResult, EvalRunner, EvalSpec
from partner.eval.task import run_eval_task

__all__ = [
    "INCONCLUSIVE",
    "PROMOTE",
    "REJECT",
    "EvalResult",
    "EvalRunner",
    "EvalSpec",
    "EvidenceLedger",
    "EvidenceRecord",
    "PromotionDecision",
    "PromotionGate",
    "run_eval_task",
]
