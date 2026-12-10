"""Deterministic cleanup of fact-audit rows (extracted 2026-12-10).

Some providers answer the "unsupported claims" list with a claim/reason object
for *every* reviewed claim, including ones they explicitly say are supported.
A positive support explanation must not poison an otherwise clean audit;
ambiguous objects and all string findings stay fail-closed.
"""
from __future__ import annotations

import re
from typing import Any


def normalize_unsupported_claims(value: Any) -> list[Any]:
    findings = value if isinstance(value, list) else []
    unsupported = []
    positive = re.compile(r"(?:有|由|得到|可以|可被|已经|已获|直接)?支持|符合事实|基本符合|不构成.*(?:错误|问题)|可接受")
    negative = re.compile(r"不支持|未支持|证据不足|不足以|缺少|无依据|无法推出|捏造")
    for finding in findings:
        if not isinstance(finding, dict):
            unsupported.append(finding)
            continue
        if finding.get("supported") is True or finding.get("unsupported") is False:
            continue
        if finding.get("supported") is False or finding.get("unsupported") is True:
            unsupported.append(finding)
            continue
        reason = str(finding.get("reason") or "")
        if positive.search(reason) and not negative.search(reason):
            continue
        unsupported.append(finding)
    return unsupported


__all__ = ["normalize_unsupported_claims"]
