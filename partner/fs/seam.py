"""Filesystem capability seam (v1, spec: ``docs/spec/capability_seams.md``).

The seam is the only place that turns a workspace-relative path into a real
``pathlib.Path`` and the only place allowed to perform I/O for tools.  Every
filesystem access is contained in the workspace root; ``..`` and absolute
paths that escape are rejected with :class:`FsError` before any syscall.

Providers:

* :class:`WorkspaceFS` -- read/write files inside one workspace root.
* :class:`ReadOnlyFS` -- wraps another provider and denies ``write_text``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

ERR_FS_DENIED = "ERR_FS_DENIED"
ERR_FS_NOT_FOUND = "ERR_FS_NOT_FOUND"
ERR_FS_NOT_DIR = "ERR_FS_NOT_DIR"
ERR_FS_IO = "ERR_FS_IO"


class FsError(Exception):
    """A filesystem operation failed; ``code`` is a stable machine code."""

    def __init__(self, message: str, *, code: str = ERR_FS_IO) -> None:
        super().__init__(message)
        self.message = message
        self.code = code

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.code}: {self.message}"


@runtime_checkable
class FileSystemPort(Protocol):
    """Structural contract every filesystem provider must satisfy."""

    root: Path

    def resolve(self, raw_path: Any) -> Path: ...
    def read_bytes(self, raw_path: Any, *, max_bytes: int | None = None) -> tuple[bytes, int, bool]: ...
    def list_dir(self, raw_path: Any) -> list[dict[str, Any]]: ...
    def exists(self, raw_path: Any) -> bool: ...
    def write_text(self, raw_path: Any, content: str) -> int: ...


class FileSystem:
    """Base provider: containment + the operations tools need."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    # -- paths -----------------------------------------------------------
    def resolve(self, raw_path: Any) -> Path:
        """Resolve ``raw_path`` inside the root or raise ``ERR_FS_DENIED``."""
        if not isinstance(raw_path, (str, Path)):
            raise FsError(f"invalid path argument: {raw_path!r}", code=ERR_FS_DENIED)
        try:
            candidate = Path(str(raw_path))
            resolved = (
                candidate.resolve()
                if candidate.is_absolute()
                else (self.root / candidate).resolve()
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise FsError(f"invalid path argument: {raw_path!r} ({exc})", code=ERR_FS_DENIED) from None
        if resolved != self.root and not resolved.is_relative_to(self.root):
            raise FsError(f"path outside workspace: {raw_path}", code=ERR_FS_DENIED)
        return resolved

    def label(self, path: Path) -> str:
        """Workspace-relative POSIX label (``.`` for the root)."""
        try:
            return Path(path).resolve().relative_to(self.root).as_posix() or "."
        except ValueError:
            return str(path)

    # -- reads -----------------------------------------------------------
    def read_bytes(self, raw_path: Any, *, max_bytes: int | None = None) -> tuple[bytes, int, bool]:
        """Read at most ``max_bytes``; return ``(data, size, clipped)``."""
        path = self.resolve(raw_path)
        if not path.is_file():
            raise FsError(f"file not found: {raw_path}", code=ERR_FS_NOT_FOUND)
        try:
            size = int(path.stat().st_size)
            with path.open("rb") as handle:
                data = handle.read() if max_bytes is None else handle.read(max_bytes + 1)
        except OSError as exc:
            raise FsError(f"cannot read {raw_path}: {exc}", code=ERR_FS_IO) from None
        clipped = max_bytes is not None and len(data) > max_bytes
        if clipped:
            data = data[:max_bytes]
        return data, size, clipped

    def list_dir(self, raw_path: Any) -> list[dict[str, Any]]:
        """Non-recursive listing with name/type/size/mtime."""
        directory = self.resolve(raw_path)
        if not directory.is_dir():
            raise FsError(f"not a directory: {raw_path}", code=ERR_FS_NOT_DIR)
        entries: list[dict[str, Any]] = []
        try:
            children = sorted(directory.iterdir(), key=lambda item: item.name)
        except OSError as exc:
            raise FsError(f"cannot list {raw_path}: {exc}", code=ERR_FS_IO) from None
        for child in children:
            try:
                stat = child.stat(follow_symlinks=False)
            except OSError:
                continue
            if child.is_dir():
                entry_type, size = "dir", 0
            elif child.is_file():
                entry_type, size = "file", int(stat.st_size)
            else:
                entry_type, size = "other", int(getattr(stat, "st_size", 0) or 0)
            entries.append(
                {
                    "name": child.name,
                    "type": entry_type,
                    "size": size,
                    "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(
                        timespec="seconds"
                    ),
                }
            )
        return entries

    def exists(self, raw_path: Any) -> bool:
        try:
            return self.resolve(raw_path).exists()
        except FsError:
            return False

    # -- writes ----------------------------------------------------------
    def write_text(self, raw_path: Any, content: str) -> int:
        """Write UTF-8 text (creating parents); return bytes written."""
        if not isinstance(content, str):
            raise FsError("content must be a string", code=ERR_FS_IO)
        path = self.resolve(raw_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", encoding="utf-8", newline="") as handle:
                handle.write(content)
        except OSError as exc:
            raise FsError(f"cannot write {raw_path}: {exc}", code=ERR_FS_IO) from None
        return len(content.encode("utf-8"))


class WorkspaceFS(FileSystem):
    """Workspace-contained read/write filesystem provider."""


class ReadOnlyFS(FileSystem):
    """Wrap a provider and deny writes (used by read-only tool sets)."""

    def __init__(self, inner: FileSystem) -> None:
        super().__init__(inner.root)
        self.inner = inner

    def read_bytes(self, raw_path: Any, *, max_bytes: int | None = None):
        return self.inner.read_bytes(raw_path, max_bytes=max_bytes)

    def list_dir(self, raw_path: Any):
        return self.inner.list_dir(raw_path)

    def write_text(self, raw_path: Any, content: str) -> int:  # noqa: ARG002
        raise FsError("filesystem is read-only", code=ERR_FS_DENIED)


def describe_fs(fs: FileSystem) -> dict[str, Any]:
    """Machine-readable description for the component/self-evolution catalog."""
    return {"provider": type(fs).__name__, "root": str(fs.root), "read_only": isinstance(fs, ReadOnlyFS)}


def dumps(entries: list[dict[str, Any]]) -> str:
    return json.dumps(entries, ensure_ascii=False)


__all__ = [
    "ERR_FS_DENIED",
    "ERR_FS_IO",
    "ERR_FS_NOT_DIR",
    "ERR_FS_NOT_FOUND",
    "FileSystem",
    "FsError",
    "ReadOnlyFS",
    "WorkspaceFS",
    "describe_fs",
    "dumps",
]
