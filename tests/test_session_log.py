"""Tests for the append-only session log v1 and its pure projections.

Covered requirements (docs/spec/session_log.md):

1. create + append -> ordered, contiguous events and a correct header;
2. concurrent appends (two processes and two threads) never interleave lines
   and never duplicate a ``seq`` (flock + append-only write path);
3. projection: thinking -> done yields one bubble, terminal state wins;
4. projection: ``work/step`` grouped into the matching bubble, ``work/result``
   writes the terminal text exactly once;
5. corrupt log (hand-written seq gap) -> ``ERR_SESSION_CORRUPT``;
6. ``migrate_events(v1 -> v1)`` is the identity;
7. ``list_sessions`` returns ``[]`` for an empty workspace and rebuilds a
   missing index.
"""
from __future__ import annotations

import json
import multiprocessing
import threading
from pathlib import Path

import pytest

from partner.session import (
    BUBBLE_FIELDS,
    CURRENT_VERSION,
    ERR_SESSION_CORRUPT,
    ERR_SESSION_SCHEMA,
    SessionError,
    SessionEvent,
    SessionLog,
    chat_bubbles,
    migrate_events,
    model_messages,
    new_event,
    session_summary,
    validate_event,
    work_timeline,
)

TS = "2026-12-08T00:00:00.000Z"
SID = "sess_abcdef123456"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _event(
    seq: int,
    type: str,
    data: dict,
    *,
    actor: str = "system",
    ts: str = TS,
) -> dict:
    return new_event(
        session_id=SID, seq=seq, type=type, data=data, actor=actor, ts=ts
    ).to_dict()


def _raw_lines(log: SessionLog):
    return Path(log.log_path).read_text(encoding="utf-8").splitlines()


def _append_in_process(workspace: str, session_id: str, count: int, tag: str) -> bool:
    """Child-process worker: open the log and append ``count`` events."""
    session = SessionLog.open(workspace, session_id)
    for index in range(count):
        session.append(
            "error",
            {"code": "%s_%s" % (tag, index), "message": "concurrent append"},
            actor="system",
        )
    return True


# ---------------------------------------------------------------------------
# 1. create / append / read
# ---------------------------------------------------------------------------


def test_create_append_and_read(tmp_path):
    log = SessionLog.create(tmp_path, title="测试会话", model="deepseek-flash")

    assert log.session_id.startswith("sess_")
    assert len(log.session_id) == len("sess_") + 12
    assert log.version == CURRENT_VERSION == 1

    for index in range(3):
        seq = log.append(
            "message/user",
            {"message_id": "msg_%s" % index, "text": "hello %s" % index},
            actor="user",
        )
        assert seq == index + 2  # session/created already occupies seq 1

    events = log.events()
    assert [event["seq"] for event in events] == [1, 2, 3, 4]
    assert [event["type"] for event in events] == [
        "session/created",
        "message/user",
        "message/user",
        "message/user",
    ]
    assert [event["data"]["text"] for event in events[1:]] == [
        "hello 0",
        "hello 1",
        "hello 2",
    ]

    # read() alias, from_seq/limit slicing, iter_events
    assert log.read() == events
    assert [event["seq"] for event in log.events(from_seq=3)] == [3, 4]
    assert [event["seq"] for event in log.events(limit=2)] == [1, 2]
    assert [event["seq"] for event in log.iter_events()] == [1, 2, 3, 4]
    assert log.last_seq() == 4
    assert log.verify() is True

    # header.json
    header = json.loads(
        (Path(tmp_path) / "sessions" / log.session_id / "header.json").read_text(
            encoding="utf-8"
        )
    )
    assert header["v"] == 1
    assert header["session_id"] == log.session_id
    assert header["title"] == "测试会话"
    assert header["model"] == "deepseek-flash"
    assert header["created_at"]
    assert header["workspace"]
    assert header["app_version"]

    # one JSON object per raw line, no interleaving
    lines = _raw_lines(log)
    assert len(lines) == 4
    assert [json.loads(line)["seq"] for line in lines] == [1, 2, 3, 4]

    # index.json is maintained by create/append
    index = json.loads(
        (Path(tmp_path) / "sessions" / "index.json").read_text(encoding="utf-8")
    )
    assert isinstance(index, list) and len(index) == 1
    assert index[0]["session_id"] == log.session_id
    assert index[0]["title"] == "测试会话"
    assert index[0]["last_seq"] == 4
    assert index[0]["events"] == 4

    # reopening goes through header + verify
    reopened = SessionLog.open(tmp_path, log.session_id)
    assert reopened.session_id == log.session_id
    assert reopened.events() == events


def test_append_validation_and_update_title(tmp_path):
    log = SessionLog.create(tmp_path, title="旧标题")
    with pytest.raises(SessionError) as excinfo:
        log.append("not/a/type", {"x": 1})
    assert excinfo.value.code == ERR_SESSION_SCHEMA
    with pytest.raises(SessionError):
        log.append("error", ["not", "a", "dict"])  # type: ignore[arg-type]

    seq = log.update_title("新标题")
    assert seq == 2
    last = log.events()[-1]
    assert last["type"] == "session/title"
    assert last["data"]["title"] == "新标题"
    assert log.header["title"] == "新标题"

    sessions = SessionLog.list_sessions(tmp_path)
    assert len(sessions) == 1
    assert sessions[0]["title"] == "新标题"


def test_open_missing_session(tmp_path):
    with pytest.raises(SessionError) as excinfo:
        SessionLog.open(tmp_path, "sess_doesnotexist")
    assert excinfo.value.code == "ERR_SESSION_NOT_FOUND"


# ---------------------------------------------------------------------------
# 2. concurrent appends
# ---------------------------------------------------------------------------


def test_concurrent_process_appends(tmp_path):
    log = SessionLog.create(tmp_path, title="并发-进程")
    session_id = log.session_id

    if "fork" in multiprocessing.get_all_start_methods():
        context = multiprocessing.get_context("fork")
    else:  # pragma: no cover - Windows fallback
        context = multiprocessing.get_context("spawn")

    processes = [
        context.Process(
            target=_append_in_process, args=(str(tmp_path), session_id, 10, "p%s" % tag)
        )
        for tag in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(60)
        assert process.exitcode == 0

    reopened = SessionLog.open(tmp_path, session_id)
    events = reopened.events()
    assert len(events) == 21  # session/created + 2 x 10
    assert [event["seq"] for event in events] == list(range(1, 22))
    assert reopened.verify() is True

    # no interleaved / partial lines
    lines = _raw_lines(reopened)
    assert len(lines) == 21
    assert all(json.loads(line)["seq"] == index + 1 for index, line in enumerate(lines))


def test_concurrent_thread_appends(tmp_path):
    log = SessionLog.create(tmp_path, title="并发-线程")
    session_id = log.session_id
    failures = []

    def worker(tag: int) -> None:
        try:
            session = SessionLog.open(tmp_path, session_id)
            for index in range(10):
                session.append(
                    "error",
                    {"code": "t%s_%s" % (tag, index), "message": "thread append"},
                )
        except Exception as exc:  # pragma: no cover - only on failure
            failures.append(exc)

    threads = [threading.Thread(target=worker, args=(tag,)) for tag in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert failures == []

    events = log.events()
    assert len(events) == 21
    seqs = [event["seq"] for event in events]
    assert seqs == list(range(1, 22))
    assert len(set(seqs)) == len(seqs)
    assert log.verify() is True


# ---------------------------------------------------------------------------
# 3. projection: thinking -> done
# ---------------------------------------------------------------------------


def test_projection_thinking_then_done_single_bubble():
    events = [
        _event(
            1,
            "message/assistant",
            {"message_id": "msg_1", "text": "思考中", "status": "thinking"},
            actor="assistant",
        ),
        _event(
            2,
            "message/assistant",
            {"message_id": "msg_1", "text": "最终答案", "status": "done"},
            actor="assistant",
        ),
    ]
    bubbles = chat_bubbles(events)
    assert len(bubbles) == 1
    bubble = bubbles[0]
    assert bubble["message_id"] == "msg_1"
    assert bubble["role"] == "assistant"
    assert bubble["status"] == "done"
    assert bubble["text"] == "最终答案"
    assert set(bubble) == set(BUBBLE_FIELDS)
    assert bubble["steps"] == []
    assert bubble["artifacts"] == []

    assert model_messages(events) == [{"role": "assistant", "content": "最终答案"}]


def test_projection_update_after_terminal_is_corrupt():
    events = [
        _event(
            1,
            "message/assistant",
            {"message_id": "msg_1", "text": "答案", "status": "done"},
            actor="assistant",
        ),
        _event(
            2,
            "message/assistant",
            {"message_id": "msg_1", "text": "又一条", "status": "done"},
            actor="assistant",
        ),
    ]
    with pytest.raises(SessionError) as excinfo:
        chat_bubbles(events)
    assert excinfo.value.code == ERR_SESSION_CORRUPT

    # error is terminal too
    events = [
        _event(
            1,
            "message/assistant",
            {"message_id": "msg_2", "text": "失败", "status": "error"},
            actor="assistant",
        ),
        _event(
            2,
            "message/assistant",
            {"message_id": "msg_2", "text": "迟到的思考", "status": "thinking"},
            actor="assistant",
        ),
    ]
    with pytest.raises(SessionError) as excinfo:
        chat_bubbles(events)
    assert excinfo.value.code == ERR_SESSION_CORRUPT


def test_projection_model_messages_excludes_thinking():
    events = [
        _event(1, "message/user", {"message_id": "msg_u", "text": "问题"}, actor="user"),
        _event(
            2,
            "message/assistant",
            {"message_id": "msg_a", "text": "思考", "status": "thinking"},
            actor="assistant",
        ),
        _event(
            3,
            "message/assistant",
            {"message_id": "msg_a", "text": "答案", "status": "done"},
            actor="assistant",
        ),
    ]
    assert model_messages(events) == [
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "答案"},
    ]
    assert [bubble["message_id"] for bubble in chat_bubbles(events)] == [
        "msg_u",
        "msg_a",
    ]


# ---------------------------------------------------------------------------
# 4. projection: work steps / result
# ---------------------------------------------------------------------------


def test_projection_work_steps_and_result():
    events = [
        _event(1, "message/user", {"message_id": "msg_u", "text": "查蛋白"}, actor="user"),
        _event(
            2,
            "message/assistant",
            {"message_id": "msg_a", "text": "开始", "status": "thinking"},
            actor="assistant",
        ),
        _event(
            3,
            "work/started",
            {"message_id": "msg_a", "job_id": "job_1", "mode": "research", "request": "查"},
            actor="worker",
        ),
        _event(
            4,
            "work/step",
            {
                "message_id": "msg_a",
                "job_id": "job_1",
                "step": 1,
                "label": "检索 PubMed",
                "detail": "PD-L1",
                "at": "2026-12-08T00:00:01.000Z",
            },
            actor="worker",
        ),
        _event(
            5,
            "work/step",
            {"message_id": "msg_a", "job_id": "job_1", "step": 2, "label": "整理证据"},
            actor="worker",
        ),
        _event(
            6,
            "message/assistant",
            {"message_id": "msg_a", "text": "初稿", "status": "done"},
            actor="assistant",
        ),
        _event(
            7,
            "work/result",
            {
                "message_id": "msg_a",
                "job_id": "job_1",
                "status": "done",
                "summary": "最终结论",
                "artifacts": [{"name": "report.pdf", "url": "/a/report.pdf", "size_bytes": 12}],
                "elapsed_seconds": 12.5,
            },
            actor="worker",
        ),
    ]

    bubbles = chat_bubbles(events)
    assert [bubble["message_id"] for bubble in bubbles] == ["msg_u", "msg_a"]
    user_bubble, work_bubble = bubbles
    assert user_bubble["role"] == "user"
    assert user_bubble["kind"] == "message"

    assert work_bubble["message_id"] == "msg_a"
    assert work_bubble["role"] == "assistant"
    assert work_bubble["kind"] == "work"
    assert work_bubble["status"] == "done"
    assert work_bubble["job_id"] == "job_1"
    # work/result writes the terminal text exactly once (summary wins)
    assert work_bubble["text"] == "最终结论"
    assert work_bubble["elapsed_seconds"] == 12.5
    assert work_bubble["artifacts"] == [
        {"name": "report.pdf", "url": "/a/report.pdf", "size_bytes": 12}
    ]
    assert work_bubble["steps"] == [
        {
            "ts": "2026-12-08T00:00:01.000Z",
            "label": "检索 PubMed",
            "detail": "PD-L1",
            "step": 1,
        },
        {"ts": TS, "label": "整理证据", "detail": None, "step": 2},
    ]

    assert model_messages(events) == [
        {"role": "user", "content": "查蛋白"},
        {"role": "assistant", "content": "最终结论"},
    ]

    timeline = work_timeline(events, "job_1")
    assert [step["label"] for step in timeline] == ["检索 PubMed", "整理证据"]
    assert work_timeline(events, "other_job") == []


def test_projection_session_summary():
    events = [
        _event(1, "session/created", {"title": "旧标题", "model": "m"}),
        _event(2, "message/user", {"message_id": "msg_u", "text": "问题"}, actor="user"),
        _event(
            3,
            "message/assistant",
            {"message_id": "msg_a", "text": "答案", "status": "done"},
            actor="assistant",
        ),
        _event(4, "session/title", {"title": "新标题"}, actor="user", ts="2026-12-08T00:00:09.000Z"),
    ]
    summary = session_summary(events)
    assert summary == {
        "title": "新标题",
        "last_message": "答案",
        "updated_at": "2026-12-08T00:00:09.000Z",
        "message_count": 2,
    }


# ---------------------------------------------------------------------------
# 5. corruption detection
# ---------------------------------------------------------------------------


def test_verify_detects_seq_gap(tmp_path):
    log = SessionLog.create(tmp_path, title="损坏")
    log.append("message/user", {"message_id": "msg_1", "text": "hi"}, actor="user")
    assert log.verify() is True

    bad_event = {
        "v": 1,
        "seq": 5,  # expected 3 -> gap
        "ts": TS,
        "session_id": log.session_id,
        "type": "error",
        "actor": "system",
        "data": {"code": "manual", "message": "hand-written corruption"},
    }
    with open(log.log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(bad_event) + "\n")

    with pytest.raises(SessionError) as excinfo:
        log.verify()
    assert excinfo.value.code == ERR_SESSION_CORRUPT

    # open() verifies too and must refuse the corrupt log
    with pytest.raises(SessionError) as excinfo:
        SessionLog.open(tmp_path, log.session_id)
    assert excinfo.value.code == ERR_SESSION_CORRUPT


def test_verify_detects_unparseable_line(tmp_path):
    log = SessionLog.create(tmp_path, title="坏行")
    with open(log.log_path, "a", encoding="utf-8") as handle:
        handle.write("{not valid json}\n")
    with pytest.raises(SessionError) as excinfo:
        log.verify()
    assert excinfo.value.code == ERR_SESSION_CORRUPT


def test_verify_detects_unknown_type(tmp_path):
    log = SessionLog.create(tmp_path, title="坏类型")
    bad_event = {
        "v": 1,
        "seq": 2,
        "ts": TS,
        "session_id": log.session_id,
        "type": "not/an/event",
        "data": {},
    }
    with open(log.log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(bad_event) + "\n")
    with pytest.raises(SessionError) as excinfo:
        log.verify()
    assert excinfo.value.code == ERR_SESSION_CORRUPT


# ---------------------------------------------------------------------------
# 6. migration
# ---------------------------------------------------------------------------


def test_migrate_v1_identity():
    events = [
        _event(1, "session/created", {"title": "t"}),
        _event(2, "message/user", {"message_id": "m", "text": "x"}, actor="user"),
    ]
    result = migrate_events(events, 1, 1)
    assert result == events
    assert result is not events
    assert result[0] is not events[0]
    assert result[0]["data"] is not events[0]["data"]


def test_migrate_rejects_unsupported_versions():
    events = [_event(1, "session/created", {"title": "t"})]
    with pytest.raises(SessionError) as excinfo:
        migrate_events(events, 1, 2)
    assert excinfo.value.code == ERR_SESSION_SCHEMA
    with pytest.raises(SessionError) as excinfo:
        migrate_events(events, 0, 1)
    assert excinfo.value.code == ERR_SESSION_SCHEMA


# ---------------------------------------------------------------------------
# 7. list_sessions
# ---------------------------------------------------------------------------


def test_list_sessions_empty_workspace(tmp_path):
    assert SessionLog.list_sessions(tmp_path) == []
    assert SessionLog.list_sessions(tmp_path / "not-created") == []


def test_list_sessions_and_index_rebuild(tmp_path):
    first = SessionLog.create(tmp_path, title="A")
    second = SessionLog.create(tmp_path, title="B")
    second.append("message/user", {"message_id": "m", "text": "x"}, actor="user")

    sessions = SessionLog.list_sessions(tmp_path)
    assert {entry["session_id"] for entry in sessions} == {
        first.session_id,
        second.session_id,
    }
    by_id = {entry["session_id"]: entry for entry in sessions}
    assert by_id[first.session_id]["title"] == "A"
    assert by_id[second.session_id]["last_seq"] == 2
    assert by_id[second.session_id]["events"] == 2

    # delete the index: the next listing must rebuild it from the directories
    (Path(tmp_path) / "sessions" / "index.json").unlink()
    rebuilt = SessionLog.list_sessions(tmp_path)
    assert {entry["session_id"] for entry in rebuilt} == {
        first.session_id,
        second.session_id,
    }
    assert (Path(tmp_path) / "sessions" / "index.json").exists()


# ---------------------------------------------------------------------------
# event model
# ---------------------------------------------------------------------------


def test_session_event_roundtrip():
    event = new_event(
        session_id=SID,
        seq=7,
        type="work/step",
        data={"message_id": "m", "label": "step"},
        actor="worker",
        parent_seq=6,
    )
    payload = event.to_dict()
    assert payload["v"] == 1
    assert payload["seq"] == 7
    assert payload["parent_seq"] == 6
    restored = SessionEvent.from_dict(payload)
    assert restored.to_dict() == payload
    assert restored.type == "work/step"
    assert restored.actor == "worker"
    stored = json.loads(json.dumps(payload))  # JSON serialisable
    assert stored == payload


def test_validate_event():
    valid = _event(1, "session/created", {"title": "t"})
    assert validate_event(valid) == []

    assert validate_event(None) == ["event must be a JSON object"]

    missing = dict(valid)
    missing.pop("ts")
    assert any("ts" in error for error in validate_event(missing))

    assert any("seq" in error for error in validate_event(dict(valid, seq=0)))
    assert any("seq" in error for error in validate_event(dict(valid, seq=True)))
    assert any(
        "type" in error for error in validate_event(dict(valid, type="nope"))
    )
    assert any(
        "ts" in error for error in validate_event(dict(valid, ts="not-a-time"))
    )
    assert any(
        "session_id" in error
        for error in validate_event(dict(valid, session_id="bad"))
    )
    assert any(
        "parent_seq" in error
        for error in validate_event(dict(valid, parent_seq=-1))
    )
    assert any(
        "actor" in error for error in validate_event(dict(valid, actor="robot"))
    )
    assert any(
        "unknown" in error for error in validate_event(dict(valid, extra=1))
    )
