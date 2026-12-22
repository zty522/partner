"""Deterministic verifier for RSI candidates.

The verifier copies the target workspace into an isolated temporary tree, runs
the same command list against the untouched baseline and the candidate copy,
and writes a content-addressed evidence bundle.  The live tree is never
modified.  There is no network access in this module and commands run with a
sanitized environment and an executable allowlist (python/pytest).

Pass rule (deterministic):
  * every candidate command exits 0 and does not time out, and
  * no command that passed on the baseline fails on the candidate (no regression).
A candidate command failure/timeout is a ``rejected`` result; missing checks or
other incomplete evidence is ``inconclusive``.  A candidate may not modify test
files, ``conftest.py`` files or pytest configuration used by a supplied check:
that overlap is rejected before any check runs.  The evidence hash is bound to
the candidate content hash so a later human approval can be tied to both.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from partner.evolution.rsi_candidate import (
    RsiCandidate, apply_change_text, assert_candidate_integrity,
    candidate_dir, immutable_violations, normalize_target, sha256_file,
)

VERIFIER_VERSION = "rsi-verifier-v1"
DEFAULT_CHECK_TIMEOUT = 60
CHECK_INTEGRITY_RULE = (
    "verification checks are not self-graded: a candidate may not modify test "
    "files, conftest.py files or pytest configuration used by a check command"
)
ALLOWED_EXECUTABLES = ("python", "python.exe", "python3", "python3.exe", "pytest", "pytest.exe")
_COPY_IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "node_modules", ".venv", "venv", "*.pyc",
)


class EvidenceIntegrityError(ValueError):
    """A stored evidence bundle no longer matches its own evidence hash."""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


def evidence_path(workspace: str | Path, candidate_id: str, candidate_hash: str) -> Path:
    """Evidence file name is keyed by candidate content hash."""

    return candidate_dir(workspace, candidate_id) / f"evidence-{str(candidate_hash)[:16]}.json"


def evidence_hash(evidence: Mapping[str, Any]) -> str:
    body = {key: value for key, value in evidence.items() if key != "evidence_hash"}
    return _sha256_text(_canonical(body))


def load_evidence(path: str | Path) -> dict[str, Any]:
    """Read an evidence bundle and refuse it if its hash does not match."""

    target = Path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvidenceIntegrityError(f"evidence unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise EvidenceIntegrityError("evidence must be a JSON object")
    declared = str(data.get("evidence_hash") or "")
    computed = evidence_hash(data)
    if not declared or declared != computed:
        raise EvidenceIntegrityError(
            f"evidence hash mismatch (declared {declared[:12]}, computed {computed[:12]})")
    return data


def normalize_checks(checks: Iterable[Any] | None,
                     default_timeout: int = DEFAULT_CHECK_TIMEOUT) -> list[dict[str, Any]]:
    """Normalize ``command list`` input to [{name, argv, timeout}]."""

    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(checks or []):
        if isinstance(item, Mapping):
            argv = item.get("argv", item.get("command"))
            name = str(item.get("name") or f"check-{index + 1}")
            timeout = item.get("timeout", default_timeout)
        else:
            argv = item
            name = f"check-{index + 1}"
            timeout = default_timeout
        if not isinstance(argv, (list, tuple)) or not argv:
            raise ValueError(f"check {name!r} must provide a non-empty argv list")
        argv = [str(part) for part in argv]
        try:
            timeout_seconds = int(timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"check {name!r} timeout must be an integer") from exc
        if timeout_seconds < 1:
            raise ValueError(f"check {name!r} timeout must be >= 1 second")
        normalized.append({"name": name, "argv": argv, "timeout": timeout_seconds})
    return normalized


def _program_allowed(argv: Sequence[str], allowed: Sequence[str]) -> bool:
    name = Path(str(argv[0])).name.lower()
    return name in {str(item).lower() for item in allowed}


def _environment(temp_root: Path) -> dict[str, str]:
    """A small, secret-free environment for verification commands."""

    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "TMPDIR": tempfile.gettempdir(),
        "PYTHONPATH": str(temp_root),
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "PARTNER_RSI_OFFLINE": "1",
    }
    for key in ("SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def _run(argv: Sequence[str], *, cwd: Path, timeout: int) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            list(argv), cwd=str(cwd), env=_environment(cwd), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout, check=False, shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        err = exc.stderr or b""
        return {
            "exit_code": None, "timed_out": True, "error": "timeout",
            "stdout_sha256": hashlib.sha256(out).hexdigest(),
            "stderr_sha256": hashlib.sha256(err).hexdigest(),
            "stdout_bytes": len(out), "stderr_bytes": len(err),
        }
    except OSError as exc:
        return {
            "exit_code": None, "timed_out": False, "error": f"{type(exc).__name__}: {exc}",
            "stdout_sha256": hashlib.sha256(b"").hexdigest(),
            "stderr_sha256": hashlib.sha256(b"").hexdigest(),
            "stdout_bytes": 0, "stderr_bytes": 0,
        }
    return {
        "exit_code": int(proc.returncode), "timed_out": False,
        "stdout_sha256": hashlib.sha256(proc.stdout or b"").hexdigest(),
        "stderr_sha256": hashlib.sha256(proc.stderr or b"").hexdigest(),
        "stdout_bytes": len(proc.stdout or b""), "stderr_bytes": len(proc.stderr or b""),
    }


def _is_pytest_invocation(argv: Sequence[str]) -> bool:
    program = Path(str(argv[0])).name.lower()
    if program in {"pytest", "pytest.exe"}:
        return True
    if program in {"python", "python.exe", "python3", "python3.exe"}:
        return len(argv) >= 3 and str(argv[1]) == "-m" and Path(str(argv[2])).name.lower() == "pytest"
    return False


def _looks_like_test_file(path: str) -> bool:
    """Whether a repo-relative path is a test file, fixture or test helper."""

    parts = path.split("/")
    name = parts[-1]
    if name in {"conftest.py", "test.py"}:
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith("_test.py"):
        return True
    return any(part in {"test", "tests"} for part in parts[:-1])


def _argv_path(token: str, root: Path) -> str:
    """Return a repo-relative path for an argv token that names an existing path."""

    text = str(token or "").strip().strip("\"'")
    if not text or text.startswith("-") or "://" in text:
        return ""
    if "::" in text:
        text = text.split("::", 1)[0]
    try:
        relative = normalize_target(text)
    except ValueError:
        return ""
    target = root / relative
    if target.is_file() or target.is_dir():
        return relative
    return ""


def check_integrity_paths(checks: Iterable[Mapping[str, Any]], root: Path) -> list[str]:
    """Paths a verification check relies on; a candidate may not modify them.

    The frozen set is derived from the check argv, not from all of ``tests/``:
    explicit test file args, recursive test directories, the ``conftest.py``
    chain for pytest checks, and pytest configuration files.  Source files named
    by a check are not frozen.
    """

    frozen: set[str] = set()
    for check in checks:
        argv = [str(part) for part in check.get("argv") or []]
        if not argv:
            continue
        pytest = _is_pytest_invocation(argv)
        explicit: list[str] = []
        for token in argv[1:]:
            relative = _argv_path(token, root)
            if relative and relative not in explicit:
                explicit.append(relative)
        if pytest and not explicit:
            explicit.append(".")
        for relative in explicit:
            target = root / relative
            if target.is_dir():
                for child in target.rglob("*.py"):
                    child_relative = child.relative_to(root).as_posix()
                    if _looks_like_test_file(child_relative):
                        frozen.add(child_relative)
            elif _looks_like_test_file(relative):
                frozen.add(relative)
        if pytest:
            for relative in explicit:
                target = root / relative
                current = Path(relative if target.is_dir() else Path(relative).parent)
                while True:
                    frozen.add((current / "conftest.py").as_posix())
                    if current == Path("."):
                        break
                    current = current.parent
            for name in ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"):
                frozen.add(name)
    return sorted(frozen)


def _ok(result: Mapping[str, Any] | None) -> bool:
    return bool(result) and result.get("exit_code") == 0 and not result.get("timed_out")


def _target_hashes(root: Path, paths: Iterable[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in paths:
        target = root / path
        out[path] = sha256_file(target) if target.is_file() else ""
    return out


def _apply_to_copy(candidate: RsiCandidate, copy_root: Path) -> None:
    for change in candidate.changes:
        target = (copy_root / change.path).resolve()
        if copy_root.resolve() not in target.parents:
            raise ValueError(f"candidate target escapes isolated copy: {change.path}")
        current = target.read_text(encoding="utf-8") if target.is_file() else None
        new_text = apply_change_text(change, current)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(new_text, encoding="utf-8")


def _finish(evidence: dict[str, Any], *, workspace: Path, candidate: RsiCandidate,
            save: bool) -> dict[str, Any]:
    body = dict(evidence)
    digest = evidence_hash(body)
    body["evidence_hash"] = digest
    path = evidence_path(workspace, candidate.candidate_id, candidate.content_hash)
    if save:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    return {
        "status": body["status"], "passed": bool(body["passed"]), "reason": body["reason"],
        "evidence": body, "evidence_hash": digest,
        "evidence_path": str(path) if save else "",
    }


def verify_candidate(candidate: RsiCandidate, *, workspace: str | Path,
                     source_root: str | Path, checks: Iterable[Any] | None = (),
                     timeout: int = DEFAULT_CHECK_TIMEOUT,
                     artifact_paths: Iterable[str] = (),
                     allowed_executables: Sequence[str] = ALLOWED_EXECUTABLES,
                     save: bool = True) -> dict[str, Any]:
    """Run a deterministic before/after verification and write evidence.

    ``source_root`` is never modified: baseline and candidate are separate
    temporary copies.  Returns a result dict with ``status`` in
    ``verified | rejected | inconclusive`` and the evidence bundle.
    """

    assert_candidate_integrity(candidate)
    ws = Path(workspace).expanduser().resolve()
    root = Path(source_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"source_root is not a directory: {source_root}")
    normalized = normalize_checks(checks, timeout)
    artifacts = []
    for value in artifact_paths or []:
        path = str(value).strip().replace("\\", "/").lstrip("./")
        if path and path not in artifacts:
            artifacts.append(path)

    evidence: dict[str, Any] = {
        "schema_version": 1,
        "kind": "rsi_verification_evidence",
        "verifier": VERIFIER_VERSION,
        "candidate_id": candidate.candidate_id,
        "candidate_hash": candidate.content_hash,
        "base_revision": candidate.base_revision,
        "base_hashes": candidate.base_hash_map,
        "checks": normalized,
        "results": [],
        "before_hashes": {},
        "after_hashes": {},
        "artifacts": {"before": {}, "after": {}},
        "status": "inconclusive",
        "passed": False,
        "reason": "",
        "created_at": _now(),
        "isolation": "temporary copy of source_root; live tree untouched",
        "network": "verifier makes no network calls; commands are expected to be offline",
        "test_integrity": {
            "rule": CHECK_INTEGRITY_RULE,
            "frozen_paths": [],
            "blocked_targets": [],
            "ok": None,
        },
    }

    violations = immutable_violations(candidate.targets)
    if not candidate.immutable_core_ok or violations:
        evidence.update({
            "status": "rejected", "passed": False,
            "reason": "immutable core rejected: " + (", ".join(violations) or "flag set"),
        })
        return _finish(evidence, workspace=ws, candidate=candidate, save=save)

    if not normalized:
        evidence.update({
            "status": "inconclusive", "passed": False,
            "reason": "no verification commands were supplied; evidence is incomplete",
        })
        return _finish(evidence, workspace=ws, candidate=candidate, save=save)

    disallowed = [check["name"] for check in normalized
                  if not _program_allowed(check["argv"], allowed_executables)]
    if disallowed:
        evidence.update({
            "status": "rejected", "passed": False,
            "reason": "verification command not allowed by executable allowlist: "
                      + ", ".join(disallowed),
        })
        return _finish(evidence, workspace=ws, candidate=candidate, save=save)

    try:
        with tempfile.TemporaryDirectory(prefix="partner-rsi-verify-") as tmp:
            base = Path(tmp) / "baseline"
            work = Path(tmp) / "candidate"
            shutil.copytree(root, base, ignore=_COPY_IGNORE)
            shutil.copytree(root, work, ignore=_COPY_IGNORE)
            base_hashes = _target_hashes(base, candidate.targets)
            stale = [path for path, digest in candidate.base_hash_map.items()
                     if base_hashes.get(path, "") != digest]
            if stale:
                evidence.update({
                    "status": "rejected", "passed": False,
                    "before_hashes": base_hashes,
                    "reason": "stale candidate: base hash mismatch for " + ", ".join(stale),
                })
                return _finish(evidence, workspace=ws, candidate=candidate, save=save)
            frozen = check_integrity_paths(normalized, base)
            blocked = sorted(set(candidate.targets).intersection(frozen))
            evidence["test_integrity"] = {
                "rule": CHECK_INTEGRITY_RULE,
                "frozen_paths": frozen,
                "blocked_targets": blocked,
                "ok": not blocked,
            }
            if blocked:
                evidence.update({
                    "status": "rejected", "passed": False,
                    "before_hashes": base_hashes,
                    "reason": "candidate modifies verification check test/config paths: "
                              + ", ".join(blocked),
                })
                return _finish(evidence, workspace=ws, candidate=candidate, save=save)
            _apply_to_copy(candidate, work)

            before_results = [_run(check["argv"], cwd=base, timeout=check["timeout"])
                              for check in normalized]
            before_artifacts = _target_hashes(base, artifacts)
            after_results = [_run(check["argv"], cwd=work, timeout=check["timeout"])
                             for check in normalized]
            after_artifacts = _target_hashes(work, artifacts)

            results = []
            for check, before, after in zip(normalized, before_results, after_results):
                results.append({**check, "before": before, "after": after})
            failed_after = [row["name"] for row in results if not _ok(row["after"])]
            regressions = [row["name"] for row in results
                           if _ok(row["before"]) and not _ok(row["after"])]
            if not failed_after:
                status, reason = (
                    "verified", "all verification commands passed; "
                    "no baseline-passing check regressed")
            elif regressions:
                status, reason = (
                    "rejected", "candidate regressed baseline-passing checks: "
                    + ", ".join(regressions))
            else:
                status, reason = (
                    "rejected", "candidate verification command failed: "
                    + ", ".join(failed_after))
            evidence.update({
                "results": results,
                "before_hashes": base_hashes,
                "after_hashes": _target_hashes(work, candidate.targets),
                "artifacts": {"before": before_artifacts, "after": after_artifacts},
                "status": status,
                "passed": status == "verified",
                "reason": reason,
            })
            return _finish(evidence, workspace=ws, candidate=candidate, save=save)
    except (OSError, ValueError) as exc:
        evidence.update({
            "status": "rejected", "passed": False,
            "reason": f"verification could not complete: {type(exc).__name__}: {exc}",
        })
        return _finish(evidence, workspace=ws, candidate=candidate, save=save)


__all__ = [
    "VERIFIER_VERSION", "DEFAULT_CHECK_TIMEOUT", "ALLOWED_EXECUTABLES",
    "EvidenceIntegrityError", "evidence_path", "evidence_hash", "load_evidence",
    "normalize_checks", "verify_candidate", "check_integrity_paths", "CHECK_INTEGRITY_RULE",
]
