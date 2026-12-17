"""Real conversation examples for /improve check cards (2026-12-17 round 3).

Check cards (``overlong_reply``, ``too_brief_reply`` …) should show 2–3 REAL
examples from ``<workspace>/conversations/conv_*.json``: the user message, the
full reply, stats and the source conversation/message ids.  Examples are
selected with the SAME deterministic heuristics used by
``review_checks.detect_for_check`` so the examples match what the detector
would actually flag.

Only ``conversations/conv_*.json`` are read.  ``share/review/holdout`` is
evaluator-only and is never scanned; nothing in the workspace is mutated
except the cache file below.

Scanning 170+ conversations on every board poll is too expensive, so results
are cached in ``<workspace>/share/review/check_examples.json`` with a 24h TTL.
``generate`` returns a cache hit with a single JSON read; the cache is rebuilt
when ``refresh=True``, when the TTL has expired, or when the current checks
(id/version/rule/name) are not all represented in the cache.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from partner.evolution import review_checks

SCHEMA_VERSION = 1
CACHE_REL = "share/review/check_examples.json"
DEFAULT_TTL_SECONDS = 86400
MAX_EXAMPLES = 3
RECENT_MESSAGES = 6
# overlong_reply examples should show the clear case (short user question →
# long reply).  Hits whose user message is <= this many chars are preferred,
# newest first; other hits only fill remaining slots when fewer than 3 short
# ones exist.
SHORT_USER_MAX_CHARS = 80

# Checks understood by review_checks.detect_for_check (by check_id or detect
# rule).  Other checks in rules/checks.json have no deterministic detector and
# are not included in the cache.
SUPPORTED_CHECK_IDS = frozenset({
    "overlong_reply", "repeated_confirmation", "premature_stop", "too_brief_reply",
    "misattached_artifact", "missing_attachment", "missing_confirmation",
    "unnecessary_clarification",
})
SUPPORTED_RULES = frozenset({
    "overlong_heuristic_v1", "repeated_confirm_heuristic_v1", "premature_stop_heuristic_v1",
    "brief_heuristic_v1", "misattach_heuristic_v1", "missing_attachment_heuristic_v1",
    "confirm_heuristic_v1", "unnecessary_ask_heuristic_v1",
})

_REBUILD_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# small helpers (tolerant of malformed conversation rows)


def cache_path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / CACHE_REL


def _now_iso() -> str:
    # Microseconds: two rebuilds inside the same second must still get distinct
    # generated_at values (refresh=1 smoke tests / cache-age reasoning).
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="microseconds")


def _parse_ts(value: Any) -> float | None:
    """Best-effort epoch seconds for an ISO string / epoch number / mtime."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return None
        return num / 1000.0 if num > 1e12 else num
    text = str(value).strip()
    if not text:
        return None
    try:
        num = float(text)
        return num / 1000.0 if num > 1e12 else num
    except ValueError:
        pass
    cleaned = text[:-1] + "+00:00" if text.endswith("Z") else text
    dt: datetime | None = None
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text[:19], fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _file_mtime(path: Path) -> float:
    try:
        return float(path.stat().st_mtime)
    except OSError:
        return 0.0


def _int_version(value: Any) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _extract_text(message: Mapping[str, Any]) -> str:
    """Reply text: ``text``, falling back to ``bubble.final_text`` when empty."""
    text = message.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    bubble = message.get("bubble")
    if isinstance(bubble, str):
        try:
            bubble = json.loads(bubble)
        except ValueError:
            bubble = None
    if isinstance(bubble, Mapping):
        final = bubble.get("final_text")
        if isinstance(final, str) and final.strip():
            return final.strip()
    return ""


def _extract_artifacts(message: Mapping[str, Any]) -> list[Any]:
    extra = message.get("extra")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except ValueError:
            extra = None
    if isinstance(extra, Mapping):
        arts = extra.get("artifacts")
        if isinstance(arts, list):
            return arts
    arts = message.get("artifacts")
    return list(arts) if isinstance(arts, list) else []


def _extract_pairs(messages: list[Any]) -> list[dict[str, Any]]:
    """Pair each assistant message with the preceding user message (in order).

    ``recent_messages`` holds the last few turns before the assistant reply
    (including the user message it answers), mirroring the realtime detector
    call so e.g. ``repeated_confirmation`` sees the user's confirm.
    """
    pairs: list[dict[str, Any]] = []
    last_user: dict[str, Any] | None = None
    for index, message in enumerate(messages):
        if not isinstance(message, Mapping):
            continue
        role = str(message.get("role") or "").strip().lower()
        if role == "user":
            text = _extract_text(message)
            if text:
                last_user = {"text": text,
                             "message_id": str(message.get("message_id") or "")}
            continue
        if role != "assistant" or last_user is None:
            continue
        reply = _extract_text(message)
        if not reply:
            continue
        recent: list[dict[str, str]] = []
        for prev in messages[max(0, index - RECENT_MESSAGES):index]:
            if not isinstance(prev, Mapping):
                continue
            prev_role = str(prev.get("role") or "").strip().lower()
            if prev_role not in {"user", "assistant"}:
                continue
            prev_text = _extract_text(prev)
            if prev_text:
                recent.append({"role": prev_role, "text": prev_text})
        pairs.append({
            "user_text": last_user["text"],
            "user_message_id": last_user["message_id"],
            "reply": reply,
            "message_id": str(message.get("message_id") or ""),
            "at": str(message.get("ts") or ""),
            "status": str(message.get("status") or "").strip().lower(),
            "is_error": str(message.get("status") or "").strip().lower() == "error",
            "artifacts": _extract_artifacts(message),
            "recent_messages": recent,
            "index": index,
        })
    return pairs


def _load_conversations(ws: Path) -> list[dict[str, Any]]:
    """Read ``conversations/conv_*.json`` once; malformed files are skipped.

    Recency: ``updated_at``/``last_activity`` → newest message ``ts`` → file
    mtime.  Sorted newest first, tie-broken by conversation id/path so example
    selection is deterministic.
    """
    folder = ws / "conversations"
    records: list[dict[str, Any]] = []
    if not folder.is_dir():
        return records
    for path in sorted(folder.glob("conv_*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        messages = data.get("messages")
        if not isinstance(messages, list):
            continue
        conv_id = str(data.get("conversation_id") or path.stem)
        last_activity: float | None = None
        for key in ("updated_at", "last_activity", "last_activity_at", "last_message_at"):
            last_activity = _parse_ts(data.get(key))
            if last_activity is not None:
                break
        if last_activity is None:
            for message in reversed(messages):
                if isinstance(message, Mapping):
                    last_activity = _parse_ts(message.get("ts"))
                    if last_activity is not None:
                        break
        if last_activity is None:
            last_activity = _file_mtime(path)
        records.append({
            "conv_id": conv_id,
            "title": str(data.get("title") or ""),
            "last_activity": last_activity,
            "pairs": _extract_pairs(messages),
            "path": path.name,
        })
    records.sort(key=lambda r: (-r["last_activity"], r["conv_id"], r["path"]))
    return records


# ---------------------------------------------------------------------------
# check discovery + scanning


def _detect_rule(check: Mapping[str, Any]) -> str:
    detect = check.get("detect")
    return str(detect.get("rule") or "") if isinstance(detect, Mapping) else ""


def _supported(check: Mapping[str, Any]) -> bool:
    return (str(check.get("check_id") or "") in SUPPORTED_CHECK_IDS
            or _detect_rule(check) in SUPPORTED_RULES)


def _supported_checks(ws: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for check in review_checks.load_checks(ws):
        if not isinstance(check, Mapping) or not _supported(check):
            continue
        cid = str(check.get("check_id") or "")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        out.append(dict(check))
    return out


def _example(record: Mapping[str, Any], pair: Mapping[str, Any],
             result: Mapping[str, Any]) -> dict[str, Any]:
    reply = str(pair["reply"])
    return {
        "user_msg": pair["user_text"],
        "reply": reply,
        "user_chars": len(pair["user_text"]),
        "reply_chars": len(reply),
        "reply_sentences": int(review_checks._sentences(reply)),
        "reason": str(result.get("reason") or ""),
        "conv_id": record["conv_id"],
        "conversation_id": record["conv_id"],
        "message_id": pair["message_id"],
        "user_message_id": pair["user_message_id"],
        "title": record["title"],
        "at": pair["at"],
        "status": str(pair.get("status") or ""),
        "is_error": bool(pair.get("is_error")),
    }


def _scan(ws: Path, checks: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Scan each conversation once; newest conversations/messages fill examples first.

    ``overlong_reply`` prefers short-user hits (``user_chars <= SHORT_USER_MAX_CHARS``)
    over recency and only falls back to other hits when fewer than 3 short-user
    hits exist; all other checks keep strict newest-first selection.
    """
    results: dict[str, list[dict[str, Any]]] = {str(c.get("check_id")): [] for c in checks}
    if not results:
        return results
    overlong_cid = "overlong_reply" if "overlong_reply" in results else ""
    # For overlong examples prefer short-user + completed replies first (clear
    # "short question -> long answer" cases); failed/error bubbles and long-user
    # hits only fill remaining slots.
    overlong_short_good: list[dict[str, Any]] = []
    overlong_short_err: list[dict[str, Any]] = []
    overlong_other_good: list[dict[str, Any]] = []
    overlong_other_err: list[dict[str, Any]] = []

    def _overlong_needs_more() -> bool:
        return bool(overlong_cid) and len(overlong_short_good) < MAX_EXAMPLES

    def _done() -> bool:
        if _overlong_needs_more():
            return False
        return all(len(results[cid]) >= MAX_EXAMPLES
                   for cid in results if cid != overlong_cid)

    for record in _load_conversations(ws):
        if _done():
            break
        for pair in reversed(record["pairs"]):
            if _done():
                break
            for check in checks:
                cid = str(check.get("check_id"))
                if cid == overlong_cid:
                    # Keep scanning while fewer than 3 short-user completed hits
                    # exist so newer long-user/error hits cannot crowd them out.
                    if len(overlong_short_good) >= MAX_EXAMPLES:
                        continue
                elif len(results[cid]) >= MAX_EXAMPLES:
                    continue
                try:
                    res = review_checks.detect_for_check(
                        check,
                        user_msg=pair["user_text"],
                        reply=pair["reply"],
                        artifacts=pair["artifacts"],
                        recent_messages=pair["recent_messages"],
                    )
                except Exception:  # noqa: BLE001 - one noisy turn must not break the scan
                    continue
                if not res.get("hit"):
                    continue
                example = _example(record, pair, res)
                if cid == overlong_cid:
                    short = len(pair["user_text"]) <= SHORT_USER_MAX_CHARS
                    err = bool(pair.get("is_error"))
                    if short:
                        bucket = overlong_short_err if err else overlong_short_good
                    else:
                        bucket = overlong_other_err if err else overlong_other_good
                    if len(bucket) < MAX_EXAMPLES:
                        bucket.append(example)
                elif len(results[cid]) < MAX_EXAMPLES:
                    results[cid].append(example)
    if overlong_cid:
        results[overlong_cid] = (overlong_short_good + overlong_short_err
                                 + overlong_other_good + overlong_other_err)[:MAX_EXAMPLES]
    return results


# ---------------------------------------------------------------------------
# cache read/write/validation


def _rule_of(check: Mapping[str, Any]) -> str:
    return _detect_rule(check)


def _entry(check: Mapping[str, Any], examples: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "check_id": str(check.get("check_id") or ""),
        "name": str(check.get("name") or ""),
        "version": _int_version(check.get("version")),
        "rule": _rule_of(check),
        "examples": examples,
    }


def _public_checks(checks: Any) -> dict[str, dict[str, Any]]:
    """Normalise a checks mapping to exactly {check_id,name,version,rule,examples}."""
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(checks, Mapping):
        return out
    for key, entry in checks.items():
        if not isinstance(entry, Mapping):
            continue
        cid = str(entry.get("check_id") or key)
        out[cid] = {
            "check_id": cid,
            "name": str(entry.get("name") or ""),
            "version": _int_version(entry.get("version")),
            "rule": str(entry.get("rule") or ""),
            "examples": [dict(e) for e in (entry.get("examples") or [])
                         if isinstance(e, Mapping)],
        }
    return out


def _read_cache(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _cache_is_fresh(cache: Mapping[str, Any] | None, checks: list[dict[str, Any]],
                    ttl_seconds: float, now_ts: float) -> bool:
    """Fresh iff schema/timestamp ok, TTL not expired, and checks match exactly."""
    if not isinstance(cache, Mapping) or cache.get("schema_version") != SCHEMA_VERSION:
        return False
    generated_ts = _parse_ts(cache.get("generated_at"))
    if generated_ts is None:
        return False
    if now_ts - generated_ts > max(0.0, ttl_seconds):
        return False
    cached_checks = cache.get("checks")
    if not isinstance(cached_checks, Mapping):
        return False
    expected = {str(c.get("check_id")): c for c in checks}
    if set(cached_checks) != set(expected):
        return False
    for cid, check in expected.items():
        entry = cached_checks.get(cid)
        if not isinstance(entry, Mapping):
            return False
        if str(entry.get("check_id") or "") != cid:
            return False
        if _int_version(entry.get("version")) != _int_version(check.get("version")):
            return False
        if str(entry.get("rule") or "") != _rule_of(check):
            return False
        if str(entry.get("name") or "") != str(check.get("name") or ""):
            return False
        if not isinstance(entry.get("examples"), list):
            return False
    return True


def _write_cache(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _build_cache(ws: Path, checks: list[dict[str, Any]]) -> dict[str, Any]:
    results = _scan(ws, checks)
    checks_map = {str(c.get("check_id")): _entry(c, results.get(str(c.get("check_id")), []))
                  for c in checks}
    return {"schema_version": SCHEMA_VERSION, "generated_at": _now_iso(),
            "checks": checks_map}


# ---------------------------------------------------------------------------
# public API


def generate(workspace: str | Path, *, refresh: bool = False,
             ttl_seconds: float = DEFAULT_TTL_SECONDS) -> dict[str, Any]:
    """Return check examples, reading the cache on a hit and rebuilding otherwise.

    Response: ``{"generated_at", "cache": "hit"|"rebuilt", "checks": {...}, "total"}``.
    ``refresh=True`` forces a rebuild.  The cache is written atomically and only
    after scanning ``conversations/conv_*.json`` (never holdout).
    """
    ws = Path(workspace).expanduser().resolve()
    try:
        ttl = float(ttl_seconds)
    except (TypeError, ValueError):
        ttl = float(DEFAULT_TTL_SECONDS)
    path = cache_path(ws)
    with _REBUILD_LOCK:
        checks = _supported_checks(ws)
        if not refresh:
            cache = _read_cache(path)
            if _cache_is_fresh(cache, checks, ttl, time.time()):
                checks_map = _public_checks((cache or {}).get("checks"))
                return {
                    "generated_at": str((cache or {}).get("generated_at") or ""),
                    "cache": "hit",
                    "checks": checks_map,
                    "total": len(checks_map),
                }
        payload = _build_cache(ws, checks)
        _write_cache(path, payload)
        checks_map = _public_checks(payload["checks"])
        return {
            "generated_at": payload["generated_at"],
            "cache": "rebuilt",
            "checks": checks_map,
            "total": len(checks_map),
        }


def filter_payload(payload: Mapping[str, Any], check_id: str | None) -> dict[str, Any]:
    """Keep the response shape; optionally restrict ``checks`` to one check id."""
    wanted = str(check_id or "").strip()
    checks = dict(payload.get("checks") or {})
    if wanted:
        checks = {k: v for k, v in checks.items() if k == wanted}
    return {
        "generated_at": str(payload.get("generated_at") or ""),
        "cache": str(payload.get("cache") or ""),
        "checks": checks,
        "total": len(checks),
    }


__all__ = [
    "CACHE_REL", "DEFAULT_TTL_SECONDS", "MAX_EXAMPLES", "SCHEMA_VERSION",
    "SHORT_USER_MAX_CHARS", "SUPPORTED_CHECK_IDS", "SUPPORTED_RULES", "cache_path",
    "filter_payload", "generate",
]
