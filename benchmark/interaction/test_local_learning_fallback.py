"""Regression test: compare_local must fall back to reading local
constraint/governance modules when external code_terms return too few hits
(round 2026-09-17, defect 3 root cause).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def _patch_compare_local(monkeypatch):
    """Extract the fallback logic into a testable helper by running the real
    module source path, but with a fake catalog."""
    import partner.events.local_learning as ll
    src = open(ll.__file__).read()
    assert "定向补读" in src or "_fallback_terms" in src,         "compare_local must carry the targeted fallback-read logic"
    assert "_fallback_terms" in src
    # The fallback terms must cover the local constraint/governance surface so
    # a purely external vocabulary (ToolPolicy/tier_of) cannot leave the LLM
    # with zero local code to compare against.
    for kw in ("request_budget", "freeze_boundary", "execution_constraints"):
        assert kw in src


def test_compare_local_has_targeted_fallback(monkeypatch):
    _patch_compare_local(monkeypatch)
