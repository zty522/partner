"""Deterministic evidence digest for user-facing work messages.

The execution chain (execute -> verify -> reflect -> compose) passes command
receipts and metric artifacts between LLM nodes.  Each hop caps its input
(``summary[:400]``, ``max_chars=12000``, ...) so real measured numbers often
disappear before the compose node writes the message; the model then honestly
says "详细数值见报告" instead of reporting facts.

This module extracts the small set of decisive facts (latency, status codes,
counts, success/失败分布, percentages) from the node outputs *deterministically*
and renders (a) a compact prompt block and (b) a numeric guard that appends a
「实测数据」 line when the composed message dropped those numbers.  No extra LLM
call: the numbers always come from the flow's own outputs.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

# Node rows that carry real execution evidence, ordered by usefulness.
_EVIDENCE_NODES = ("verify", "execute", "core_settlement", "reflect", "sources", "answer")

# ``label -> value+unit`` inside free text: "TCP 54.35ms", "HTTP 200", "耗时 3.2s".
_UNIT_NUM = re.compile(
    r"(?P<label>[A-Za-z][A-Za-z0-9 _./-]{1,24}|[\u4e00-\u9fff]{1,10})?"
    r"\s*[:=：]?\s*(?P<value>-?\d+(?:\.\d+)?)\s*(?P<unit>ms|毫秒|秒|s\b|%|个|条|份|张|次|MB|KB|B\b)",
    re.IGNORECASE,
)
_STATUS_CODE = re.compile(r"(?:HTTP|status(?:_code)?|状态码|返回码)[^\d\n]{0,10}(?P<code>[2-5]\d\d)", re.IGNORECASE)
_JOB_DIST = re.compile(
    r"(?:jobs?|任务|作业)[^\d\n]{0,14}(?P<total>\d+)\s*[（(][^）)\n]{0,80}[）)]",
    re.IGNORECASE,
)
_STATUS_COUNT = re.compile(
    r"(?P<status>completed|failed|running|queued|cancelled|完成|失败|运行中|排队|已取消)\s*[:=]?\s*(?P<count>\d+)",
    re.IGNORECASE,
)
_COUNT_WORD = re.compile(r"(?P<count>\d+)\s*(?:个|条|份|张|次)(?P<label>[\u4e00-\u9fffA-Za-z ]{0,8})")
_KV_NUM = re.compile(r"(?P<label>[A-Za-z][A-Za-z0-9_./ -]{1,30})=(?P<value>-?\d+(?:\.\d+)?)\b")

_LABEL_HINTS = (
    "tcp", "http", "latency", "elapsed", "duration", "耗时", "延迟", "响应", "探活",
    "jobs", "job", "任务", "artifacts", "产物", "files", "文件", "count", "total",
    "completed", "failed", "running", "success", "rate", "成功率", "mae", "accuracy",
    "score", "p95", "p99", "qps", "throughput", "内存", "cpu", "状态码",
)

# Numbers that are never decisive evidence for a user message.
_NOISE_LABEL = re.compile(
    r"(?i)(token|hash|sha|uuid|version|版本|timestamp|时间戳|pid|index|序号|row_id|\bid\b)"
)


def _walk_strings(value: Any, out: list[str], *, depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(value, str):
        if value.strip():
            out.append(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (str, int, float, bool)):
                out.append(f"{key}={item}")
            else:
                _walk_strings(item, out, depth=depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value[:60]:
            _walk_strings(item, out, depth=depth + 1)


def _add(facts: list[dict], seen: set[tuple[str, str]], label: str, value: Any, unit: str = "") -> None:
    label = " ".join(str(label or "").split())[:40]
    raw = str(value)
    if not label or len(raw) > 18 or _NOISE_LABEL.search(label):
        return
    try:
        num = float(raw)
    except (TypeError, ValueError):
        return
    key = (label.lower(), raw)
    if key in seen:
        return
    seen.add(key)
    facts.append({"label": label, "value": num, "unit": unit})


def _scan_text(text: str, facts: list[dict], seen: set[tuple[str, str]]) -> None:
    for match in _UNIT_NUM.finditer(text):
        label = (match.group("label") or "").strip(" :：=")
        unit = match.group("unit") or ""
        if not label and unit in {"个", "条", "份", "张", "次"}:
            continue
        if not label:
            label = text[max(0, match.start() - 16):match.start()].strip(" ,，;；。\n")[-16:]
        elif unit.lower() in {"ms", "毫秒", "秒", "s", "%"} and not any(
                hint in label.lower() for hint in _LABEL_HINTS):
            # "TCP 连接 54.35ms": keep the preceding words as the label so the
            # fact is recognizable ("探活结果 TCP 连接").
            context = text[max(0, match.start() - 12):match.start()].strip(" ,，;；。\n：:")
            if context:
                label = (context + " " + label)[-24:]
        _add(facts, seen, label, match.group("value"), unit)
    for match in _STATUS_CODE.finditer(text):
        _add(facts, seen, "HTTP 状态码", match.group("code"), "")
    for match in _JOB_DIST.finditer(text):
        _add(facts, seen, "job 总数", match.group("total"), "个")
    for match in _STATUS_COUNT.finditer(text):
        _add(facts, seen, f"{match.group('status')} 数量", match.group("count"), "个")
    for match in _COUNT_WORD.finditer(text):
        label = match.group("label").strip()
        if label and _NOISE_LABEL.search(label):
            continue
        _add(facts, seen, label or "数量", match.group("count"), "个")
    for match in _KV_NUM.finditer(text):
        label = match.group("label").strip()
        if any(hint in label.lower() for hint in _LABEL_HINTS):
            _add(facts, seen, label, match.group("value"), "")


def build_evidence_digest(flow_outputs: Any, *, limit: int = 10) -> dict[str, Any]:
    """Extract decisive numeric facts from a flow's node outputs.

    Returns ``{"facts": [{"label", "value", "unit"}], "sources": [node names]}``.
    Empty ``facts`` means no constraint is applied downstream.
    """
    outputs = flow_outputs if isinstance(flow_outputs, dict) else {}
    facts: list[dict] = []
    seen: set[tuple[str, str]] = set()
    sources: list[str] = []
    for node in _EVIDENCE_NODES:
        row = outputs.get(node)
        if not isinstance(row, dict):
            continue
        strings: list[str] = []
        _walk_strings(row.get("semantic_output"), strings)
        if row.get("summary"):
            strings.append(str(row.get("summary")))
        if not strings:
            continue
        sources.append(node)
        for text in strings[:80]:
            _scan_text(text, facts, seen)
            if len(facts) >= limit * 3:
                break
    # Prefer facts that look decisive: latency/HTTP/percentages, then counts.
    def score(fact: dict) -> int:
        label = fact["label"].lower()
        unit = str(fact.get("unit") or "").lower()
        hints = sum(1 for hint in _LABEL_HINTS if hint in label)
        value = hints * 3
        if unit in {"ms", "毫秒", "秒", "s", "%"}:
            value += 3
        elif unit in {"个", "条", "份", "张", "次"}:
            value += 1
        return value

    # Collapse near-duplicates (the same measured number usually appears in the
    # summary *and* in structured fields under different labels).
    best: dict[tuple[float, str], dict] = {}
    for fact in facts:
        try:
            key = (round(float(fact["value"]), 4), str(fact.get("unit") or ""))
        except (TypeError, ValueError):
            continue
        current = best.get(key)
        if current is None or score(fact) > score(current):
            best[key] = fact
    facts = sorted(best.values(), key=score, reverse=True)[:limit]
    return {"facts": facts, "sources": sources}


def digest_prompt_block(digest: dict[str, Any]) -> str:
    facts = (digest or {}).get("facts") or []
    if not facts:
        return ""
    rows = []
    for fact in facts:
        unit = fact.get("unit") or ""
        value = fact.get("value")
        text = f"{value:g}" if isinstance(value, (int, float)) else str(value)
        rows.append(f"{fact['label']}={text}{unit}")
    return ("\n【实测数据·权威（本轮执行/验证真实测到；消息里至少引用其中 2–4 个关键数字，"
            "数值必须与这里一致，不能改成近似值）】\n" + "；".join(rows) + "\n")


def _numbers_in(text: str) -> list[str]:
    return re.findall(r"-?\d+(?:\.\d+)?", str(text))


def missing_facts(message: str, digest: dict[str, Any]) -> list[dict]:
    """Facts from the digest that the message never mentions."""
    present = _numbers_in(message)
    present_floats = []
    for token in present:
        try:
            present_floats.append(float(token))
        except ValueError:
            continue
    missing = []
    for fact in (digest or {}).get("facts") or []:
        try:
            value = float(fact.get("value"))
        except (TypeError, ValueError):
            continue
        if any(abs(value - seen) <= max(1e-9, abs(value) * 0.02) for seen in present_floats):
            continue
        missing.append(fact)
    return missing


def render_missing_line(facts: Iterable[dict]) -> str:
    parts = []
    for fact in list(facts)[:4]:
        unit = fact.get("unit") or ""
        value = fact.get("value")
        text = f"{value:g}" if isinstance(value, (int, float)) else str(value)
        parts.append(f"{fact['label']} {text}{unit}")
    return "实测数据：" + "、".join(parts) + "。"


def append_missing_numbers(message: str, digest: dict[str, Any]) -> str:
    """Append a deterministic 「实测数据」 line when the message lost the numbers.

    This is the numeric guard: it never rewrites the prose, it only guarantees
    that measured facts reach the user bubble.
    """
    text = str(message or "").strip()
    facts = (digest or {}).get("facts") or []
    if not text or not facts:
        return text
    missing = missing_facts(text, digest)
    present = len(facts) - len(missing)
    # Step in when the message quoted fewer than two measured facts (the
    # "200 only, see the report for the rest" failure mode). Two cited facts
    # are considered enough; the prose itself is never rewritten.
    if present >= 2 or len(missing) < 2:
        return text
    line = render_missing_line(missing[:3])
    if line in text:
        return text
    return text + ("\n\n" if "\n" in text else " ") + line


def digest_summary(digest: dict[str, Any]) -> str:
    return json.dumps((digest or {}).get("facts") or [], ensure_ascii=False)
