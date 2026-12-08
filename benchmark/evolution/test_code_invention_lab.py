import json
from pathlib import Path

import pytest

import partner.evolution.code_invention_lab as module


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    target = repo / "partner/v2/example.py"
    target.parent.mkdir(parents=True)
    (repo / "partner/__init__.py").write_text("", encoding="utf-8")
    (repo / "partner/v2/__init__.py").write_text("", encoding="utf-8")
    target.write_text("def value():\n    return 1\n", encoding="utf-8")
    tests = repo / "benchmark"
    tests.mkdir()
    (tests / "test_reproducer.py").write_text(
        "from partner.v2.example import value\n\ndef test_value(): assert value() == 2\n",
        encoding="utf-8")
    (tests / "test_hidden.py").write_text(
        "from partner.v2.example import value\n\ndef test_type(): assert isinstance(value(), int)\n",
        encoding="utf-8")
    return repo


def test_generic_lab_rejects_governance_and_test_targets(tmp_path):
    repo = _repo(tmp_path)
    with pytest.raises(ValueError, match="target_denied|target_not_allowlisted"):
        module._targets(repo, ["benchmark/test_reproducer.py"])
    with pytest.raises(ValueError, match="target_denied|target_not_allowlisted"):
        module._targets(repo, ["partner/governance/experience_policy.py"])


def test_generic_lab_requires_real_failing_baseline_and_validates_in_shadow(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    patch = """--- a/partner/v2/example.py
+++ b/partner/v2/example.py
@@ -1,2 +1,2 @@
 def value():
-    return 1
+    return 2
"""
    responses = iter([
        json.dumps({"unified_diff": patch, "causal_hypothesis": "wrong constant",
                    "counterexample": "non-integer", "risk": "low"}),
        json.dumps({"causal_isolation": "pass", "recommendation": "promote",
                    "missing_tests": [], "rollback_trigger": "regression"}),
    ])
    monkeypatch.setattr(module, "chat", lambda *_args, **_kwargs: next(responses))
    result = module.run_shadow_code_invention(
        tmp_path / "workspace", repo,
        issue={"summary": "value is wrong"},
        target_files=["partner/v2/example.py"],
        reproducer_tests=["benchmark/test_reproducer.py"],
        hidden_tests=["benchmark/test_hidden.py"],
    )
    assert result["ok"] is True
    assert result["decision"] == "validated_shadow"
    assert result["production_effective"] is False
    assert len(result["evolution_event_ids"]) == 3
    assert (repo / "partner/v2/example.py").read_text(encoding="utf-8").endswith("return 1\n")


def test_test_contract_accepts_safe_pytest_node_ids(tmp_path):
    repo = _repo(tmp_path)
    node = "benchmark/test_reproducer.py::test_value"
    assert module._tests(repo, [node]) == [node]


def test_test_contract_rejects_node_id_shell_material(tmp_path):
    repo = _repo(tmp_path)
    with pytest.raises(ValueError, match="test_not_preexisting"):
        module._tests(repo, ["benchmark/test_reproducer.py::test_value;touch_bad"])


def test_generic_lab_repairs_invalid_diff_format_without_hidden_test_leak(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    valid_patch = """--- a/partner/v2/example.py
+++ b/partner/v2/example.py
@@ -1,2 +1,2 @@
 def value():
-    return 1
+    return 2
"""
    prompts = []
    responses = iter([
        json.dumps({"unified_diff": "not a diff", "causal_hypothesis": "constant"}),
        json.dumps({"unified_diff": valid_patch, "causal_hypothesis": "constant",
                    "counterexample": "type drift", "risk": "low"}),
        json.dumps({"causal_isolation": "pass", "recommendation": "promote",
                    "missing_tests": [], "rollback_trigger": "regression"}),
    ])
    def chat(prompt, **_kwargs):
        prompts.append(prompt)
        return next(responses)
    monkeypatch.setattr(module, "chat", chat)
    result = module.run_shadow_code_invention(
        tmp_path / "workspace", repo, issue={"summary": "value is wrong"},
        target_files=["partner/v2/example.py"],
        reproducer_tests=["benchmark/test_reproducer.py::test_value"],
        hidden_tests=["benchmark/test_hidden.py::test_type"],
    )
    assert result["decision"] == "validated_shadow"
    assert result["proposal_model_calls"] == 2
    assert all("test_type" not in prompt and "isinstance" not in prompt for prompt in prompts[:2])


def test_exact_hunk_fallback_requires_one_unique_old_sequence(tmp_path):
    repo = _repo(tmp_path)
    patch = """--- a/partner/v2/example.py
+++ b/partner/v2/example.py
@@ -99,2 +99,2 @@
 def value():
-    return 1
+    return 2
"""
    ok, status = module._apply_exact_unified_diff(
        repo, patch, ["partner/v2/example.py"])
    assert ok is True and status == "exact_unique_hunks_applied"
    assert (repo / "partner/v2/example.py").read_text(encoding="utf-8").endswith("return 2\n")
    ok_again, status_again = module._apply_exact_unified_diff(
        repo, patch, ["partner/v2/example.py"])
    assert ok_again is False and status_again == "old_hunk_match_count:0"
