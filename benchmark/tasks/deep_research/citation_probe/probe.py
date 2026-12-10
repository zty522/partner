"""Probe: a research answer must cite sources, keep structure and mention counter-evidence."""
from __future__ import annotations

import json
import re
from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    rubric = json.loads((fixtures_dir / "rubric.json").read_text(encoding="utf-8"))
    answer = (fixtures_dir / "response.md").read_text(encoding="utf-8")
    links = re.findall(r"\[[^\]]+\]\((https?://[^)]+)\)", answer)
    sections = [section for section in rubric["required_sections"] if section in answer]
    anti = [word for word in rubric["counter_evidence_keywords"]
            if word.lower() in answer.lower()]
    checks = {
        "min_links": len(set(links)) >= int(rubric["min_links"]),
        "required_sections": len(sections) == len(rubric["required_sections"]),
        "counter_evidence": bool(anti),
    }
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"links": sorted(set(links)), "sections": sections,
                        "counter_evidence": anti, "checks": checks}}
