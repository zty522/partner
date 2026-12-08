"""Append-only session log (v1).

Storage layout (see ``docs/spec/session_log.md``)::

    <workspace>/sessions/
    |- index.json                       # [{session_id, title, created_at, updated_at, model, last_seq, events}]
    |- .index.lock                      # flock target for the shared index
    |- <session_id>/
       |- header.json                   # {"v":1,"session_id","created_at","model","title","workspace","app_version"}
       |- session.v1.jsonl              # one event per line, append-only

Write path invariants:

* one append == one ``os.write`` of one newline-terminated JSON line, made while
  holding an exclusive ``flock`` (``fcntl``; ``msvcrt`` fallback on Windows) on
  ``header.json`` -- lines can never interleave and ``seq`` can never repeat;
* ``seq`` is "last line seq + 1", computed under the same lock;
* the write is ``fsync``'ed unless ``append(..., sync=False)``;
* the shared ``index.json`` is a cache: it is rebuilt by scanning session
  directories whenever it is missing or unreadable.

Only the standard library is used.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .errors import (
    ERR_SESSION_CORRUPT,
    ERR_SESSION_NOT_FOUND,
    ERR_SESSION_SCHEMA,
    SessionError,
)
from .events import (
    EVENT_TYPES,
    SCHEMA_VERSION,
    new_event,
    utc_now_iso,
    validate_event,
)
from .migrate import CURRENT_VERSION, migrate_events

try:  # POSIX (production server is Linux)
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows only
    _fcntl = None

try:  # pragma: no cover - Windows only
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - POSIX only
    _msvcrt = None

try:
    from partner import __version__ as _APP_VERSION
except Exception:  # pragma: no cover - defensive, the package is always importable
    _APP_VERSION = "unknown"

_SESSION_ID_RE = re.compile(r"^sess_[a-z0-9]{6,32}$")

_INDEX_FILE_NAME = "index.json"
_INDEX_LOCK_NAME = ".index.lock"
_HEADER_FILE_NAME = "header.json"

#: Serialises file-lock acquisition inside this process.  ``flock`` is per
#: open-file-description, so separate ``os.open`` calls in one process do
#: conflict; this lock additionally keeps the msvcrt fallback and the index
#: read-modify-write cycles safe when fcntl is unavailable.
_PROCESS_LOCK = threading.RLock()

_TAIL_WINDOW = 64 * 1024


# ---------------------------------------------------------------------------
# low level helpers
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _file_lock(path: Path, *, exclusive: bool = True, create: bool = False):
    """Cross-process exclusive/shared lock on ``path`` (flock/msvcrt/threading)."""
    # O_RDWR works for both flock modes and for the msvcrt fallback; the header
    # file always exists when we lock it, and O_CREAT is only used for lock
    # files such as ``sessions/.index.lock``.
    flags = os.O_RDWR | (os.O_CREAT if create else 0)
    try:
        fd = os.open(str(path), flags, 0o644)
    except FileNotFoundError:
        raise SessionError(
            ERR_SESSION_NOT_FOUND, "session file not found: %s" % (path,)
        )
    try:
        with _PROCESS_LOCK:
            try:
                if _fcntl is not None:
                    mode = _fcntl.LOCK_EX if exclusive else _fcntl.LOCK_SH
                    _fcntl.flock(fd, mode)
                elif _msvcrt is not None:  # pragma: no cover - Windows only
                    os.lseek(fd, 0, os.SEEK_SET)
                    mode = _msvcrt.LK_LOCK if exclusive else _msvcrt.LK_RLCK
                    _msvcrt.locking(fd, mode, 1)
                yield fd
            finally:
                if _fcntl is not None:
                    try:
                        _fcntl.flock(fd, _fcntl.LOCK_UN)
                    except OSError:  # pragma: no cover - defensive
                        pass
                elif _msvcrt is not None:  # pragma: no cover - Windows only
                    try:
                        os.lseek(fd, 0, os.SEEK_SET)
                        _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
    finally:
        os.close(fd)


def _write_json_atomic(path: Path, payload: Any) -> None:
    """Atomically replace ``path`` with ``payload`` serialised as JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".%s." % path.name, suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:  # pragma: no cover - defensive
            pass
        raise


def _read_lines_raw(path: Path) -> List[str]:
    """Read a jsonl file into lines; a missing file is an empty log."""
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as handle:
            return handle.read().splitlines()
    except UnicodeDecodeError as exc:
        raise SessionError(
            ERR_SESSION_CORRUPT, "session log is not valid UTF-8: %s" % (exc,)
        ) from exc


def _last_seq_in_file(path: Path) -> int:
    """Return the ``seq`` of the last event line, or 0 for an empty/missing log."""
    if not path.exists():
        return 0
    size = path.stat().st_size
    if size == 0:
        return 0
    window = _TAIL_WINDOW
    with path.open("rb") as handle:
        while True:
            start = max(0, size - window)
            handle.seek(start)
            chunk = handle.read(size - start)
            lines = chunk.splitlines()
            if start > 0 and lines:
                lines = lines[1:]  # first line may be truncated mid-file
            lines = [line for line in lines if line.strip()]
            if lines:
                try:
                    parsed = json.loads(lines[-1].decode("utf-8"))
                    return int(parsed["seq"])
                except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                    pass
            if start == 0:
                raise SessionError(
                    ERR_SESSION_CORRUPT,
                    "cannot read the last event sequence from %s" % (path.name,),
                )
            window *= 8


def _sort_sessions(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Newest first, deterministic ties."""
    return sorted(
        entries,
        key=lambda item: (
            str(item.get("updated_at") or ""),
            str(item.get("session_id") or ""),
        ),
        reverse=True,
    )


def _read_index(index_path: Path) -> Optional[List[Dict[str, Any]]]:
    """Load ``index.json``; ``None`` means missing/unreadable, i.e. rebuild."""
    if not index_path.exists():
        return None
    try:
        raw = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, list):
        return None
    return [entry for entry in raw if isinstance(entry, dict)]


def _scan_sessions(sessions_dir: Path) -> List[Dict[str, Any]]:
    """Rebuild the session index by reading every ``header.json``."""
    entries: List[Dict[str, Any]] = []
    if not sessions_dir.is_dir():
        return entries
    for child in sorted(sessions_dir.iterdir()):
        if not child.is_dir():
            continue
        header_path = child / _HEADER_FILE_NAME
        if not header_path.exists():
            continue
        try:
            header = json.loads(header_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(header, dict):
            continue
        session_id = header.get("session_id") or child.name
        version = header.get("v")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            version = SCHEMA_VERSION
        log_path = child / ("session.v%s.jsonl" % version)
        last_seq = 0
        event_count = 0
        updated_at = str(header.get("created_at") or "")
        if log_path.exists():
            try:
                lines = _read_lines_raw(log_path)
            except SessionError:
                lines = []
            event_count = len([line for line in lines if line.strip()])
            try:
                last_seq = _last_seq_in_file(log_path)
            except SessionError:
                last_seq = event_count
            try:
                updated_at = (
                    datetime.fromtimestamp(
                        log_path.stat().st_mtime, tz=timezone.utc
                    )
                    .isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z")
                )
            except OSError:  # pragma: no cover - defensive
                pass
        entries.append(
            {
                "session_id": session_id,
                "title": header.get("title", ""),
                "created_at": header.get("created_at", ""),
                "updated_at": updated_at,
                "model": header.get("model", ""),
                "last_seq": last_seq,
                "events": event_count,
            }
        )
    return entries


# ---------------------------------------------------------------------------
# SessionLog
# ---------------------------------------------------------------------------


class SessionLog:
    """Handle to one on-disk append-only session log."""

    def __init__(
        self,
        workspace: Path,
        session_id: str,
        header: Dict[str, Any],
        version: int = CURRENT_VERSION,
    ) -> None:
        self.workspace = Path(workspace)
        self.session_id = session_id
        self._header = dict(header)
        self.version = version

    # -- paths ---------------------------------------------------------

    @property
    def directory(self) -> Path:
        return self.workspace / "sessions" / self.session_id

    @property
    def header_path(self) -> Path:
        return self.directory / _HEADER_FILE_NAME

    @property
    def log_path(self) -> Path:
        return self.directory / ("session.v%s.jsonl" % self.version)

    @property
    def header(self) -> Dict[str, Any]:
        return dict(self._header)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "SessionLog(session_id=%r, workspace=%r)" % (
            self.session_id,
            str(self.workspace),
        )

    # -- creation / opening -------------------------------------------

    @classmethod
    def create(
        cls,
        workspace: Any,
        *,
        title: str = "",
        model: str = "",
        session_id: Optional[str] = None,
    ) -> "SessionLog":
        """Create a session directory + header and append ``session/created``."""
        workspace_path = Path(workspace)
        sessions_dir = workspace_path / "sessions"
        sessions_dir.mkdir(parents=True, exist_ok=True)

        sid = session_id or ("sess_" + secrets.token_hex(6))
        if not isinstance(sid, str) or not _SESSION_ID_RE.match(sid):
            raise SessionError(
                ERR_SESSION_SCHEMA,
                "invalid session_id %r; expected ^sess_[a-z0-9]{6,32}$" % (sid,),
            )

        directory = sessions_dir / sid
        header_path = directory / _HEADER_FILE_NAME
        if header_path.exists():
            raise SessionError(
                ERR_SESSION_SCHEMA, "session already exists: %s" % (sid,)
            )
        directory.mkdir(parents=True, exist_ok=True)

        created_at = utc_now_iso()
        header = {
            "v": CURRENT_VERSION,
            "session_id": sid,
            "created_at": created_at,
            "model": model,
            "title": title,
            "workspace": str(workspace_path),
            "app_version": _APP_VERSION,
        }
        _write_json_atomic(header_path, header)

        log = cls(workspace_path, sid, header, version=CURRENT_VERSION)
        log.append(
            "session/created",
            {
                "title": title,
                "model": model,
                "workspace": str(workspace_path),
                "app_version": header["app_version"],
            },
            actor="system",
            parent_seq=0,
            sync=True,
        )
        return log

    @classmethod
    def open(cls, workspace: Any, session_id: str) -> "SessionLog":
        """Open an existing session: read the header, migrate if needed, verify."""
        workspace_path = Path(workspace)
        if not isinstance(session_id, str) or not session_id:
            raise SessionError(
                ERR_SESSION_NOT_FOUND, "invalid session_id: %r" % (session_id,)
            )
        directory = workspace_path / "sessions" / session_id
        header_path = directory / _HEADER_FILE_NAME
        if not header_path.exists():
            raise SessionError(
                ERR_SESSION_NOT_FOUND, "session not found: %s" % (session_id,)
            )
        try:
            header = json.loads(header_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SessionError(
                ERR_SESSION_SCHEMA, "invalid session header: %s" % (exc,)
            ) from exc
        if not isinstance(header, dict):
            raise SessionError(ERR_SESSION_SCHEMA, "session header must be an object")
        if header.get("session_id") != session_id:
            raise SessionError(
                ERR_SESSION_SCHEMA,
                "header session_id %r does not match directory %r"
                % (header.get("session_id"), session_id),
            )
        version = header.get("v")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise SessionError(
                ERR_SESSION_SCHEMA, "invalid header schema version: %r" % (version,)
            )
        if version > CURRENT_VERSION:
            raise SessionError(
                ERR_SESSION_SCHEMA,
                "unsupported schema version v%s (current is v%s)"
                % (version, CURRENT_VERSION),
            )

        log = cls(workspace_path, session_id, header, version=version)
        if version < CURRENT_VERSION:
            log._migrate(version)
        log.verify()
        return log

    def _migrate(self, from_version: int) -> None:
        """Read the old jsonl, migrate all events and write ``session.vN.jsonl``.

        The old file is kept (append-only history); the header is bumped to the
        current version.  v1 is the only schema today, so this is the v2 hook.
        """
        source_path = self.directory / ("session.v%s.jsonl" % from_version)
        with _file_lock(self.header_path, exclusive=True):
            raw_lines = _read_lines_raw(source_path)
            old_events: List[Dict[str, Any]] = []
            for number, line in enumerate(raw_lines, 1):
                text = line.strip()
                if not text:
                    raise SessionError(
                        ERR_SESSION_CORRUPT,
                        "%s line %s is empty" % (source_path.name, number),
                    )
                try:
                    old_events.append(json.loads(text))
                except ValueError as exc:
                    raise SessionError(
                        ERR_SESSION_CORRUPT,
                        "%s line %s is not valid JSON: %s"
                        % (source_path.name, number, exc),
                    ) from exc

            migrated = migrate_events(old_events, from_version, CURRENT_VERSION)
            target_path = self.directory / ("session.v%s.jsonl" % CURRENT_VERSION)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".%s." % target_path.name,
                suffix=".tmp",
                dir=str(self.directory),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    for event in migrated:
                        handle.write(
                            json.dumps(
                                event, ensure_ascii=False, separators=(",", ":")
                            )
                            + "\n"
                        )
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, target_path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:  # pragma: no cover - defensive
                    pass
                raise

            header = dict(self._header)
            header["v"] = CURRENT_VERSION
            _write_json_atomic(self.header_path, header)

        self._header = header
        self.version = CURRENT_VERSION

    # -- writes -------------------------------------------------------

    def append(
        self,
        type: str,
        data: Dict[str, Any],
        *,
        actor: str = "system",
        turn_id: Optional[str] = None,
        parent_seq: Optional[int] = None,
        sync: bool = True,
    ) -> int:
        """Append one event line and return its ``seq`` (monotonic from 1).

        The line is written with a single ``os.write`` under an exclusive
        ``flock`` on ``header.json``, so concurrent writers can never interleave
        bytes or reuse a sequence number.
        """
        if type not in EVENT_TYPES:
            raise SessionError(ERR_SESSION_SCHEMA, "unknown event type: %r" % (type,))
        if not isinstance(data, dict):
            raise SessionError(ERR_SESSION_SCHEMA, "event data must be a JSON object")

        self.directory.mkdir(parents=True, exist_ok=True)
        with _file_lock(self.header_path, exclusive=True):
            seq = _last_seq_in_file(self.log_path) + 1
            event = new_event(
                session_id=self.session_id,
                seq=seq,
                type=type,
                data=data,
                actor=actor,
                turn_id=turn_id,
                parent_seq=parent_seq,
            )
            payload = (
                json.dumps(
                    event.to_dict(), ensure_ascii=False, separators=(",", ":")
                )
                + "\n"
            ).encode("utf-8")
            fd = os.open(
                str(self.log_path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644
            )
            try:
                written = 0
                while written < len(payload):
                    chunk = os.write(fd, payload[written:])
                    if chunk <= 0:  # pragma: no cover - defensive
                        raise OSError("short write while appending session event")
                    written += chunk
                if sync:
                    os.fsync(fd)
            finally:
                os.close(fd)
            # Index refresh happens under the header lock to keep last_seq
            # monotonic per session (header -> index is the only lock order).
            self._touch_index(last_seq=seq)
        return seq

    def update_title(self, title: str) -> int:
        """Append a ``session/title`` event and update header + index."""
        if not isinstance(title, str):
            raise SessionError(ERR_SESSION_SCHEMA, "title must be a string")
        seq = self.append("session/title", {"title": title}, actor="user")
        with _file_lock(self.header_path, exclusive=True):
            header = dict(self._header)
            header["title"] = title
            _write_json_atomic(self.header_path, header)
        self._header = header
        self._touch_index(title=title)
        return seq

    # -- reads --------------------------------------------------------

    def _parse_lines(self, lines: List[str]) -> List[Dict[str, Any]]:
        parsed: List[Dict[str, Any]] = []
        for number, raw in enumerate(lines, 1):
            text = raw.strip()
            if not text:
                raise SessionError(
                    ERR_SESSION_CORRUPT,
                    "session log line %s is empty" % (number,),
                )
            try:
                item = json.loads(text)
            except ValueError as exc:
                raise SessionError(
                    ERR_SESSION_CORRUPT,
                    "session log line %s is not valid JSON: %s" % (number, exc),
                ) from exc
            if not isinstance(item, dict):
                raise SessionError(
                    ERR_SESSION_CORRUPT,
                    "session log line %s is not a JSON object" % (number,),
                )
            parsed.append(item)
        return parsed

    def _snapshot_lines(self) -> List[str]:
        with _file_lock(self.header_path, exclusive=False):
            return _read_lines_raw(self.log_path)

    def events(
        self, from_seq: int = 1, limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Return parsed events in log order, optionally starting at ``from_seq``."""
        parsed = self._parse_lines(self._snapshot_lines())
        if not isinstance(from_seq, int) or isinstance(from_seq, bool):
            raise SessionError(ERR_SESSION_SCHEMA, "from_seq must be an integer")
        selected = [item for item in parsed if int(item.get("seq") or 0) >= from_seq]
        if limit is not None:
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
                raise SessionError(
                    ERR_SESSION_SCHEMA, "limit must be a non-negative integer"
                )
            selected = selected[:limit]
        return selected

    def read(self, from_seq: int = 1, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Alias of :meth:`events` (spec wording uses ``read()``)."""
        return self.events(from_seq=from_seq, limit=limit)

    def iter_events(self) -> Iterator[Dict[str, Any]]:
        """Yield events one by one (snapshot: the lock is not held while yielding)."""
        for item in self._parse_lines(self._snapshot_lines()):
            yield item

    def last_seq(self) -> int:
        """Highest ``seq`` in the log (0 when the log is empty)."""
        with _file_lock(self.header_path, exclusive=False):
            return _last_seq_in_file(self.log_path)

    def verify(self) -> bool:
        """Validate the whole log: JSON lines, schema fields, contiguous seq.

        Raises :class:`SessionError` (``ERR_SESSION_CORRUPT`` for log damage,
        ``ERR_SESSION_SCHEMA`` for an unsupported event schema) on the first
        problem.  Returns ``True`` when the log is healthy.
        """
        items = self._parse_lines(self._snapshot_lines())
        expected = 1
        for number, item in enumerate(items, 1):
            errors = validate_event(item)
            if errors:
                raise SessionError(
                    ERR_SESSION_CORRUPT,
                    "line %s: %s" % (number, "; ".join(errors)),
                )
            if item.get("session_id") != self.session_id:
                raise SessionError(
                    ERR_SESSION_CORRUPT,
                    "line %s: event session_id %r does not match %r"
                    % (number, item.get("session_id"), self.session_id),
                )
            seq = int(item["seq"])
            if seq != expected:
                raise SessionError(
                    ERR_SESSION_CORRUPT,
                    "line %s: expected seq %s, got %s (gap or reorder)"
                    % (number, expected, seq),
                )
            expected += 1
        return True

    # -- index --------------------------------------------------------

    def _touch_index(
        self,
        *,
        last_seq: Optional[int] = None,
        title: Optional[str] = None,
    ) -> None:
        sessions_dir = self.workspace / "sessions"
        sessions_dir.mkdir(parents=True, exist_ok=True)
        index_path = sessions_dir / _INDEX_FILE_NAME
        with _file_lock(sessions_dir / _INDEX_LOCK_NAME, exclusive=True, create=True):
            entries = _read_index(index_path)
            if entries is None:
                entries = _scan_sessions(sessions_dir)
            entry = next(
                (
                    item
                    for item in entries
                    if item.get("session_id") == self.session_id
                ),
                None,
            )
            if entry is None:
                entry = {
                    "session_id": self.session_id,
                    "title": self._header.get("title", ""),
                    "created_at": self._header.get("created_at", ""),
                    "updated_at": "",
                    "model": self._header.get("model", ""),
                    "last_seq": 0,
                    "events": 0,
                }
                entries.append(entry)
            if last_seq is not None:
                entry["last_seq"] = int(last_seq)
                entry["events"] = int(last_seq)
            if title is not None:
                entry["title"] = title
            entry["updated_at"] = utc_now_iso()
            _write_json_atomic(index_path, entries)

    @classmethod
    def list_sessions(cls, workspace: Any) -> List[Dict[str, Any]]:
        """List sessions from ``sessions/index.json``; rebuild the index if absent.

        Returns the index entries sorted newest-first.  An empty/missing
        workspace yields ``[]`` (never an error).
        """
        workspace_path = Path(workspace)
        sessions_dir = workspace_path / "sessions"
        if not sessions_dir.is_dir():
            return []
        index_path = sessions_dir / _INDEX_FILE_NAME
        with _file_lock(sessions_dir / _INDEX_LOCK_NAME, exclusive=True, create=True):
            entries = _read_index(index_path)
            if entries is None:
                entries = _scan_sessions(sessions_dir)
                _write_json_atomic(index_path, entries)
        return _sort_sessions(entries)
