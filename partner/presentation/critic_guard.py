"""Deterministic guards around the message critic (2026-12-10).

The critic is an LLM and may deny evidence the round actually produced (real
sample: a review with two relevant sources was rewritten into "无法确认语料是否
足够").  These pure helpers keep the honesty guard out of the giant presentation
module: self-evolution can reason about and test them in isolation.
"""
from __future__ import annotations

import re
from typing import Any

ABSTENTION_DOWNGRADE_RE = re.compile(
    r"(无法确认|不能确认|缺少(?:对应)?(?:论文|证据|依据|来源)|没有(?:证据|依据)|"
    r"未取得(?:相关)?证据|暂不能可靠|待相关证据补齐)")

EVIDENCE_NODES = ("source_retrieve", "execute", "verify")


def has_execution_evidence(params: dict[str, Any]) -> bool:
    """Whether this round actually produced retrieval/execution/verification evidence."""

    outputs = params.get("flow_outputs") or {}
    for node in EVIDENCE_NODES:
        row = outputs.get(node) or {}
        if not isinstance(row, dict):
            continue
        sem = row.get("semantic_output") if isinstance(row.get("semantic_output"), dict) else {}
        if node == "source_retrieve":
            if sem.get("sources") or int(sem.get("external_fetched") or 0) > 0:
                return True
            continue
        if sem.get("business_delta") or sem.get("files") or sem.get("artifacts"):
            return True
        if row.get("files") or row.get("evidence_refs"):
            return True
        if node == "verify" and (sem.get("verified") is True or sem.get("scientific_claim_supported") is True):
            return True
    return False


def critic_downgrade_rejected(value: Any, params: dict[str, Any]) -> bool:
    """True when a critic revision denies evidence this round really produced.

    (2026-12-10) Real sample: execute produced a review with 2 relevant sources,
    the critic had not been given those artifacts, rejected the draft as
    "unsupported" and rewrote the bubble into "无法确认语料是否足够".  The
    product must never deny its own evidence, so such a revision is refused and
    the critic is retried with the evidence in view.
    """

    if not isinstance(value, dict):
        return False
    revised = str(value.get("revised_message") or "").strip()
    if not revised:
        return False
    if not has_execution_evidence(params):
        return False
    original = str(params.get("message") or "").strip()
    if ABSTENTION_DOWNGRADE_RE.search(original):
        return False  # the draft itself is already cautious; no downgrade to refuse
    return bool(ABSTENTION_DOWNGRADE_RE.search(revised))


def trim_to_sentence(text: str, limit: int) -> str:
    text = re.sub(r"^#{1,6}\s*", "", str(text or "").strip())
    text = text.replace("**", "").replace("`", "")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[: max(1, limit)]
    end = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"), cut.rfind("；"))
    if end >= 60:
        return cut[: end + 1]
    return cut.rstrip() + "。"


def evidence_derived_message(params: dict[str, Any], limit: int = 400) -> str:
    """Bubble text quoted from this round's execution receipt (invents nothing)."""

    outputs = params.get("flow_outputs") or {}
    execute = outputs.get("execute") or {}
    sem = execute.get("semantic_output") if isinstance(execute.get("semantic_output"), dict) else {}
    body = str(execute.get("summary") or sem.get("summary") or sem.get("outcome") or "").strip()
    if not body:
        body = str((outputs.get("verify") or {}).get("summary") or "").strip()
    if not body:
        return ""
    return trim_to_sentence(body, max(80, int(limit) - 40))

#: Strong denial wording only: a message can legitimately be cautious about one
#: claim, but these phrases deny the round's evidence wholesale.
_EVIDENCE_DENIAL_RE = re.compile(
    r"(无法确认现有语料|未取得主题匹配|缺少对应论文|没有证据支持|"
    r"暂不能可靠综述|具体三点结论需待相关证据补齐)")


def guard_evidence_denial(text: str, params: dict[str, Any]) -> str:
    """Replace a wholesale evidence denial with the execution-derived message.

    Last line of defence after the critic guard: if the delivered text still
    says the round produced no usable evidence while the flow actually produced
    retrieval/execution artifacts, quote the execute receipt instead.  Never
    edits a message that is merely cautious about a single claim.
    """

    value = str(text or "")
    if not value or not _EVIDENCE_DENIAL_RE.search(value):
        return text
    if not has_execution_evidence(params):
        return text
    derived = evidence_derived_message(params)
    return derived or text


__all__ = [
    "ABSTENTION_DOWNGRADE_RE",
    "critic_downgrade_rejected",
    "evidence_derived_message",
    "guard_evidence_denial",
    "has_execution_evidence",
    "trim_to_sentence",
]
