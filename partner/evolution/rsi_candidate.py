"""Immutable RSI candidate record for the minimal self-improvement prototype.

A candidate is a *proposal*: a small, content-addressed code/config change with
the metadata a promotion gate needs (hypothesis, evidence refs, author, base
revision, risk, immutable-core check).  Nothing here applies a change; the
deterministic verifier (``rsi_verify``) and the human/promotion gate
(``rsi_gate``) live in separate modules.

The candidate hash covers every field, so a human approval or a verification
evidence bundle can be bound to one exact candidate.  The immutable-core list
is explicit and mirrors the categories in ``scripts/protected_files.json``;
candidates that touch gate/ledger/CI/safety code are rejected before any
verification command runs.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

CANDIDATE_SCHEMA_VERSION = 1
VALID_KINDS = ("code_patch", "config_patch", "bundle")
VALID_RISKS = ("low", "medium", "high")

# Paths a candidate may never touch, even with a human approval.  These mirror
# the gate/ledger/CI/safety/approval categories of scripts/protected_files.json
# plus the RSI prototype's own gate code: self-modification of the judge would
# make every other guardrail meaningless.
IMMUTABLE_CORE_PATTERNS = (
    # gate code and schema (protected_files: gate_code_and_schema)
    "partner/components/evidence_gate/**",
    "partner/events/evidence_gate.py",
    "partner/evolution/ledger.py",
    "partner/evolution/outcome_gate.py",
    "partner/evolution/review_policy.py",
    "partner/evolution/feature_acceptance.py",
    "partner/events/improvement/autonomous_evolution.py",
    "partner/events/improvement/self_evolution.py",
    "partner/boot/composer.py",
    # evaluation scripts (protected_files: evaluation_scripts)
    "scripts/**",
    "benchmark/runners/**",
    # approval / safety / audit code (protected_files: cua_audit_approval)
    "partner/cua/**",
    "partner/evolution/approval.py",
    "partner/tools/approval.py",
    "partner/web/approvals.py",
    "partner/web/cua_api.py",
    "scripts/cua_bridge.py",
    "partner/presentation/claim_audit.py",
    "partner/governance/episode_trace.py",
    "partner/governance/evolution_events.py",
    # the RSI gate itself and its tests
    "partner/evolution/rsi_*.py",
    "tests/test_evolution_rsi*.py",
    # secrets (protected_files: secrets)
    "config/api*.json",
    "**/api.json",
    "**/.env",
    "**/.env.*",
    "**/*.pem",
    "**/*.key",
    "**/credentials*",
    "**/*secret*",
)

# Protected files that are *not* immutable core: a candidate may touch them
# only when a separate human protected-file review record is bound to the same
# candidate and evidence hashes.  Mirrors protected_files.json categories
# interaction_protocol (rules/protocol/review surfaces).
PROTECTED_REVIEW_PATTERNS = (
    "rules/**",
    "partner/protocol/**",
    "partner/evolution/review_*.py",
    "partner/evolution/user_signals.py",
    "partner/web/review_api.py",
    "partner/web/review_static.html",
    "partner/web/improve_api.py",
    "partner/web/improve_static.html",
    "partner/web/system_static.html",
    "partner/events/review.py",
    "partner/components/review/**",
)

_CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")


class ImmutableCoreError(ValueError):
    """A candidate targets the immutable core and is refused."""


class CandidateIntegrityError(ValueError):
    """A stored/constructed candidate does not match its content hash."""


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Compile a glob with ``**`` (any depth), ``*`` (one segment), ``?``."""

    out: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if pattern[index:index + 3] == "**/":
                out.append("(?:.*/)?")
                index += 3
                continue
            if pattern[index:index + 2] == "**":
                out.append(".*")
                index += 2
                continue
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
            index += 1
            continue
        out.append(re.escape(char))
        index += 1
    return re.compile("^" + "".join(out) + "$")


@lru_cache(maxsize=256)
def _compiled(pattern: str) -> re.Pattern[str]:
    return _glob_regex(pattern)


def _matches(path: str, patterns: Sequence[str]) -> bool:
    return any(_compiled(pattern).match(path) for pattern in patterns)


def normalize_target(path: str) -> str:
    """Validate and normalize a workspace-relative target path."""

    raw = str(path or "").strip().replace("\\", "/")
    if not raw:
        raise ValueError("candidate target path is empty")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"candidate target path must be relative: {path!r}")
    parts = [part for part in raw.split("/") if part not in {"", "."}]
    if any(part == ".." for part in parts):
        raise ValueError(f"candidate target path may not escape the workspace: {path!r}")
    if not parts:
        raise ValueError(f"candidate target path is empty: {path!r}")
    return "/".join(parts)


def immutable_violations(paths: Iterable[str]) -> list[str]:
    """Return the targets that hit the immutable core (sorted, unique)."""

    out: list[str] = []
    for value in paths:
        path = normalize_target(value)
        if _matches(path, IMMUTABLE_CORE_PATTERNS) and path not in out:
            out.append(path)
    return sorted(out)


def protected_review_paths(paths: Iterable[str]) -> list[str]:
    """Return targets that need a separate protected-file review record."""

    out: list[str] = []
    for value in paths:
        path = normalize_target(value)
        if _matches(path, PROTECTED_REVIEW_PATTERNS) and path not in out:
            out.append(path)
    return sorted(out)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def apply_unified_diff(current: str, diff: str, target: str) -> str:
    """Apply a simple unified diff to one file.

    Hunks must contain enough context to match exactly one location in the
    file (line-number drift is tolerated).  This deliberately refuses fuzz:
    ambiguous or partial matches raise ``ValueError`` instead of guessing.
    """

    target = normalize_target(target)
    hunks: list[tuple[list[str], list[str]]] = []
    current_header = ""
    old: list[str] | None = None
    new: list[str] | None = None
    for line in str(diff or "").splitlines():
        if line.startswith("--- "):
            old = new = None
            continue
        if line.startswith("+++ "):
            current_header = line[4:].strip()
            if current_header.startswith("b/"):
                current_header = current_header[2:]
            old = new = None
            continue
        if line.startswith("@@"):
            if normalize_target(current_header) != target:
                raise ValueError(f"diff hunk targets {current_header!r}, expected {target!r}")
            old, new = [], []
            hunks.append((old, new))
            continue
        if old is None or new is None:
            continue
        if line.startswith("\\ No newline"):
            continue
        if not line or line[0] not in {" ", "+", "-"}:
            raise ValueError(f"unsupported diff line: {line[:40]!r}")
        content = line[1:]
        if line[0] in {" ", "-"}:
            old.append(content)
        if line[0] in {" ", "+"}:
            new.append(content)
    if not hunks:
        raise ValueError("diff contains no hunks")
    lines = current.splitlines()
    for old_lines, new_lines in hunks:
        if not old_lines:
            raise ValueError("diff hunks must replace existing content")
        matches = [index for index in range(len(lines) - len(old_lines) + 1)
                   if lines[index:index + len(old_lines)] == old_lines]
        if len(matches) != 1:
            raise ValueError("diff hunk does not match exactly one location")
        index = matches[0]
        lines[index:index + len(old_lines)] = new_lines
    result = "\n".join(lines)
    if current.endswith("\n"):
        result += "\n"
    return result


def apply_change_text(change: "RsiChange", current: str | None) -> str:
    """Return the new text for one change against the current content."""

    if change.content is not None:
        return change.content
    if current is None:
        raise ValueError(f"diff change for {change.path} has no base file")
    return apply_unified_diff(current, str(change.diff or ""), change.path)


class RsiChange:
    """One path -> replacement content or unified diff (frozen, validated)."""

    __slots__ = ("path", "content", "diff")

    def __init__(self, path: str, content: str | None = None, diff: str | None = None):
        normalized = normalize_target(path)
        if (content is None) == (diff is None):
            raise ValueError(f"change for {normalized} needs exactly one of content or diff")
        if content is not None and not isinstance(content, str):
            raise ValueError(f"content for {normalized} must be text")
        if diff is not None and not isinstance(diff, str):
            raise ValueError(f"diff for {normalized} must be text")
        object.__setattr__(self, "path", normalized)
        object.__setattr__(self, "content", content)
        object.__setattr__(self, "diff", diff)

    def __setattr__(self, name: str, value: Any) -> None:  # pragma: no cover - frozen
        raise AttributeError("RsiChange is immutable")

    def __delattr__(self, name: str) -> None:  # pragma: no cover - frozen
        raise AttributeError("RsiChange is immutable")

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "content": self.content, "diff": self.diff}

    def __eq__(self, other: object) -> bool:
        return isinstance(other, RsiChange) and self.to_dict() == other.to_dict()

    def __repr__(self) -> str:
        kind = "content" if self.content is not None else "diff"
        return f"RsiChange(path={self.path!r}, {kind})"


class RsiCandidate:
    """Frozen proposal record.  Use ``build_candidate`` to construct one."""

    __slots__ = (
        "candidate_id", "kind", "changes", "hypothesis", "evidence_refs",
        "author", "created_at", "base_revision", "base_hashes", "risk",
        "immutable_core_ok", "content_hash",
    )

    def __init__(self, **values: Any):
        for name in self.__slots__:
            object.__setattr__(self, name, values[name])

    def __setattr__(self, name: str, value: Any) -> None:  # pragma: no cover - frozen
        raise AttributeError("RsiCandidate is immutable")

    def __delattr__(self, name: str) -> None:  # pragma: no cover - frozen
        raise AttributeError("RsiCandidate is immutable")

    @property
    def targets(self) -> tuple[str, ...]:
        return tuple(change.path for change in self.changes)

    @property
    def base_hash_map(self) -> dict[str, str]:
        return dict(self.base_hashes)

    @property
    def protected_paths(self) -> tuple[str, ...]:
        return tuple(protected_review_paths(self.targets))

    def __repr__(self) -> str:
        return (f"RsiCandidate(id={self.candidate_id!r}, kind={self.kind!r}, "
                f"targets={self.targets!r}, hash={self.content_hash[:12]!r})")


def candidate_payload(candidate: RsiCandidate) -> dict[str, Any]:
    """The hashed body of a candidate (every field except ``content_hash``)."""

    return {
        "schema_version": CANDIDATE_SCHEMA_VERSION,
        "candidate_id": candidate.candidate_id,
        "kind": candidate.kind,
        "changes": [change.to_dict() for change in candidate.changes],
        "hypothesis": candidate.hypothesis,
        "evidence_refs": list(candidate.evidence_refs),
        "author": candidate.author,
        "created_at": candidate.created_at,
        "base_revision": candidate.base_revision,
        "base_hashes": [[path, digest] for path, digest in candidate.base_hashes],
        "risk": candidate.risk,
        "immutable_core_ok": bool(candidate.immutable_core_ok),
    }


def compute_content_hash(candidate: RsiCandidate) -> str:
    body = json.dumps(candidate_payload(candidate), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return _sha256_text(body)


def _normalize_change(value: Any) -> RsiChange:
    if isinstance(value, RsiChange):
        return value
    if isinstance(value, Mapping):
        unknown = set(value) - {"path", "content", "diff"}
        if unknown:
            raise ValueError(f"unknown change keys: {sorted(unknown)}")
        if "path" not in value:
            raise ValueError("change.path is required")
        return RsiChange(str(value["path"]), value.get("content"), value.get("diff"))
    raise ValueError("each change must be a mapping with path and content or diff")


def build_candidate(*, candidate_id: str, kind: str, changes: Sequence[Any],
                    hypothesis: str, evidence_refs: Sequence[str], author: str,
                    source_root: str | Path, base_revision: str = "",
                    risk: str = "low", created_at: str = "",
                    allow_immutable: bool = False) -> RsiCandidate:
    """Validate inputs, hash base files and return a content-addressed candidate.

    Schema errors always raise ``ValueError``.  Candidates that touch the
    immutable core raise ``ImmutableCoreError`` unless ``allow_immutable=True``
    (used to record a refused attempt); even then the record is marked
    ``immutable_core_ok=False`` and the verifier/promotion gate rejects it.
    """

    if not isinstance(candidate_id, str) or not _CANDIDATE_ID_RE.match(candidate_id):
        raise ValueError("candidate_id must match [A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
    if kind not in VALID_KINDS:
        raise ValueError(f"kind must be one of {VALID_KINDS}")
    if risk not in VALID_RISKS:
        raise ValueError(f"risk must be one of {VALID_RISKS}")
    hypothesis = str(hypothesis or "").strip()
    author = str(author or "").strip()
    if not hypothesis:
        raise ValueError("hypothesis is required")
    if not author:
        raise ValueError("author is required")
    refs = [str(ref).strip() for ref in (evidence_refs or []) if str(ref).strip()]
    if not refs:
        raise ValueError("at least one evidence_ref is required")
    built = tuple(_normalize_change(value) for value in (changes or []))
    if not built:
        raise ValueError("at least one change is required")
    targets = [change.path for change in built]
    if len(set(targets)) != len(targets):
        raise ValueError("candidate changes must target distinct paths")

    violations = immutable_violations(targets)
    if violations and not allow_immutable:
        raise ImmutableCoreError(
            "candidate targets immutable core paths: " + ", ".join(violations))

    root = Path(source_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"source_root is not a directory: {source_root}")
    base_hashes: list[tuple[str, str]] = []
    for change in built:
        path = root / change.path
        if path.is_dir():
            raise ValueError(f"candidate target is a directory: {change.path}")
        digest = sha256_file(path) if path.is_file() else ""
        if change.diff is not None and not digest:
            raise ValueError(f"diff change for {change.path} needs an existing base file")
        base_hashes.append((change.path, digest))

    if not base_revision:
        body = json.dumps(base_hashes, ensure_ascii=False, separators=(",", ":"))
        base_revision = "base-" + _sha256_text(body)[:16]
    if not created_at:
        created_at = datetime.now(timezone.utc).astimezone().isoformat()

    candidate = RsiCandidate(
        candidate_id=candidate_id,
        kind=kind,
        changes=built,
        hypothesis=hypothesis,
        evidence_refs=tuple(refs),
        author=author,
        created_at=created_at,
        base_revision=str(base_revision),
        base_hashes=tuple(base_hashes),
        risk=risk,
        immutable_core_ok=not violations,
        content_hash="",
    )
    object.__setattr__(candidate, "content_hash", compute_content_hash(candidate))
    return candidate


def candidate_to_dict(candidate: RsiCandidate) -> dict[str, Any]:
    return {**candidate_payload(candidate), "content_hash": candidate.content_hash}


def candidate_from_dict(data: Mapping[str, Any]) -> RsiCandidate:
    """Rebuild a candidate and refuse it unless its content hash matches."""

    if not isinstance(data, Mapping):
        raise CandidateIntegrityError("candidate record must be an object")
    try:
        changes = tuple(_normalize_change(value) for value in (data.get("changes") or []))
        candidate = RsiCandidate(
            candidate_id=str(data.get("candidate_id") or ""),
            kind=str(data.get("kind") or ""),
            changes=changes,
            hypothesis=str(data.get("hypothesis") or ""),
            evidence_refs=tuple(str(ref) for ref in (data.get("evidence_refs") or [])),
            author=str(data.get("author") or ""),
            created_at=str(data.get("created_at") or ""),
            base_revision=str(data.get("base_revision") or ""),
            base_hashes=tuple((str(path), str(digest))
                              for path, digest in (data.get("base_hashes") or [])),
            risk=str(data.get("risk") or ""),
            immutable_core_ok=bool(data.get("immutable_core_ok")),
            content_hash=str(data.get("content_hash") or ""),
        )
    except (TypeError, ValueError) as exc:
        raise CandidateIntegrityError(f"malformed candidate record: {exc}") from exc
    assert_candidate_integrity(candidate)
    return candidate


def assert_candidate_integrity(candidate: RsiCandidate) -> None:
    """Check the content hash and flag against the candidate's own targets."""

    expected = compute_content_hash(candidate)
    if candidate.content_hash != expected:
        raise CandidateIntegrityError(
            f"candidate {candidate.candidate_id!r} content hash mismatch "
            f"(declared {candidate.content_hash[:12]}, computed {expected[:12]})")
    actual_ok = not immutable_violations(candidate.targets)
    if bool(candidate.immutable_core_ok) != actual_ok:
        raise CandidateIntegrityError(
            f"candidate {candidate.candidate_id!r} immutable-core flag does not match its targets")


# ---------------------------------------------------------------------------
# Workspace persistence
# ---------------------------------------------------------------------------
def rsi_state_root(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / "state" / "evolution" / "rsi"


def candidates_root(workspace: str | Path) -> Path:
    return rsi_state_root(workspace) / "candidates"


def candidate_dir(workspace: str | Path, candidate_id: str) -> Path:
    cid = str(candidate_id or "")
    if not _CANDIDATE_ID_RE.match(cid):
        raise ValueError(f"invalid candidate_id: {candidate_id!r}")
    return candidates_root(workspace) / cid


def candidate_path(workspace: str | Path, candidate_id: str) -> Path:
    return candidate_dir(workspace, candidate_id) / "candidate.json"


def save_candidate(candidate: RsiCandidate, workspace: str | Path) -> Path:
    """Persist the candidate record; refuse a record with a bad hash."""

    assert_candidate_integrity(candidate)
    path = candidate_path(workspace, candidate.candidate_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(candidate_to_dict(candidate), ensure_ascii=False,
                               indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def load_candidate(source: str | Path, workspace: str | Path | None = None) -> RsiCandidate:
    """Load a candidate by file path or, with ``workspace``, by id."""

    path = Path(source)
    if not path.is_file() and workspace is not None:
        path = candidate_path(workspace, str(source))
    if not path.is_file():
        raise FileNotFoundError(f"candidate not found: {source}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CandidateIntegrityError(f"candidate record unreadable: {exc}") from exc
    return candidate_from_dict(data)


__all__ = [
    "CANDIDATE_SCHEMA_VERSION", "VALID_KINDS", "VALID_RISKS",
    "IMMUTABLE_CORE_PATTERNS", "PROTECTED_REVIEW_PATTERNS",
    "ImmutableCoreError", "CandidateIntegrityError", "RsiChange", "RsiCandidate",
    "normalize_target", "immutable_violations", "protected_review_paths", "sha256_file",
    "apply_unified_diff", "apply_change_text", "candidate_payload",
    "compute_content_hash", "build_candidate", "candidate_to_dict",
    "candidate_from_dict", "assert_candidate_integrity",
    "rsi_state_root", "candidates_root", "candidate_dir", "candidate_path",
    "save_candidate", "load_candidate",
]
