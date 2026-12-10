#!/usr/bin/env python3
"""Validate public RSI docs: front matter, catalog freshness, links, budgets, secrets."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
# Patterns are assembled from fragments so this public checker never embeds a
# literal private path that the pre-push leak scanner would (correctly) flag.
SECRET_PATTERNS = [
    re.compile("/export/" + "home/"),
    re.compile("C:" + "\\\\Users\\\\", re.I),
    re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY"),
    re.compile(r"\bsk-[A-Za-z0-9]{16,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)api[_-]?key\s*[:=]\s*[A-Za-z0-9]"),
    re.compile(r"(?i)password\s*[:=]\s*\S"),
]
PRIVATE_STATE_PATTERNS = [
    re.compile(r"state/application/jobs/"),
    re.compile(r"state/event_runtime/work/"),
]


def main() -> int:
    problems: list[str] = []
    result = subprocess.run([sys.executable, "tools/build_docs_catalog.py", "--check"],
                            cwd=str(ROOT), capture_output=True, text=True)
    if result.returncode != 0:
        problems.append(result.stdout.strip() or result.stderr.strip())
    for path in sorted(DOCS.rglob("*.md")):
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                problems.append(f"{rel}: secrets pattern matched: {pattern.pattern}")
        for pattern in PRIVATE_STATE_PATTERNS:
            if pattern.search(text):
                problems.append(f"{rel}: private runtime state reference: {pattern.pattern}")
        for target in LINK_RE.findall(text):
            value = str(target).strip()
            if not value or value.startswith(("http://", "https://", "#", "mailto:")):
                continue
            if value.startswith("dsh-resource://"):
                continue
            link_path = (path.parent / value.split("#", 1)[0]).resolve()
            if not link_path.exists():
                problems.append(f"{rel}: broken local link {value}")
    # Budget: front matter max_chars is enforced by the catalog generator schema;
    # here we check the catalog's chars do not exceed max_chars.
    import yaml

    catalog = yaml.safe_load((DOCS / "catalog.yaml").read_text(encoding="utf-8"))
    for row in catalog.get("documents") or []:
        if int(row.get("chars") or 0) > int(row.get("max_chars") or 0):
            problems.append(f"{row['path']}: {row['chars']} > max_chars {row['max_chars']}")
    if problems:
        print("docs check FAILED:", file=sys.stderr)
        for problem in problems:
            print(" -", problem, file=sys.stderr)
        return 1
    print(f"docs check OK ({len(list(DOCS.rglob('*.md')))} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
