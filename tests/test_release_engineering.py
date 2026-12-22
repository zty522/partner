"""G16: version/changelog/CI workflow/public-hygiene release gate."""
from __future__ import annotations

import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_version_and_changelog_are_consistent():
    import partner

    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r"(?m)^version\s*=\s*\"([^\"]+)\"", text).group(1)
    assert version == partner.__version__
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{version}]" in changelog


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


def test_release_check_fast_mode_passes(tmp_path, monkeypatch):
    import scripts.release_check as release_check

    # A clean public clone (e.g. GitHub Actions) has no ~/.partner_private_patterns.
    # The prepush gate deliberately refuses to run without a pattern list, so the
    # test supplies a hermetic dummy list instead of depending on the host file.
    # Use an unguessable nonce: the prepush scan checks every outgoing commit
    # tree, so a literal dummy value stored in this test would match its own
    # source whenever local commits are not yet pushed.
    nonce = secrets.token_hex(16)
    patterns = tmp_path / "private-patterns.txt"
    patterns.write_text(
        f"zzz-test-private-pattern-not-a-real-secret-{nonce}\n"
        f"zzz-test-private-token-not-a-real-secret-{nonce}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PARTNER_PRIVATE_PATTERNS", str(patterns))

    report = release_check.check(skip_benchmark=True)
    assert report["ok"] is True, [row for row in report["checks"] if not row["ok"]]
    names = {row["name"] for row in report["checks"]}
    assert {"version_consistency", "changelog_entry", "ci_workflow", "docs_catalog",
            "docs_check", "public_hygiene", "prepush_check", "benchmark_fast"} <= names
