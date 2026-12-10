"""Deterministic de-duplication of outbound message tails (single entry).

Composer, critic and the summary composer can each end a message with the same
closing summary (observed: 「一句话总结：…」 twice, or the last sentence copied
from the previous one).  Every final outbound text passes through
``dedupe_outbound`` so a bubble only carries one closing summary.

Extracted from ``events/report/presentation.py`` (2026-12-10) to keep that module
patchable by self-evolution.
"""
from __future__ import annotations

import re
from typing import Any


def tail_norm(sentence: str) -> str:
    cleaned = re.sub(r'^\s*一句话总结\s*[：:]\s*', '', sentence or '')
    return re.sub(r'[\s。！？!?；;，,、：:]+', '', cleaned)


def dedupe_message_tail(text: str) -> str:
    """Drop a duplicated closing summary from an outbound message."""
    if not isinstance(text, str) or len(text.strip()) < 4:
        return text
    # 1) 「一句话总结：…」重复出现：只保留最后一次（最完整、最靠近结尾）。
    while True:
        hits = list(re.finditer(r'一句话总结\s*[：:]', text))
        if len(hits) <= 1:
            break
        first = hits[0]
        end = first.end()
        while end < len(text) and text[end] not in '。！？!?\n':
            end += 1
        if end < len(text) and text[end] in '。！？!?':
            end += 1
        start = first.start()
        while start > 0 and text[start - 1] in '\r\n ':
            start -= 1
        text = text[:start] + text[end:]
    # 2) 结尾两段完全相同：只保留一段。
    paragraphs = text.rstrip().split('\n\n')
    if len(paragraphs) >= 2 and tail_norm(paragraphs[-1]) and \
            tail_norm(paragraphs[-1]) == tail_norm(paragraphs[-2]):
        text = '\n\n'.join(paragraphs[:-1])
    # 3) 最后一句与倒数第二句完全相同：只保留一句。
    spans = [m.span() for m in re.finditer(r'[^。！？!?；;\n]+[。！？!?；;]?', text)
             if m.group(0).strip()]
    if len(spans) >= 2:
        last, prev = spans[-1], spans[-2]
        if tail_norm(text[last[0]:last[1]]) == tail_norm(text[prev[0]:prev[1]]):
            text = (text[:prev[0]] + text[last[0]:]).rstrip()
    return text


def dedupe_outbound(out: Any) -> Any:
    if isinstance(out, dict):
        for key in ("message", "candidate_message"):
            value = out.get(key)
            if isinstance(value, str) and value:
                cleaned = dedupe_message_tail(value)
                if cleaned != value:
                    out[key] = cleaned
    return out


__all__ = ["dedupe_message_tail", "dedupe_outbound", "tail_norm"]
