"""Dependency / update integrity checks (offline by default).

Nothing here performs network I/O.  The checker verifies what is already on
disk and flags what it cannot verify:

* **Release manifest** (``config/release_manifest.json`` or configured path):
  each artifact ``path`` + ``sha256`` (+ optional ``bytes``) is checked against
  the local filesystem.  Missing artifacts are reported as gaps, mismatched
  hashes as errors.  Update source URLs must be HTTPS on an allow-listed host.
  A ``signature`` field is reported but **not** cryptographically verified
  (honest gap: no signing key/verification dependency ships here).
* **Dependencies** (``requirements*.txt`` / ``pyproject.toml``): static audit
  for untrusted indexes, plaintext URLs, ``--trusted-host``, direct URLs / VCS
  / local paths, literal secrets, deny-listed packages, unpinned entries and
  (optionally) missing ``--hash=sha256:`` pins.  A lock digest is recorded so
  evidence can show exactly which manifest was audited.
* **Update sources**: explicit allow-list of hosts; HTTPS only; no credentials.

Missing manifest / requirements files are reported as gaps, not as success.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import policy as _policy
from . import sandbox as _sandbox
from . import secrets as _secrets

DEFAULT_MANIFEST_RELATIVE = "config/release_manifest.json"
DEFAULT_PROJECT_FILES: tuple[str, ...] = ("requirements.txt", "requirements.lock", "pyproject.toml")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_PYPROJECT_DEPS_RE = re.compile(r"(?ms)^\s*dependencies\s*=\s*\[(.*?)\]")
_PYPROJECT_OPTIONAL_RE = re.compile(r"(?ms)^\s*\[project\.optional-dependencies\](.*?)(?=^\s*\[|\Z)")
_QUOTED_RE = re.compile(r"[\"']([^\"']+)[\"']")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class ManifestResult:
    ok: bool
    configured: bool
    manifest_path: str = ""
    manifest_sha256: str = ""
    version: str = ""
    artifacts: int = 0
    verified: list[dict[str, Any]] = field(default_factory=list)
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    missing: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unsigned: bool = True
    update_sources: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "configured": self.configured,
            "manifest_path": self.manifest_path,
            "manifest_sha256": self.manifest_sha256,
            "version": self.version,
            "artifacts": self.artifacts,
            "verified": list(self.verified),
            "mismatches": list(self.mismatches),
            "missing": list(self.missing),
            "errors": list(self.errors),
            "gaps": list(self.gaps),
            "warnings": list(self.warnings),
            "unsigned": self.unsigned,
            "update_sources": list(self.update_sources),
        }


def _allowed_update_hosts(host: str, allowed: Iterable[str]) -> bool:
    return _sandbox._host_match(host, allowed)


def check_update_source(url: Any, *, allowed_hosts: Iterable[str] = ()) -> dict[str, Any]:
    """Validate one update/release source URL (HTTPS + allow-listed host)."""
    text = str(url if url is not None else "").strip()
    if not text:
        return {"ok": False, "rule": "update_source_empty", "reason": "update source URL is empty",
                "url": "", "host": ""}
    try:
        parsed = urllib.parse.urlparse(text)
        host = (parsed.hostname or "").lower()
    except ValueError as exc:
        return {"ok": False, "rule": "update_source_malformed", "reason": str(exc),
                "url": text, "host": ""}
    if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
        return {"ok": False, "rule": "update_source_credentials",
                "reason": "update source URL must not embed credentials", "url": text, "host": host}
    if (parsed.scheme or "").lower() != "https":
        return {"ok": False, "rule": "update_source_insecure",
                "reason": f"update source must use https, got {parsed.scheme or 'none'!r}",
                "url": text, "host": host}
    allow = [str(item) for item in (allowed_hosts or [])]
    if not allow:
        return {"ok": False, "rule": "update_source_not_allowed",
                "reason": "no update source hosts are allow-listed (fail closed)",
                "url": text, "host": host}
    if not _allowed_update_hosts(host, allow):
        return {"ok": False, "rule": "update_source_not_allowed",
                "reason": f"update source host is not allow-listed: {host or '?'}",
                "url": text, "host": host}
    return {"ok": True, "rule": "update_source_ok", "reason": "", "url": text, "host": host}


def verify_manifest(
    manifest: Mapping[str, Any] | str | Path,
    *,
    root: str | Path,
    allowed_update_hosts: Iterable[str] = (),
    require_signature: bool = False,
) -> ManifestResult:
    """Verify artifacts listed in a release manifest against ``root``."""
    root_path = Path(root).expanduser().resolve()
    result = ManifestResult(ok=False, configured=True)
    raw: Any
    if isinstance(manifest, (str, Path)):
        path = Path(manifest)
        if not path.is_absolute():
            path = root_path / path
        result.manifest_path = str(path)
        if not path.is_file():
            result.configured = False
            result.gaps.append("manifest_missing")
            result.errors.append(f"manifest not found: {path}")
            return result
        try:
            manifest_bytes = path.read_bytes()
            result.manifest_sha256 = sha256_bytes(manifest_bytes)
            raw = json.loads(manifest_bytes.decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            result.errors.append(f"manifest unreadable/invalid: {type(exc).__name__}: {exc}")
            return result
    else:
        raw = manifest
        result.manifest_sha256 = hashlib.sha256(
            json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
    if not isinstance(raw, Mapping):
        result.errors.append("manifest root must be a JSON object")
        return result
    schema = raw.get("schema", raw.get("schema_version"))
    if schema not in (1, "1"):
        result.errors.append(f"unsupported manifest schema: {schema!r}")
    version = str(raw.get("version") or "")
    result.version = version
    if not version:
        result.warnings.append("manifest has no version field")
    artifacts_raw = raw.get("artifacts")
    if not isinstance(artifacts_raw, list) or not artifacts_raw:
        result.errors.append("manifest artifacts must be a non-empty list")
        result.gaps.append("manifest_empty")
        artifacts_list: list[Any] = []
    else:
        artifacts_list = list(artifacts_raw)
    result.artifacts = len(artifacts_list)
    seen_paths: set[str] = set()
    for index, item in enumerate(artifacts_list):
        if not isinstance(item, Mapping):
            result.errors.append(f"artifact[{index}] must be an object")
            continue
        rel = str(item.get("path") or "").strip()
        expected = str(item.get("sha256") or "").strip().lower()
        if not rel:
            result.errors.append(f"artifact[{index}] has no path")
            continue
        if not _SHA256_RE.match(expected):
            result.errors.append(f"artifact {rel!r} has invalid/missing sha256")
            continue
        resolved = _sandbox.resolve_path(root_path, rel)
        if not resolved.ok:
            result.errors.append(f"artifact path rejected: {rel!r} ({resolved.reason})")
            continue
        actual_path = Path(resolved.resolved)
        key = str(actual_path)
        if key in seen_paths:
            result.errors.append(f"duplicate artifact path: {rel!r}")
            continue
        seen_paths.add(key)
        if not actual_path.is_file():
            result.missing.append({"path": rel, "sha256": expected})
            result.gaps.append(f"artifact_missing:{rel}")
            continue
        try:
            actual_bytes = actual_path.read_bytes()
        except OSError as exc:
            result.errors.append(f"artifact unreadable: {rel!r} ({type(exc).__name__})")
            continue
        actual_hash = sha256_bytes(actual_bytes)
        expected_bytes = item.get("bytes")
        size_ok = True
        if expected_bytes is not None:
            try:
                size_ok = int(expected_bytes) == len(actual_bytes)
            except (TypeError, ValueError):
                size_ok = False
        if actual_hash != expected:
            result.mismatches.append({
                "path": rel, "expected_sha256": expected, "actual_sha256": actual_hash,
                "expected_bytes": expected_bytes, "actual_bytes": len(actual_bytes),
            })
        elif not size_ok:
            result.mismatches.append({
                "path": rel, "expected_sha256": expected, "actual_sha256": actual_hash,
                "expected_bytes": expected_bytes, "actual_bytes": len(actual_bytes),
                "reason": "bytes mismatch",
            })
        else:
            result.verified.append({"path": rel, "sha256": actual_hash, "bytes": len(actual_bytes)})
    # Update sources.
    sources = raw.get("update_sources")
    if sources is not None:
        if not isinstance(sources, list):
            result.errors.append("update_sources must be a list")
        else:
            for source in sources:
                verdict = check_update_source(source, allowed_hosts=allowed_update_hosts)
                result.update_sources.append(verdict)
                if not verdict["ok"]:
                    result.errors.append(f"update source rejected: {verdict['reason']}")
    # Signature is reported, never verified here.
    signature = str(raw.get("signature") or "").strip()
    result.unsigned = not bool(signature)
    if result.unsigned:
        result.gaps.append("unsigned_manifest")
        if require_signature:
            result.errors.append("manifest signature is required but absent")
    else:
        result.gaps.append("signature_not_cryptographically_verified")
        result.warnings.append(
            "manifest carries a signature field; this offline checker records it but does not verify it")
    result.ok = bool(
        not result.errors and not result.missing and not result.mismatches
        and result.artifacts > 0 and result.verified
    )
    return result


# ---------------------------------------------------------------------------
# Requirements / pyproject
# ---------------------------------------------------------------------------


def _pyproject_dependencies(text: str) -> list[str]:
    deps: list[str] = []
    for match in _PYPROJECT_DEPS_RE.finditer(text):
        deps.extend(_QUOTED_RE.findall(match.group(1)))
    optional = _PYPROJECT_OPTIONAL_RE.search(text)
    if optional:
        for match in re.finditer(r"=\s*\[(.*?)\]", optional.group(1), re.S):
            deps.extend(_QUOTED_RE.findall(match.group(1)))
    return deps


def audit_project_file(path: str | Path, *, allowed_sources: Iterable[str] | None = None,
                       deny_packages: Iterable[str] | None = None,
                       require_hashes: bool = False) -> dict[str, Any]:
    """Audit a requirements file or ``pyproject.toml`` dependency lists."""
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "configured": False, "path": str(p), "findings": [],
                "gaps": ["dependency_file_missing"], "packages": [], "lock_hash": ""}
    text = p.read_text(encoding="utf-8", errors="replace")
    if p.name == "pyproject.toml":
        entries = _pyproject_dependencies(text)
        audit_text = "\n".join(entries)
        base = _secrets.audit_requirements(
            audit_text, allowed_sources=allowed_sources, deny_packages=deny_packages,
            require_hashes=False,  # pyproject uses version specifiers, not hashes
        )
        base["ok"] = not any(item["severity"] == "high" for item in base["findings"]
                             if item["rule"] not in {"dependency_unpinned", "dependency_missing_hash"})
        base["source"] = "pyproject"
    else:
        base = _secrets.audit_requirements(
            text, allowed_sources=allowed_sources, deny_packages=deny_packages,
            require_hashes=require_hashes,
        )
        base["source"] = "requirements"
    base["configured"] = True
    base["path"] = str(p)
    base.setdefault("gaps", [])
    return base


class IntegrityChecker:
    """Offline manifest + dependency + update-source integrity checker."""

    def __init__(self, workspace: str | Path, *, config: Mapping[str, Any] | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.config = dict(config) if config is not None else _policy.load_config(self.workspace)

    @property
    def _cfg(self) -> Mapping[str, Any]:
        return self.config.get("integrity") or {}

    def manifest_path(self) -> Path:
        raw = str(self._cfg.get("manifest") or DEFAULT_MANIFEST_RELATIVE)
        candidate = Path(raw).expanduser()
        return candidate if candidate.is_absolute() else (self.workspace / candidate)

    def verify_manifest(self) -> ManifestResult:
        path = self.manifest_path()
        if not path.is_file():
            return ManifestResult(
                ok=False, configured=False, manifest_path=str(path),
                gaps=["manifest_missing"],
                errors=[f"release manifest not found: {path}"],
            )
        return verify_manifest(
            path, root=self.workspace,
            allowed_update_hosts=self._cfg.get("update_source_hosts") or [],
            require_signature=not bool(self._cfg.get("allow_unsigned_manifest", True)),
        )

    def check_update_source(self, url: Any) -> dict[str, Any]:
        return check_update_source(url, allowed_hosts=self._cfg.get("update_source_hosts") or [])

    def audit_dependencies(self) -> dict[str, Any]:
        files = [str(item) for item in (self._cfg.get("project_files") or DEFAULT_PROJECT_FILES)]
        results: list[dict[str, Any]] = []
        gaps: list[str] = []
        for raw in files:
            path = Path(raw)
            if not path.is_absolute():
                path = self.workspace / path
            if not path.is_file():
                gaps.append(f"dependency_file_missing:{raw}")
                continue
            results.append(audit_project_file(
                path,
                allowed_sources=self._cfg.get("allowed_sources"),
                deny_packages=self._cfg.get("deny_packages"),
                require_hashes=bool(self._cfg.get("require_hashes", False)),
            ))
        findings = [item for result in results for item in (result.get("findings") or [])]
        ok = bool(results) and not any(item["severity"] == "high" for item in findings)
        return {
            "ok": ok,
            "configured": bool(results),
            "files": results,
            "findings": findings,
            "gaps": gaps,
            "packages": [pkg for result in results for pkg in (result.get("packages") or [])],
            "lock_hashes": {result["path"]: result.get("lock_hash", "") for result in results},
        }

    def status(self) -> dict[str, Any]:
        manifest = self.verify_manifest()
        dependencies = self.audit_dependencies()
        gaps: list[str] = []
        if not manifest.configured:
            gaps.append("release_manifest_missing")
        gaps.extend(manifest.gaps)
        if not dependencies.get("configured"):
            gaps.append("dependency_manifests_missing")
        gaps.extend(dependencies.get("gaps") or [])
        update_hosts = [str(item) for item in (self._cfg.get("update_source_hosts") or [])]
        if not update_hosts:
            gaps.append("update_source_hosts_not_configured")
        return {
            "manifest": manifest.to_dict(),
            "dependencies": dependencies,
            "update_source_hosts": update_hosts,
            "allowed_sources": list(self._cfg.get("allowed_sources") or []),
            "deny_packages": list(self._cfg.get("deny_packages") or []),
            "require_hashes": bool(self._cfg.get("require_hashes", False)),
            "gaps": sorted(set(gaps)),
            "network_used": False,
            "signature_verification": "not implemented (hash manifest only); recorded as gap",
        }


__all__ = [
    "DEFAULT_MANIFEST_RELATIVE",
    "DEFAULT_PROJECT_FILES",
    "IntegrityChecker",
    "ManifestResult",
    "audit_project_file",
    "check_update_source",
    "sha256_bytes",
    "sha256_file",
    "verify_manifest",
]
