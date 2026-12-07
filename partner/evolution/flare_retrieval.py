"""FLARE-style active retrieval preflight (EMNLP 2023, arXiv 2305.06983).

Forward-Looking Active REtrieval augmented generation (FLARE) actively decides
WHEN and WHAT to retrieve across generation: a forward-looking prediction of the
upcoming content is used as the query, and if the predicted sentence contains
low-confidence tokens, relevant documents are retrieved and the sentence is
regenerated with evidence.

Here the "generation" is the learning claim-crosscheck: each claim is
forward-checked; low-confidence claims (factual assertion without bound source,
or no confidence score) trigger an extra retrieval query that is injected as
evidence into the rewrite instruction.

Deterministic and LLM-free.
"""
from __future__ import annotations

import re
from typing import Any

_LOW_CONF_MARKS = ("可能", "大概", "也许", "疑似", "据说", "应该", "或许", "我不确定", "maybe", "possibly", "probably")
_HEDGE_MARKS = ("可能", "大概", "也许", "疑似", "据说", "或许")
_FACT_MARKS = ("率", "量", "指标", "均值", "中位数", "误差", "占比", "分", "%", "论文", "方法", "实验", "效果", "结果")


def _sentences(text: str) -> list[str]:
    text = str(text or "")
    parts = re.split(r"[。！？!?；;\n]", text)
    return [p.strip() for p in parts if len(p.strip()) >= 8]


def _is_factual_claim(sentence: str) -> bool:
    s = sentence
    if any(m in s for m in _HEDGE_MARKS):
        return False  # hedged: not an over-confident factual assertion
    return any(m in s for m in _FACT_MARKS) or bool(re.search(r"\d", s))


def should_retrieve(claim_text: str, confidence: Any = None, threshold: float = 0.7) -> bool:
    """True when a factual assertion lacks bound evidence or a sufficient
    confidence score (FLARE's low-confidence trigger)."""
    if confidence is None:
        return _is_factual_claim(claim_text)
    try:
        return float(confidence) < threshold
    except (TypeError, ValueError):
        return _is_factual_claim(claim_text)


def compose_query(claim_text: str, max_len: int = 120) -> str:
    """Deterministic query from a forward-looking claim: strip hedges and
    citation brackets, keep the factual core."""
    q = str(claim_text or "").strip()
    q = re.sub(r"\[[^\]]*\]", "", q)
    q = re.sub(r"（[^）]*）", "", q)
    q = re.sub(r"\([^)]*\)", "", q)
    for m in _LOW_CONF_MARKS:
        q = q.replace(m, "")
    q = re.sub(r"\s+", " ", q).strip(" ，。,.；;")
    if len(q) > max_len:
        q = q[:max_len]
    return q


def claim_source_binding(claim_text: str, source_ids: list[str]) -> tuple[list[str], list[str]]:
    """Split claims into (bound, unbound).  A claim is bound when it references a
    known source id (e.g. [s1] / (arxiv:...) / URL fragment) or contains no
    factual mark at all."""
    bound: list[str] = []
    unbound: list[str] = []
    known = set(str(s or "") for s in (source_ids or []))
    for sent in _sentences(claim_text):
        if not _is_factual_claim(sent):
            continue
        hit = any(k and (k in sent or str(k).split("/")[-1] in sent) for k in known)
        if hit:
            bound.append(sent)
        else:
            unbound.append(sent)
    return bound, unbound


def preflight(params: dict[str, Any]) -> dict[str, Any]:
    """Deterministic FLARE preflight for claim crosscheck.

    Returns meta {low_confidence_claims, queries, triggered, suffix} where
    suffix is the evidence-injection text appended to the LLM instruction.
    """
    claims_texts: list[str] = []
    claims = params.get("claims")
    if isinstance(claims, str):
        claims_texts.append(claims)
    elif isinstance(claims, list):
        claims_texts.extend(str(c) for c in claims)
    elif isinstance(claims, dict):
        claims_texts.extend(str(v) for v in claims.values())
    flow = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    for node in flow.values():
        if not isinstance(node, dict):
            continue
        sem = node.get("semantic_output")
        if isinstance(sem, dict):
            for key in ("findings", "claims", "summary", "content"):
                if isinstance(sem.get(key), str):
                    claims_texts.append(str(sem[key]))
                elif isinstance(sem.get(key), list):
                    claims_texts.extend(str(x) for x in sem[key])
    if not claims_texts:
        return {"low_confidence_claims": [], "queries": [], "triggered": False, "suffix": ""}

    source_ids: list[str] = []
    for node in flow.values():
        if isinstance(node, dict):
            source_ids.extend(str(v) for v in node.get("evidence_refs") or [])
    source_ids.extend(str(v) for v in (params.get("evidence_refs") or []))

    low: list[str] = []
    queries: list[str] = []
    for text in claims_texts:
        _, unbound = claim_source_binding(text, source_ids)
        for sent in unbound:
            if should_retrieve(sent):
                low.append(sent)
                q = compose_query(sent)
                if q and q not in queries:
                    queries.append(q)
    if not low:
        return {"low_confidence_claims": [], "queries": [], "triggered": False, "suffix": ""}
    suffix = ("；FLARE 前瞻检索触发：以下论断低置信且未绑定来源，"
              "请按给出的查询补检索证据后再核对/重写：" +
              "；".join(queries[:6]))
    return {"low_confidence_claims": low, "queries": queries,
            "triggered": True, "suffix": suffix}
