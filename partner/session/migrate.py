"""Event-log schema migration.

The current schema is v1, so only the identity path exists today.  The function
is part of the on-disk contract anyway: ``SessionLog.open`` calls it whenever a
header carries an older ``v`` (read all events -> migrate -> write a new
``session.vN.jsonl`` next to the old one, never rewriting history).
"""
from __future__ import annotations

import copy
from typing import Any, Dict, Iterable, List

from .errors import ERR_SESSION_SCHEMA, SessionError

CURRENT_VERSION = 1

#: Versions this build can read (after migration to :data:`CURRENT_VERSION`).
SUPPORTED_VERSIONS = (1,)


def _require_int(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise SessionError(
            ERR_SESSION_SCHEMA, "%s must be an integer, got %r" % (name, value)
        )
    return value


def migrate_events(
    events: Iterable[Dict[str, Any]], from_v: int, to_v: int
) -> List[Dict[str, Any]]:
    """Migrate event dicts from schema ``from_v`` to schema ``to_v``.

    v1 -> v1 is an identity copy (deep-copied so callers never share dicts with
    the log).  Every unsupported pair raises :class:`SessionError` with code
    ``ERR_SESSION_SCHEMA`` rather than guessing.
    """
    from_version = _require_int(from_v, "from_v")
    to_version = _require_int(to_v, "to_v")

    if from_version < 1 or to_version < 1:
        raise SessionError(
            ERR_SESSION_SCHEMA,
            "unsupported schema version: v%s -> v%s" % (from_version, to_version),
        )
    if to_version > CURRENT_VERSION:
        raise SessionError(
            ERR_SESSION_SCHEMA,
            "unsupported target schema version: v%s (current is v%s)"
            % (to_version, CURRENT_VERSION),
        )
    if from_version > CURRENT_VERSION:
        raise SessionError(
            ERR_SESSION_SCHEMA,
            "unsupported source schema version: v%s (current is v%s)"
            % (from_version, CURRENT_VERSION),
        )

    items = list(events)
    if from_version == to_version:
        # Identity copy: a fresh list plus deep copies of every event dict.
        return [copy.deepcopy(item) for item in items]

    raise SessionError(
        ERR_SESSION_SCHEMA,
        "no migration path from v%s to v%s" % (from_version, to_version),
    )
