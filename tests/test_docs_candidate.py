"""Docs candidates: only docs paths, privacy-safe, build/link checked."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _diff(path: str, body: str = "hello") -> str:
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1,1 +1,2 @@\n old\n+{body}\n")


def test_docs_patch_paths_and_privacy():
    from partner.evolution.docs_candidate import validate_docs_patch

    ok = validate_docs_patch(ROOT, _diff("docs/rsi/release.md", "new line"),
                             run_checks=False)
    assert ok["ok"] is True, ok["problems"]
    local = validate_docs_patch(ROOT, _diff("docs-local/current_status.md", "new line"),
                                run_checks=False)
    assert local["ok"] is True
    bad_path = validate_docs_patch(ROOT, _diff("partner/events/project.py", "x"),
                                   run_checks=False)
    assert bad_path["ok"] is False
    private = validate_docs_patch(ROOT, _diff("docs/rsi/release.md", "/home/example/secret"),
                                  run_checks=False)
    assert private["ok"] is False


def test_docs_freshness_gate():
    from partner.evolution.docs_candidate import docs_freshness_gate

    assert docs_freshness_gate(["partner/events/project.py"], [])["ok"] is False
    assert docs_freshness_gate(["partner/events/project.py"],
                               ["docs/rsi/interfaces/x.md"])["ok"] is True
    assert docs_freshness_gate(["docs/rsi/release.md"], [])["ok"] is True


def test_docs_patch_builds_in_isolated_worktree():
    from partner.evolution.docs_candidate import validate_docs_patch

    path = "docs/rsi/evolution/docs-candidate-fixture.md"
    content = """---
id: rsi_evolution_docs_candidate_fixture
title: Docs candidate fixture
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, test]
schema_ref: ""
max_chars: 2000
---

# Docs candidate fixture

This is an isolated validation fixture.
"""
    diff = (f"diff --git a/{path} b/{path}\nnew file mode 100644\n"
            f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(content.splitlines())} @@\n"
            + "\n".join("+" + line for line in content.splitlines()) + "\n")
    result = validate_docs_patch(ROOT, diff, run_checks=True)
    assert result["ok"] is True, result["problems"]
    assert result["checks"]["tools/build_docs_catalog.py"]["returncode"] == 0
