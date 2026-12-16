"""Equivalence proof: deduplicated prepush blob scan vs the original per-commit
`git grep -I -F -f PAT <commit>` loop (same commits, same hit lines, same count).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/security/prepush_scan.py"
TOKEN = "SECRET_TOKEN_ABC_987"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _repo(tmp_path: Path) -> tuple[Path, list[str]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    (repo / "notes.txt").write_text(f"hello\n{TOKEN}\n", encoding="utf-8")
    (repo / "blob.bin").write_bytes(b"\x00\x01" + TOKEN.encode() + b"\x00")  # binary: -I skips it
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "c1 token in notes")
    (repo / "notes.txt").write_text("hello\nclean now\n", encoding="utf-8")
    (repo / "clean.txt").write_text("nothing private\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "c2 removed token")
    revs = _git(repo, "rev-list", "HEAD").stdout.decode().split()
    return repo, revs


def _old_loop(repo: Path, pat: Path, revs: list[str]) -> tuple[int, str, str]:
    out: list[str] = []
    err: list[str] = []
    hits = 0
    for c in revs:
        listed = _git(repo, "grep", "-l", "-I", "-F", "-f", str(pat), c, "--", ".")
        if listed.stdout.strip():
            out.append(_git(repo, "grep", "-n", "-I", "-F", "-f", str(pat), c, "--", ".").stdout.decode())
            hits += 1
    if hits:
        err.append(f"prepush_check: FAILED: private patterns in {hits} outgoing commit tree(s)\n")
        return 1, "".join(out), "".join(err)
    return 0, "", ""


def _new(repo: Path, pat: Path, revs: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run([sys.executable, str(HELPER), str(pat), *revs], cwd=str(repo),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return proc.returncode, proc.stdout.decode(), proc.stderr.decode()


def test_hits_identical_to_original_loop(tmp_path):
    repo, revs = _repo(tmp_path)
    pat = tmp_path / "patterns.txt"
    pat.write_text(TOKEN + "\n", encoding="utf-8")
    old_rc, old_out, old_err = _old_loop(repo, pat, revs)
    new_rc, new_out, new_err = _new(repo, pat, revs)
    assert old_rc == new_rc == 1
    assert old_out.strip() and old_out == new_out  # exact same `commit:path:line:` hit lines
    assert old_err == new_err  # same "N outgoing commit tree(s)" count/message
    assert "in 1 outgoing commit tree(s)" in new_err  # binary blob was skipped by both
    assert TOKEN in new_out and "notes.txt" in new_out


def test_clean_scan_is_silent_and_exit_zero(tmp_path):
    repo, revs = _repo(tmp_path)
    pat = tmp_path / "patterns.txt"
    pat.write_text("ZZZ_NOT_IN_ANY_FILE_12345\n", encoding="utf-8")
    old_rc, old_out, old_err = _old_loop(repo, pat, revs)
    new_rc, new_out, new_err = _new(repo, pat, revs)
    assert old_rc == new_rc == 0
    assert old_out == new_out == ""
    assert old_err == new_err == ""


def test_fallback_loop_used_when_python3_helper_unavailable(tmp_path):
    """prepush_check.sh falls back to the original loop if the helper cannot run."""
    repo, _revs = _repo(tmp_path)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake = fake_bin / "python3"
    fake.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    fake.chmod(0o755)
    pat = tmp_path / "patterns.txt"
    pat.write_text(TOKEN + "\n", encoding="utf-8")
    env = dict(os.environ, PARTNER_PRIVATE_PATTERNS=str(pat), PATH=f"{fake_bin}:{os.environ.get('PATH','')}", HOME=str(tmp_path))
    proc = subprocess.run(["bash", str(ROOT / "scripts/security/prepush_check.sh")], cwd=str(repo),
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.returncode == 1
    assert b"FAILED: private patterns in 1 outgoing commit tree(s)" in proc.stderr
