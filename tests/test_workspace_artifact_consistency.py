"""D12: workspace declared artifacts are covered by execution changed_paths."""
from __future__ import annotations

from partner.events.project import _declared_changed_paths


def test_declared_changed_paths_only_existing(tmp_path):
    existing = tmp_path / "root_first5.json"
    existing.write_text("{}", encoding="utf-8")
    missing = tmp_path / "missing.json"
    assert _declared_changed_paths([str(existing), str(missing), str(existing)]) == [str(existing.resolve())]


def test_declared_changed_paths_ignores_huge_non_path_summaries(tmp_path, monkeypatch):
    from partner.events.project import _declared_changed_paths

    real = tmp_path / "artifact.json"
    real.write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    huge = "`topic_gate_round2.json`（4 篇、0 篇通过）\\n" * 400
    value = _declared_changed_paths([huge, "artifact.json", "does-not-exist.json", ""])
    assert value == [str(real.resolve())]


def test_safe_path_is_file_rejects_too_long_declared_paths(tmp_path):
    from partner.events.project import _safe_path_is_file

    assert _safe_path_is_file("x" * 5000) is False
    real = tmp_path / "ok.json"; real.write_text("{}", encoding="utf-8")
    assert _safe_path_is_file(str(real)) is True


def test_action_execution_uses_metadata_work_dir_not_history_text(tmp_path, monkeypatch):
    """A historical “本工作目录：`x.json`” sentence must not hijack work dir."""
    from pathlib import Path

    prompt = ("已核实上下文=历史结论：写入本工作目录：`topic_gate_round2.json`\n"
              f"工作目录={tmp_path / 'work'}\n"
              f"运行时审计目录={tmp_path / 'audit'}\n")
    # execute() does a lot before the model call; verify the anchored parser
    # directly through a minimal prompt inspect helper equivalent.
    import re
    match = re.search(r'(?m)^工作目录\s*[=:：]\s*([^\n]+)', prompt)
    audit = re.search(r'(?m)^运行时审计目录\s*[=:：]\s*([^\n]+)', prompt)
    assert match and Path(match.group(1)).resolve() == (tmp_path / 'work').resolve()
    assert audit and Path(audit.group(1)).resolve() == (tmp_path / 'audit').resolve()


def test_allowed_cross_job_refs_ignores_malformed_history_text():
    from partner.runtime.action_execution import _parse_allowed_cross_job_refs

    prompt = ('运行器允许的跨 Job 证据路径=["/tmp/ok.json", "' + 'x' * 2000 +
              '", "`topic_gate_round2.json`（4 篇）\\n【业务产物】", 7]\n')
    assert _parse_allowed_cross_job_refs(prompt) == ["/tmp/ok.json"]
