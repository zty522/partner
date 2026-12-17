"""Versioned suite registry for the evaluation base.

Suites are immutable per ``(suite_id, suite_version)``.  Two layers:

* **built-in** suites shipped in ``partner/eval_platform/suites/*.json``
  (tracked, code-reviewed, deterministic);
* **workspace** suites under ``<workspace>/state/eval_platform/suites/``
  registered via CLI/API at runtime.

Registering the same id+version with different content is rejected (versions
are immutable); identical re-registration is idempotent.  A newer version is
added as a new file and becomes the default for ``latest`` resolution.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from .models import (
    SuiteValidationError,
    suite_checks_digest,
    suite_digest,
    suite_version_of,
    validate_suite,
)
from .checks import known_impls

BUILTIN_DIR = Path(__file__).resolve().parent / "suites"
WORKSPACE_SUBDIR = Path("state/eval_platform/suites")


class SuiteNotFoundError(KeyError):
    pass


def _load_file(path: Path, origin: str) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    data = dict(data)
    data.setdefault("suite_version", data.get("version", 1))
    data["version"] = data["suite_version"]
    data.setdefault("config", {})
    digest = suite_digest(data)
    data["_origin"] = origin
    data["_source_path"] = str(path)
    data["_digest"] = digest
    return data


class SuiteRegistry:
    """Read/resolve/register versioned suites (built-in + workspace)."""

    def __init__(self, workspace: str | Path | None = None, *, builtin_dir: str | Path | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve() if workspace else None
        self.builtin_dir = Path(builtin_dir).expanduser().resolve() if builtin_dir else BUILTIN_DIR
        self._cache: dict[str, dict[tuple[str, int], dict[str, Any]]] = {}

    # -- loading ----------------------------------------------------------
    def _load_dir(self, directory: Path, origin: str) -> dict[tuple[str, int], dict[str, Any]]:
        key = str(directory)
        if key in self._cache:
            return self._cache[key]
        out: dict[tuple[str, int], dict[str, Any]] = {}
        if directory.is_dir():
            # Built-in suites are flat files; workspace suites live in
            # ``suites/<suite_id>/v<N>.json``.  rglob covers both.
            for path in sorted(directory.rglob("*.json")):
                if path.name.endswith(".tmp"):
                    continue
                suite = _load_file(path, origin)
                if suite is None:
                    continue
                problems = validate_suite(suite)
                if problems:
                    continue
                out[(suite["suite_id"], suite_version_of(suite))] = suite
        self._cache[key] = out
        return out

    def _builtin(self) -> dict[tuple[str, int], dict[str, Any]]:
        return self._load_dir(self.builtin_dir, "builtin")

    def _workspace(self) -> dict[tuple[str, int], dict[str, Any]]:
        if self.workspace is None:
            return {}
        return self._load_dir(self.workspace / WORKSPACE_SUBDIR, "workspace")

    def all_suites(self) -> list[dict[str, Any]]:
        merged: dict[tuple[str, int], dict[str, Any]] = dict(self._builtin())
        merged.update(self._workspace())  # workspace overrides same id+version
        rows = []
        for (suite_id, version), suite in sorted(merged.items()):
            rows.append(self._describe(suite))
        return rows

    def _describe(self, suite: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "suite_id": suite["suite_id"],
            "suite_version": suite_version_of(suite),
            "title": suite.get("title", ""),
            "description": suite.get("description", ""),
            "tags": list(suite.get("tags") or []),
            "origin": suite.get("_origin", ""),
            "digest": suite.get("_digest", suite_digest(suite)),
            "checks_digest": suite_checks_digest(suite),
            "check_count": len(suite.get("checks") or []),
            "gate": dict(suite.get("gate") or {}),
        }

    def list_suites(self, *, suite_id: str = "") -> list[dict[str, Any]]:
        rows = self.all_suites()
        if suite_id:
            rows = [row for row in rows if row["suite_id"] == suite_id]
        return rows

    def versions(self, suite_id: str) -> list[int]:
        merged = {**self._builtin(), **self._workspace()}
        return sorted(version for (sid, version) in merged if sid == suite_id)

    def get_suite(self, suite_id: str, version: int | str | None = None) -> dict[str, Any]:
        merged = {**self._builtin(), **self._workspace()}
        versions = sorted(v for (sid, v) in merged if sid == suite_id)
        if not versions:
            raise SuiteNotFoundError(f"unknown suite: {suite_id}")
        if version in (None, "", "latest"):
            chosen = versions[-1]
        else:
            try:
                chosen = int(version)
            except (TypeError, ValueError):
                raise SuiteNotFoundError(f"invalid suite version: {version!r}") from None
            if chosen not in versions:
                raise SuiteNotFoundError(
                    f"suite {suite_id} has no version {chosen}; available: {versions}"
                )
        suite = dict(merged[(suite_id, chosen)])
        suite["_versions"] = versions
        return suite

    # -- registration -----------------------------------------------------
    def register_suite(self, suite: Mapping[str, Any], *, overwrite: bool = False) -> dict[str, Any]:
        """Persist a suite into the workspace registry (immutable per version)."""
        if self.workspace is None:
            raise SuiteValidationError("workspace is required to register suites")
        data = dict(suite)
        data.setdefault("suite_version", data.get("version", 1))
        data["version"] = data["suite_version"]
        data.pop("_origin", None)
        data.pop("_source_path", None)
        data.pop("_digest", None)
        problems = validate_suite(data)
        if not problems:
            for check in data["checks"]:
                impl = check.get("impl")
                if impl not in known_impls():
                    problems.append(f"check {check.get('check_id')}: unknown impl {impl!r}")
        if problems:
            raise SuiteValidationError("; ".join(problems))
        suite_id = data["suite_id"]
        version = suite_version_of(data)
        directory = self.workspace / WORKSPACE_SUBDIR / suite_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"v{version}.json"
        digest = suite_digest(data)
        if path.is_file() and not overwrite:
            existing = _load_file(path, "workspace")
            if existing is not None:
                if existing.get("_digest") == digest:
                    return {**self._describe(existing), "registered": False, "path": str(path)}
                raise SuiteValidationError(
                    f"suite {suite_id} v{version} already exists with different content; "
                    "bump suite_version instead of mutating a released version"
                )
        payload = dict(data)
        payload["registered_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
        # invalidate cache for the workspace dir
        self._cache.pop(str(self.workspace / WORKSPACE_SUBDIR), None)
        stored = _load_file(path, "workspace")
        if stored is None:
            raise SuiteValidationError("registered suite could not be reloaded")
        return {**self._describe(stored), "registered": True, "path": str(path)}


def diff_suite_versions(
    old: Mapping[str, Any], new: Mapping[str, Any]
) -> dict[str, Any]:
    """Structural diff between two suite versions (checks added/removed/changed)."""
    def index(suite: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for check in suite.get("checks") or []:
            out[str(check.get("check_id"))] = {
                "impl": check.get("impl"),
                "kind": check.get("kind", "deterministic"),
                "params": check.get("params", {}),
                "severity": check.get("severity", "error"),
                "weight": check.get("weight", 1.0),
                "description": check.get("description", ""),
            }
        return out

    a, b = index(old), index(new)
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    changed: list[dict[str, Any]] = []
    for cid in sorted(set(a) & set(b)):
        diffs = [key for key in ("impl", "kind", "params", "severity", "weight")
                 if a[cid].get(key) != b[cid].get(key)]
        if diffs:
            changed.append({"check_id": cid, "fields": diffs})
    return {
        "suite_id": new.get("suite_id") or old.get("suite_id"),
        "from_version": suite_version_of(old),
        "to_version": suite_version_of(new),
        "from_digest": suite_digest(old),
        "to_digest": suite_digest(new),
        "checks_added": added,
        "checks_removed": removed,
        "checks_changed": changed,
        "changed": bool(added or removed or changed),
    }


__all__ = [
    "BUILTIN_DIR",
    "SuiteNotFoundError",
    "SuiteRegistry",
    "WORKSPACE_SUBDIR",
    "diff_suite_versions",
]
