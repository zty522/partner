"""G16: version/changelog/CI workflow/public-hygiene release gate."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_version_and_changelog_are_consistent():
    import partner

    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r"(?m)^version\s*=\s*\"([^\"]+)\"", text).group(1)
    assert version == partner.__version__ == "1.3.0"
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{version}]" in changelog
    assert "G16" in changelog or "release" in changelog.lower()


def test_ci_workflow_runs_suite_and_uploads_benchmark_artifact():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "scripts/ci.sh" in workflow
    assert "benchmark/.report/report.json" in workflow
    assert "actions/upload-artifact" in workflow


def test_public_trees_do_not_track_private_dirs():
    import subprocess

    proc = subprocess.run(["git", "ls-files", "docs-local", "benchmark/local"],
                          cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0
    assert [line for line in proc.stdout.splitlines() if line.strip()] == []


def test_release_docs_are_catalogued():
    from partner.governance.context_selector import load_catalog

    catalog = load_catalog(ROOT / "docs/catalog.yaml", required_ids=None)
    ids = {row["id"] for row in catalog["documents"]}
    assert "rsi_release_engineering" in ids


def test_release_check_fast_mode_passes():
    import scripts.release_check as release_check

    report = release_check.check(skip_benchmark=True)
    assert report["ok"] is True, [row for row in report["checks"] if not row["ok"]]
    names = {row["name"] for row in report["checks"]}
    assert {"version_consistency", "changelog_entry", "ci_workflow", "docs_catalog",
            "docs_check", "public_hygiene", "prepush_check", "benchmark_fast"} <= names
