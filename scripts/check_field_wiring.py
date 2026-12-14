#!/usr/bin/env python3
"""Fail CI when an RSI contract field is documented but not wired.

Fields listed in ``WIRED`` must be referenced in executable code (outside
docstrings/comments).  Fields previously removed are listed in ``REMOVED`` and
must not reappear as documentation-only claims.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIRED = {
    "acceptance_criteria": "consumed by round_plan forward-looking checks",
    "feature_acceptance": "consumed by feature acceptance gate and tests plan",
    "outcome_contract": "consumed by C3 outcome gate",
    "reviewer_source": "consumed by independent review promotion gate",
    "held_out_tests": "consumed by paired baseline/candidate isolation and metrics",
    "paired_metrics": "consumed by C3 paired metrics gate",
}
REMOVED = {"layered_rules": "removed; no runtime consumer"}


def _references(tree: ast.AST) -> tuple[set[str], set[str]]:
    docstrings: set[int] = set()
    doc_text: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
                if isinstance(body[0].value.value, str):
                    doc_text.append(body[0].value.value)
    refs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            refs.add(node.id)
        elif isinstance(node, ast.Attribute):
            refs.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            refs.add(node.value)
    return refs, set(doc_text)


def scan(root: Path = ROOT) -> list[str]:
    refs: set[str] = set()
    docs: set[str] = set()
    doc_text: list[str] = []
    for path in sorted((root / "partner").rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        found, texts = _references(tree)
        refs |= found
        doc_text.extend(texts)
    doc_blob = "\n".join(doc_text)
    problems: list[str] = []
    for field, reason in WIRED.items():
        if field not in refs:
            problems.append(f"unwired field {field!r} ({reason})")
    for field, reason in REMOVED.items():
        if field in refs or field in doc_blob:
            problems.append(f"removed field {field!r} reappeared ({reason})")
    return problems


def main() -> int:
    problems = scan()
    if problems:
        print("field wiring check failed:")
        for row in problems:
            print(" - " + row)
        return 1
    print(f"field wiring OK ({len(WIRED)} wired, {len(REMOVED)} removed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
