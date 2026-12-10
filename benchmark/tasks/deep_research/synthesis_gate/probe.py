"""Probe: synthesis table strength + citation gate + template stripping."""
from __future__ import annotations

import json
from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from partner.events.research.quality import build_claims_table, enforce_message

    sources = json.loads((fixtures_dir / "sources.json").read_text(encoding="utf-8"))
    table = build_claims_table(sources)
    raw = "工作已完成。\n【阶段总结】supported\n一句话总结：完成。\n本轮检索有结论。"
    message = enforce_message(raw, table)
    checks = {
        "sources": table["source_count"] == 4,
        "strong_claim": bool(table["strong_claims"]),
        "weak_claim": bool(table["weak_claims"]),
        "counter_evidence": bool(table["counter_evidence_claims"]),
        "templates_removed": "【阶段总结】" not in message and "一句话总结" not in message,
        "citations_present": message.count("https://example.org/") >= 3,
    }
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"checks": checks, "coverage": table["coverage"]}}
