"""Deterministic research quality pipeline: query fan-out, claims table, citations.

This module is LLM-free on purpose: it turns retrieved sources into a claim
table with source links, detects weak (single-source) claims, and enforces a
citation gate on the final message.  The model may write prose, but the
evidence structure and citation requirements are deterministic.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Tuple
from urllib.parse import urlparse

MIN_SOURCES = 5
MAX_QUERIES = 10
WEAK_SUPPORT = 2  # a claim needs >=2 independent sources to count as strong
COUNTER_RE = re.compile(r"(?i)(审计|反证|局限|held-out|placebo|失败|风险|limitation|contradict|audit)")
INTERNAL_LINE_RE = re.compile(
    r"(^\s*【(?:阶段总结|结算|执行说明)】|本轮裁决与执行说明存在差异|^\)?\s*结算|settlement_class)")
TEMPLATE_LINE_RE = re.compile(r"^\s*一句话总结\s*[：:]")

_STOP = frozenset("the a an of and or for to in on with by from is are was were be been "
                  "this that these those as at it its into than then we our their".split())


def _tokens(text: Any) -> set[str]:
    return {word for word in re.findall(r"[a-zA-Z][a-zA-Z0-9-]{2,}", str(text or "").lower())
            if word not in _STOP}


def expand_queries(request: str, planned: Iterable[Any] = (), *,
                   max_queries: int = MAX_QUERIES) -> List[str]:
    """Deterministic query fan-out: topic queries + risk/audit/benchmark angles."""

    base: List[str] = []
    for row in planned or []:
        text = str(row.get("text") or row.get("query") or "") if isinstance(row, dict) else str(row)
        text = re.sub(r"\s+", " ", text).strip()
        if text and text not in base:
            base.append(text)
    if not base:
        request_text = str(request or "")
        # Prefer English phrases (arXiv indexes English); fall back to a clip.
        phrases = re.findall(r"[A-Za-z][A-Za-z0-9\-\.]{2,}(?:\s+[A-Za-z][A-Za-z0-9\-\.]{2,}){0,4}",
                             request_text)
        phrases = [p.strip() for p in phrases if re.search(r"[a-zA-Z]{4}", p)]
        base = [max(phrases, key=len)] if phrases else [request_text[:400]]
    angles = ["risk control", "safety audit", "benchmark evaluation", "reproduction",
              "survey", "limitations", "held-out evaluation"]
    queries: List[str] = []
    for query in base:
        if query not in queries:
            queries.append(query)
    for angle in angles:
        for query in list(base)[:3]:
            candidate = f"{query} {angle}".strip()
            if candidate not in queries:
                queries.append(candidate)
        if len(queries) >= max_queries:
            break
    return queries[:max_queries]


def _source_claims(source: Dict[str, Any]) -> List[str]:
    claims: List[str] = []
    notes = ((source.get("deep_read") or {}).get("notes") or {}) if isinstance(source, dict) else {}
    for key in ("findings", "transferable", "method", "mechanism", "limitations"):
        value = notes.get(key) if isinstance(notes, dict) else None
        rows = value if isinstance(value, list) else ([value] if value else [])
        for row in rows:
            text = str(row or "").strip()
            # Strip inline "(依据：...)" citation tails; keep the claim itself.
            text = re.split(r"（依据[:：]", text, maxsplit=1)[0].strip(" 　-•·。；;")
            if text and text not in claims:
                claims.append(text)
    if not claims:
        title = str(source.get("title") or "").strip()
        snippet = str(source.get("snippet") or source.get("text_excerpt") or "").strip()
        if title:
            claims.append(f"{title}: {snippet[:200]}" if snippet else title)
    return claims[:6]


def _source_ref(source: Dict[str, Any]) -> Dict[str, str]:
    url = str(source.get("url") or "")
    title = str(source.get("title") or "").strip()
    if not title and url:
        host = urlparse(url).netloc or "source"
        title = f"{host} source"
    return {"title": title or "source", "url": url}


def _similar(left: str, right: str) -> bool:
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return False
    return len(a & b) / max(1, len(a | b)) >= 0.35


def build_claims_table(sources: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Cluster source claims into a claims table with source links."""

    rows = [source for source in sources or [] if isinstance(source, dict)]
    source_refs = [_source_ref(source) for source in rows
                   if str(source.get("url") or "").strip()]
    clusters: List[Dict[str, Any]] = []
    for source in rows:
        ref = _source_ref(source)
        for claim in _source_claims(source):
            target = next((row for row in clusters if _similar(row["claim"], claim)), None)
            if target is None:
                clusters.append({"claim": claim, "sources": [ref]})
            elif all(existing.get("url") != ref.get("url") for existing in target["sources"]):
                target["sources"].append(ref)
    for row in clusters:
        row["support_count"] = len(row["sources"])
        row["strength"] = "strong" if row["support_count"] >= WEAK_SUPPORT else "weak"
    strong = [row for row in clusters if row["strength"] == "strong"]
    counter = [row for row in clusters if COUNTER_RE.search(row["claim"])]
    return {
        "sources": source_refs,
        "source_count": len(source_refs),
        "claims": clusters,
        "strong_claims": strong,
        "weak_claims": [row for row in clusters if row["strength"] == "weak"],
        "counter_evidence_claims": counter,
        "coverage": {
            "sources": len(source_refs),
            "claims": len(clusters),
            "strong": len(strong),
            "counter": len(counter),
        },
    }


def render_markdown(table: Dict[str, Any]) -> str:
    lines = ["## 检索说明",
             f"本轮有效来源 {table.get('source_count', 0)} 份；"
             f"强证据要点 {len(table.get('strong_claims') or [])} 条、"
             f"弱证据要点 {len(table.get('weak_claims') or [])} 条。"]
    if table.get("claims"):
        lines.append("\n## 要点")
        for index, row in enumerate(table.get("strong_claims") or table.get("claims") or [], 1):
            links = "、".join(f"[{ref['title'][:60]}]({ref['url']})"
                              for ref in row.get("sources") or [] if ref.get("url"))
            lines.append(f"{index}. {row['claim']}{('（来源：' + links + '）') if links else ''}")
    if table.get("counter_evidence_claims"):
        lines.append("\n## 反证/审计")
        for row in table["counter_evidence_claims"][:3]:
            links = "、".join(f"[{ref['title'][:60]}]({ref['url']})"
                              for ref in row.get("sources") or [] if ref.get("url"))
            lines.append(f"- {row['claim']}{('（' + links + '）') if links else ''}")
    return "\n".join(lines)


def _links(text: str) -> List[str]:
    return re.findall(r"\[[^\]]+\]\((https?://[^)]+)\)", str(text or ""))


def enforce_message(message: str, table: Dict[str, Any], *,
                    min_links: int = 3) -> str:
    """Citation/template gate for research replies (deterministic, idempotent)."""

    text = str(message or "")
    if not isinstance(table, dict) or not table.get("source_count"):
        return text
    kept: List[str] = []
    for line in text.splitlines():
        if INTERNAL_LINE_RE.search(line):
            continue
        if TEMPLATE_LINE_RE.search(line.strip()):
            continue
        kept.append(line)
    text = "\n".join(kept).strip()
    # Closing-summary fallback may run after this gate in some pipelines; strip
    # a template line anywhere in the final text as well (research only).
    text = "\n".join(line for line in text.splitlines()
                      if not TEMPLATE_LINE_RE.search(line.strip())).strip()
    if not text:
        text = "本轮检索与综合结果如下。"
    links = _links(text)
    seen_urls = set(links)
    missing = [ref for ref in table.get("sources") or []
               if ref.get("url") and ref["url"] not in seen_urls]
    if len(links) < min_links and missing:
        text += "\n\n## 来源\n" + "\n".join(
            f"- [{ref['title'][:80]}]({ref['url']})" for ref in missing[:6])
    if not any(row.get("claim") and row["claim"][:12] in text
               for row in table.get("claims") or []):
        points = (table.get("strong_claims") or table.get("claims") or [])[:3]
        if points:
            bullets = []
            for index, row in enumerate(points, 1):
                links_text = "、".join(f"[{ref['title'][:50]}]({ref['url']})"
                                       for ref in row.get("sources") or [] if ref.get("url"))
                bullets.append(f"{index}. {row['claim']}"
                               + (f"（来源：{links_text}）" if links_text else ""))
            text += "\n\n## 要点\n" + "\n".join(bullets)
    return text


def _relevance_filter(sources: List[Dict[str, Any]], request: str) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Keep only sources that match the current request topic (no notes/scope).

    Downstream execute may already have produced prose; the claims table/bubble
    must not list an off-topic paper as a "point" merely because it was fetched
    by a drifted query.
    """

    if not str(request or "").strip():
        return list(sources), []
    try:
        from .active_learning import _term_in_text, _topic_terms
        terms = _topic_terms(request)
        terms = {term for term in terms if re.search(r"[A-Za-z]", term)}
    except Exception:  # noqa: BLE001 - deterministic fallback: no filter
        return list(sources), []
    if not terms:
        return list(sources), []
    kept: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for source in sources:
        if source.get("user_requested"):
            kept.append(source)
            continue
        hay = " ".join(str(source.get(key) or "") for key in
                       ("title", "snippet", "claim", "text", "summary")).lower()
        if not hay.strip() or any(_term_in_text(term, hay) for term in terms):
            kept.append(source)
        else:
            rejected.append(source)
    return kept, rejected


def synthesize_research(ctx: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """Event handler: build the claims table from retrieved sources (no LLM)."""

    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    sources: List[Dict[str, Any]] = []
    for node_id in ("source_retrieve", "source_read", "read"):
        node = outputs.get(node_id)
        if not isinstance(node, dict):
            continue
        semantic = node.get("semantic_output") if isinstance(node.get("semantic_output"), dict) else node
        rows = semantic.get("sources") if isinstance(semantic, dict) else None
        if isinstance(rows, list):
            sources.extend(row for row in rows if isinstance(row, dict))
    request = str(params.get("request") or params.get("original_request") or "")
    sources, off_topic = _relevance_filter(sources, request)
    table = build_claims_table(sources)
    if off_topic:
        table["off_topic_filtered"] = len(off_topic)
    return {
        "ok": True,
        "status": "completed",
        "semantic_output": table,
        "summary": (f"综合 {table['source_count']} 份来源：{len(table['strong_claims'])} 条强证据、"
                    f"{len(table['weak_claims'])} 条弱证据、{len(table['counter_evidence_claims'])} 条反证"),
        "evidence_refs": [ref["url"] for ref in table.get("sources") or [] if ref.get("url")],
    }


def table_from_outputs(flow_outputs: Any) -> Dict[str, Any] | None:
    """Find an existing synthesis table in flow outputs (source_retrieve or synthesize)."""

    if not isinstance(flow_outputs, dict):
        return None
    for node_id in ("research_synthesize", "synthesize", "source_retrieve", "research"):
        node = flow_outputs.get(node_id)
        if not isinstance(node, dict):
            continue
        semantic = node.get("semantic_output") if isinstance(node.get("semantic_output"), dict) else node
        if isinstance(semantic, dict):
            table = semantic.get("synthesis") if isinstance(semantic.get("synthesis"), dict) else semantic
            if isinstance(table, dict) and table.get("claims") is not None and table.get("sources"):
                return table
    return None


__all__ = ["MAX_QUERIES", "MIN_SOURCES", "build_claims_table", "enforce_message",
           "expand_queries", "render_markdown", "synthesize_research",
           "table_from_outputs"]
