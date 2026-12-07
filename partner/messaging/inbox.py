"""Inbound message queue (file-backed, cross-process safe).

The web submit path writes each inbound message here on the fast path and the
MessageAgent thread consumes it asynchronously, so the submission path is
never blocked by LLM calls.  Files are the transport because the instance
host and the message thread share the same process, while the engine
worker may also read the queue for engine scheduling.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

INBOX_REL = "state/application/inbox"
SIGNAL_NAME = ".signal"


def _inbox_dir(root: str | os.PathLike) -> Path:
    return Path(root) / INBOX_REL


def _touch_signal(root: str | os.PathLike) -> None:
    try:
        signal = _inbox_dir(root) / SIGNAL_NAME
        signal.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def write_message(
    root: str | os.PathLike,
    *,
    msg_id: str,
    channel: str,
    sender_id: str,
    sender_name: str,
    text: str,
    attachments: list[dict],
    persona_hint: str,
    received_at: str = "",
) -> Path:
    """Atomically persist one inbound message and touch the wake signal."""
    directory = _inbox_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    safe_id = str(msg_id or uuid.uuid4().hex)
    row = {
        "msg_id": safe_id,
        "channel": channel,
        "sender_id": str(sender_id or ""),
        "sender_name": str(sender_name or "用户"),
        "text": str(text or ""),
        "attachments": list(attachments or []),
        "persona_hint": str(persona_hint or ""),
        "received_at": received_at or time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
    }
    target = directory / f"msg_{safe_id}.json"
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)
    _touch_signal(root)
    return target


def _norm_msg_id(safe_id: str) -> str:
    """Normalise an inbox msg id to the canonical file stem.

    Different callers have historically passed msg_id with or without a
    leading ``msg_`` prefix (e.g. ``msg_SIM_USER_x`` vs ``SIM_USER_x``).
    mark_done/bump_retry must always derive the same file name as
    write_message did, otherwise a consumed message never matches its done
    marker and is re-processed forever (83p storm root cause, 2026-10-26).
    """
    s = str(safe_id or "").strip()
    while s.startswith("msg_"):
        s = s[4:]
    return s


def read_pending(root: str | os.PathLike, *, persona_hint: str = "") -> list[dict]:
    """Return unconsumed inbox messages (msg_*.json with no .done marker),
    oldest first.  ``persona_hint`` filters when given."""
    directory = _inbox_dir(root)
    if not directory.exists():
        return []
    # done 集合同时收录 文件名stem、去 msg_ 前缀、双前缀 三种形态，兼容
    # 历史上 mark_done 用带前缀 msg_id 写出的 done 文件（如
    # msg_msg_xxx.done.json），保证消费过的一次性消掉，绝不重放。
    done = set()
    for p in directory.glob("msg_*.done.json"):
        stem = p.name[:-len(".done.json")]
        done.add(stem)
        if stem.startswith("msg_"):
            done.add(stem[4:])
            done.add("msg_" + stem[4:])
    rows: list[dict] = []
    for path in sorted(directory.glob("msg_*.json")):
        # glob 会同时匹配 msg_xxx.json 与 msg_xxx.done.json；跳过 done 文件自身，
        # 避免把完成标记当待处理消息（done 文件没有 persona_hint/text 字段）。
        # 同时跳过历史误产生的 ``msg_xxx.json.done.json`` 变体（以 .json 结尾，
        # 但内容是 done 标记，不是待处理消息）。
        if path.name.endswith(".done.json"):
            continue
        if path.stem in done:
            continue
        norm = _norm_msg_id(path.stem)
        if norm in done or ("msg_" + norm) in done:
            continue
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            continue
        if persona_hint and str(row.get("persona_hint") or "") != persona_hint:
            continue
        row["_path"] = str(path)
        row["_retry"] = int(row.get("retry_count") or 0)
        rows.append(row)
    return rows


def bump_retry(root: str | os.PathLike, msg_id: str) -> int:
    """Increment a message's retry_count in place (failed processing is kept
    for retry instead of being marked done).  Returns the new retry count."""
    directory = _inbox_dir(root)
    safe_id = _norm_msg_id(msg_id)
    if not safe_id:
        return 0
    target = directory / f"msg_{safe_id}.json"
    if not target.exists():
        return 0
    try:
        row = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        row = {}
    row["retry_count"] = int(row.get("retry_count") or 0) + 1
    row["last_error_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)
    return int(row["retry_count"])


def mark_done(root: str | os.PathLike, msg_id: str, *, outcome: str, detail: str = "") -> None:
    """Record the processing outcome next to the message (kept for audit)."""
    directory = _inbox_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    safe_id = _norm_msg_id(msg_id)
    if not safe_id:
        return
    row = {
        "msg_id": safe_id,
        "outcome": outcome,
        "detail": str(detail or "")[:4000],
        "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
    }
    target = directory / f"msg_{safe_id}.done.json"
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def pending_count(root: str | os.PathLike) -> int:
    return len(read_pending(root))


def drain_all(root: str | os.PathLike) -> int:
    """Remove consumed done markers and stale signal; return pending count."""
    directory = _inbox_dir(root)
    if not directory.exists():
        return 0
    try:
        (directory / SIGNAL_NAME).unlink(missing_ok=True)
    except OSError:
        pass
    return pending_count(root)


__all__ = ["write_message", "read_pending", "mark_done", "bump_retry",
           "pending_count", "drain_all"]
