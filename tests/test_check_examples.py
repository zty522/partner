"""2026-12-17 round 3: real check examples (lazy cache + GET /api/improve/check-examples).

Covers:
* examples built from ``conversations/conv_*.json`` with the SAME heuristics as
  ``review_checks.detect_for_check``: user message, full reply, stats, source ids;
* overlong_reply short-user preference (user_chars <= 80) with fallback;
* repeated_confirmation + premature_stop synthetic fixtures, malformed/noisy
  conversations, bubble.final_text fallback, limit 3 + newest preference;
* cache hit / TTL expiry / refresh=1 / check version+rule+set invalidation,
  atomic cache file, holdout never scanned, no user-data mutation;
* API contract: 401 without session, exact response schema, check_id filter.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_RULES = Path(__file__).resolve().parents[1] / "rules"
EXAMPLE_KEYS = {
    "user_msg", "reply", "user_chars", "reply_chars", "reply_sentences", "reason",
    "conv_id", "conversation_id", "message_id", "user_message_id", "title", "at",
    "status", "is_error",
}
CHECK_KEYS = {"check_id", "name", "version", "rule", "examples"}
RESPONSE_KEYS = {"generated_at", "cache", "checks", "total"}


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "checks.json").write_text((REPO_RULES / "checks.json").read_text(encoding="utf-8"),
                                       encoding="utf-8")
    (rules / "protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}),
                                         encoding="utf-8")
    monkeypatch.setenv("PARTNER_RULES_DIR", str(rules))
    (tmp_path / "conversations").mkdir()
    return tmp_path


@pytest.fixture()
def web(ws, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(ws))
    from partner.web.app import create_app

    app = create_app(workspace_root=str(ws))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return SimpleNamespace(app=app, client=client, workspace=ws)


# ---------------------------------------------------------------- helpers


def _write_conv(ws, cid, messages, *, title="", updated_at=None):
    payload = {"conversation_id": cid, "title": title or f"标题 {cid}", "messages": messages}
    if updated_at is not None:
        payload["updated_at"] = updated_at
    path = ws / "conversations" / f"{cid}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _msg(mid, role, text="", ts="", **extra):
    row = {"message_id": mid, "role": role, "text": text, "ts": ts}
    row.update(extra)
    return row


def _long(marker: str, width: int = 1500) -> str:
    # Multi-sentence reply longer than 1400 chars → overlong hit by length while
    # staying "adequate" for too_brief (>=3 sentences and >=110 chars).
    return f"{marker}。这是第一句说明。这是第二句说明。" + ("长" * width)


def _checks_json(ws):
    return json.loads((ws / "rules/checks.json").read_text(encoding="utf-8"))


def _save_checks(ws, data):
    (ws / "rules/checks.json").write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                           encoding="utf-8")


def _overlong_examples(payload):
    return payload["checks"]["overlong_reply"]["examples"]


# ---------------------------------------------------------------- fields & stats


def test_examples_have_full_reply_stats_and_source_ids(ws):
    from partner.evolution import check_examples, review_checks

    reply = _long("长回答")
    _write_conv(ws, "conv_overlong", [
        _msg("u1", "user", "1+1 等于几？", "2026-12-16T10:00:00+00:00"),
        _msg("a1", "assistant", reply, "2026-12-16T10:00:05+00:00"),
    ], title="长回答样例", updated_at="2026-12-16T10:00:05+00:00")
    before = (ws / "conversations/conv_overlong.json").read_bytes()

    payload = check_examples.generate(ws)
    assert set(payload) == RESPONSE_KEYS
    assert payload["cache"] == "rebuilt"
    assert payload["total"] == len(payload["checks"]) == 8
    assert set(payload["checks"]) == {
        "misattached_artifact", "missing_attachment", "missing_confirmation",
        "too_brief_reply", "unnecessary_clarification", "overlong_reply",
        "premature_stop", "repeated_confirmation",
    }
    for cid, entry in payload["checks"].items():
        assert set(entry) == CHECK_KEYS, cid
        assert entry["check_id"] == cid and entry["name"]
        assert isinstance(entry["examples"], list)

    checks = {c["check_id"]: c for c in review_checks.load_checks(ws)}
    entry = payload["checks"]["overlong_reply"]
    assert entry["name"] == checks["overlong_reply"]["name"]
    assert entry["version"] == int(checks["overlong_reply"].get("version") or 0)
    assert entry["rule"] == checks["overlong_reply"]["detect"]["rule"]
    assert len(entry["examples"]) == 1
    ex = entry["examples"][0]
    assert set(ex) == EXAMPLE_KEYS
    assert ex["user_msg"] == "1+1 等于几？"
    assert ex["reply"] == reply and len(ex["reply"]) == len(reply)  # full reply, not truncated
    assert ex["user_chars"] == len("1+1 等于几？")
    assert ex["reply_chars"] == len(reply) > 1400
    assert ex["reply_sentences"] == review_checks._sentences(reply) == 4
    assert ex["reason"] == f"len={len(reply)}, sentences=4"
    assert ex["conv_id"] == ex["conversation_id"] == "conv_overlong"
    assert ex["message_id"] == "a1" and ex["user_message_id"] == "u1"
    assert ex["title"] == "长回答样例"
    assert ex["at"] == "2026-12-16T10:00:05+00:00"

    # No hits for the other checks → explicit empty list (UI shows 暂无已发现样例).
    for cid in ("too_brief_reply", "premature_stop", "repeated_confirmation",
                "missing_confirmation", "missing_attachment", "misattached_artifact",
                "unnecessary_clarification"):
        assert payload["checks"][cid]["examples"] == [], cid

    # Cache file written with the documented schema; conversations untouched.
    cache_file = ws / "share/review/check_examples.json"
    assert cache_file.is_file()
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    assert set(cached) == {"schema_version", "generated_at", "checks"}
    assert cached["schema_version"] == 1
    assert cached["generated_at"] == payload["generated_at"]
    assert set(cached["checks"]) == set(payload["checks"])
    for cid, c_entry in cached["checks"].items():
        assert set(c_entry) == CHECK_KEYS
        assert c_entry["check_id"] == cid
        for item in c_entry["examples"]:
            assert set(item) == EXAMPLE_KEYS
    assert (ws / "conversations/conv_overlong.json").read_bytes() == before


# ---------------------------------------------------------------- selection: overlong


def test_overlong_prefers_short_user_examples_and_limit_three_newest(ws):
    from partner.evolution import check_examples

    # Older short-user hits (short user question → long reply).
    for day, cid, marker in ((10, "conv_short_1", "SHORT_1"), (11, "conv_short_2", "SHORT_2"),
                             (12, "conv_short_3", "SHORT_3")):
        _write_conv(ws, cid, [
            _msg("u_" + marker, "user", "1+1 等于几？", f"2026-12-{day:02d}T10:00:00+00:00"),
            _msg("a_" + marker, "assistant", _long(marker), f"2026-12-{day:02d}T10:00:05+00:00"),
        ], updated_at=f"2026-12-{day:02d}T10:00:05+00:00")
    # Newest short-user hit has two long replies; newer turn must come first.
    _write_conv(ws, "conv_short_new", [
        _msg("u5A", "user", "问题A", "2026-12-14T10:00:00+00:00"),
        _msg("a5A", "assistant", _long("MARK_5A"), "2026-12-14T10:00:05+00:00"),
        _msg("u5B", "user", "问题B", "2026-12-14T10:01:00+00:00"),
        _msg("a5B", "assistant", _long("MARK_5B"), "2026-12-14T10:01:05+00:00"),
    ], updated_at="2026-12-14T10:01:05+00:00")
    # Newest conversation overall, but the user question is long (>80 chars):
    # it must NOT crowd out short-user examples.
    _write_conv(ws, "conv_long_user", [
        _msg("uL", "user", "请" * 200, "2026-12-25T10:00:00+00:00"),
        _msg("aL", "assistant", _long("LONG_USER"), "2026-12-25T10:00:05+00:00"),
    ], updated_at="2026-12-25T10:00:05+00:00")
    # Newest short-user hit is a failed bubble: prefer completed replies for
    # overlong examples, so it must not take a slot from completed hits.
    _write_conv(ws, "conv_short_err", [
        _msg("uE", "user", "1+1 等于几？", "2026-12-26T10:00:00+00:00", status="error"),
        _msg("aE", "assistant", _long("SHORT_ERR"), "2026-12-26T10:00:05+00:00", status="error"),
    ], updated_at="2026-12-26T10:00:05+00:00")
    # Recency fallback via last message ts when updated_at is absent.
    _write_conv(ws, "conv_short_ts", [
        _msg("u6", "user", "1+1 等于几？", "2026-12-20T10:00:00+00:00"),
        _msg("a6", "assistant", _long("MARK_6"), "2026-12-20T10:00:05+00:00"),
    ])

    payload = check_examples.generate(ws, refresh=True)
    examples = _overlong_examples(payload)
    assert len(examples) == 3
    assert [e["message_id"] for e in examples] == ["a6", "a5B", "a5A"]
    assert [e["conv_id"] for e in examples] == ["conv_short_ts", "conv_short_new", "conv_short_new"]
    # newest short-user across conversations (Dec 20) first, then newest conv (Dec 14),
    # within-conversation newest turn first; the Dec 25 long-user hit and older hits drop.
    for ex in examples:
        assert ex["user_chars"] <= check_examples.SHORT_USER_MAX_CHARS
    joined = "\n".join(e["reply"] for e in examples)
    assert "LONG_USER" not in joined and "SHORT_1" not in joined and "SHORT_3" not in joined
    assert "SHORT_ERR" not in joined
    assert all(e["is_error"] is False for e in examples)


def test_overlong_short_preference_falls_back_to_other_hits(ws):
    from partner.evolution import check_examples

    # Exactly SHORT_USER_MAX_CHARS (80) qualifies as short; 81 does not.
    _write_conv(ws, "conv_short_80", [
        _msg("u80", "user", "问" * 80, "2026-12-01T10:00:00+00:00"),
        _msg("a80", "assistant", _long("SHORT_80"), "2026-12-01T10:00:05+00:00"),
    ], updated_at="2026-12-01T10:00:05+00:00")
    _write_conv(ws, "conv_81", [
        _msg("u81", "user", "问" * 81, "2026-12-10T10:00:00+00:00"),
        _msg("a81", "assistant", _long("LONG_81"), "2026-12-10T10:00:05+00:00"),
    ], updated_at="2026-12-10T10:00:05+00:00")
    _write_conv(ws, "conv_200", [
        _msg("u200", "user", "问" * 200, "2026-12-11T10:00:00+00:00"),
        _msg("a200", "assistant", _long("LONG_200"), "2026-12-11T10:00:05+00:00"),
    ], updated_at="2026-12-11T10:00:05+00:00")

    payload = check_examples.generate(ws, refresh=True)
    examples = _overlong_examples(payload)
    assert len(examples) == 3
    # one short-user hit is placed first even though it is the oldest; the two
    # remaining slots fall back to other hits newest-first.
    assert [e["message_id"] for e in examples] == ["a80", "a200", "a81"]
    assert examples[0]["user_chars"] == 80
    assert [e["reply_chars"] > 1400 for e in examples] == [True, True, True]


# ---------------------------------------------------------------- selection: other checks


def test_repeated_confirmation_example_from_synthetic_thread(ws):
    """Zero real hits is fine, but the detector/fixture path must produce an example."""
    from partner.evolution import check_examples

    reply = ("好的，我已收到你上一轮的确认，知道你已经同意按原计划继续推进。"
             "为了避免返工，我再和你确认一次：是否按原计划继续执行，还是需要调整范围或顺序？"
             "确认后我会立刻开始处理，并在完成后把结果、证据和剩余风险一起告诉你。"
             "我会在完成后第一时间通知你。")
    _write_conv(ws, "conv_repeat", [
        _msg("u1", "user", "确认", "2026-12-16T11:00:00+00:00"),
        _msg("a1", "assistant", reply, "2026-12-16T11:00:05+00:00"),
    ], title="重复确认样例", updated_at="2026-12-16T11:00:05+00:00")
    # Not a repeated-confirmation case: the user never sent a confirm-only turn.
    _write_conv(ws, "conv_not_repeat", [
        _msg("u2", "user", "请帮我删除桌面上的临时文件", "2026-12-15T11:00:00+00:00"),
        _msg("a2", "assistant", "是否确认删除？确认后我再执行。", "2026-12-15T11:00:05+00:00"),
    ], updated_at="2026-12-15T11:00:05+00:00")

    payload = check_examples.generate(ws, refresh=True)
    examples = payload["checks"]["repeated_confirmation"]["examples"]
    assert len(examples) == 1
    ex = examples[0]
    assert ex["conv_id"] == "conv_repeat" and ex["message_id"] == "a1"
    assert ex["user_msg"] == "确认" and ex["reply"] == reply
    assert ex["reason"] == "previous user turn already confirmed; reply asks again"
    assert ex["reply_sentences"] >= 3 and ex["reply_chars"] >= 110
    assert ex["user_chars"] == 2
    assert "conv_not_repeat" not in [e["conv_id"] for e in examples]


def test_premature_stop_examples_are_sensible(ws):
    from partner.evolution import check_examples

    user = ("请帮我完成两件事：1. 读取当前工作区的配置文件并核对字段；"
            "2. 根据配置生成一份完整的报告。请严格按顺序执行，完成后告诉我结果与依据。")
    assert len(user) >= 60
    _write_conv(ws, "conv_ps_hit", [
        _msg("u1", "user", user, "2026-12-16T12:00:00+00:00"),
        _msg("a1", "assistant", "第一步已经读取了配置。先停在这里，等你确认后我再继续生成报告。",
             "2026-12-16T12:00:05+00:00"),
    ], updated_at="2026-12-16T12:00:05+00:00")
    _write_conv(ws, "conv_ps_miss", [
        _msg("u2", "user", user, "2026-12-16T12:10:00+00:00"),
        _msg("a2", "assistant", "两件事都已完成：配置已读取，报告已生成并回读校验通过。",
             "2026-12-16T12:10:05+00:00"),
    ], updated_at="2026-12-16T12:10:05+00:00")

    payload = check_examples.generate(ws, refresh=True)
    examples = payload["checks"]["premature_stop"]["examples"]
    assert [e["conv_id"] for e in examples] == ["conv_ps_hit"]
    ex = examples[0]
    assert ex["user_msg"] == user and ex["user_chars"] == len(user)
    assert ex["reply"].startswith("第一步") and "先停在这里" in ex["reply"]
    assert ex["reply_sentences"] == 2 and ex["reason"] == "multi-step request + stop/next-step phrasing"


def test_quiet_conversation_yields_no_examples(ws):
    from partner.evolution import check_examples

    reply = ("今天晴到多云，气温大约 18 到 24 度，风力不大，适合正常出行。"
             "上午阳光比较充足，中午体感会偏暖，傍晚以后气温回落比较明显。"
             "出门穿一件薄外套就够了，如果打算待到晚上，可以再带一件稍厚的外套备用。"
             "整体来看，今天适合安排户外活动。")
    _write_conv(ws, "conv_quiet", [
        _msg("u1", "user", "今天天气怎么样？", "2026-12-16T13:00:00+00:00"),
        _msg("a1", "assistant", reply, "2026-12-16T13:00:05+00:00"),
    ], updated_at="2026-12-16T13:00:05+00:00")

    payload = check_examples.generate(ws, refresh=True)
    for cid, entry in payload["checks"].items():
        assert entry["examples"] == [], cid


# ---------------------------------------------------------------- malformed / bubble / holdout


def test_malformed_noisy_conversations_and_bubble_fallback(ws):
    from partner.evolution import check_examples

    bubble_reply = _long("BUBBLE_FALLBACK")
    _write_conv(ws, "conv_bubble", [
        _msg("u1", "user", "1+1 等于几？", "2026-12-16T14:00:00+00:00"),
        {"message_id": "a1", "role": "assistant", "text": "", "ts": "2026-12-16T14:00:05+00:00",
         "bubble": {"final_text": bubble_reply}},
    ], updated_at="2026-12-16T14:00:05+00:00")
    _write_conv(ws, "conv_short", [
        _msg("u2", "user", "请解释一下这个概念。", "2026-12-15T14:00:00+00:00"),
        _msg("a2", "assistant", "它用于把问题拆成可验证步骤。", "2026-12-15T14:00:05+00:00"),
    ], updated_at="2026-12-15T14:00:05+00:00")
    # Noisy / malformed files that must be skipped without breaking the scan.
    (ws / "conversations/conv_broken.json").write_text("{not json", encoding="utf-8")
    (ws / "conversations/conv_nomsgs.json").write_text(
        json.dumps({"conversation_id": "conv_nomsgs", "messages": "oops"}), encoding="utf-8")
    (ws / "conversations/conv_noise.json").write_text(json.dumps({
        "conversation_id": "conv_noise",
        "messages": [None, "str", {}, {"role": "user"}, {"role": "user", "text": ""},
                     {"role": "assistant", "text": ""}, {"role": "tool", "text": "x"},
                     {"role": "user", "text": 123},
                     {"role": "assistant", "text": "没有前置用户消息的回复"},
                     {"message_id": "un", "role": "user", "text": "没有助手的用户消息"}],
    }, ensure_ascii=False), encoding="utf-8")
    # A valid-but-minimal conversation without message ids/ts still works.
    (ws / "conversations/conv_minimal.json").write_text(json.dumps({
        "conversation_id": "conv_minimal",
        "messages": [{"role": "user", "text": "请解释一下这个概念。"},
                     {"role": "assistant", "text": "它用于把问题拆成可验证步骤。"}],
    }, ensure_ascii=False), encoding="utf-8")

    payload = check_examples.generate(ws, refresh=True)
    overlong = _overlong_examples(payload)
    assert [e["conv_id"] for e in overlong] == ["conv_bubble"]
    assert overlong[0]["reply"] == bubble_reply  # bubble.final_text fallback
    assert overlong[0]["reply_chars"] == len(bubble_reply)
    assert overlong[0]["message_id"] == "a1" and overlong[0]["at"] == "2026-12-16T14:00:05+00:00"
    assert overlong[0]["title"] == "标题 conv_bubble"
    brief = payload["checks"]["too_brief_reply"]["examples"]
    assert {e["conv_id"] for e in brief} == {"conv_short", "conv_minimal"}
    for ex in brief:
        assert ex["reply"] == "它用于把问题拆成可验证步骤。"
    # malformed / noisy conversations never surface
    seen = {e["conv_id"] for entry in payload["checks"].values() for e in entry["examples"]}
    assert not ({"conv_broken", "conv_nomsgs", "conv_noise"} & seen)


def test_holdout_files_are_never_scanned(ws):
    from partner.evolution import check_examples

    _write_conv(ws, "conv_real", [
        _msg("u1", "user", "1+1 等于几？", "2026-12-16T15:00:00+00:00"),
        _msg("a1", "assistant", _long("REAL_MARKER"), "2026-12-16T15:00:05+00:00"),
    ], updated_at="2026-12-16T15:00:05+00:00")
    holdout = ws / "share/review/holdout"
    holdout.mkdir(parents=True)
    holdout_jsonl = holdout / "overlong_reply-holdout-v1.jsonl"
    holdout_jsonl.write_text(json.dumps({
        "case_id": "case_holdout", "user_msg": "1+1 等于几？",
        "reply": _long("HOLDOUT_SECRET_MARKER"),
        "snapshot": {"reply": _long("HOLDOUT_SECRET_MARKER")},
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    # Even a conv-shaped file placed under holdout/ must not be scanned.
    (holdout / "conv_holdout.json").write_text(json.dumps({
        "conversation_id": "conv_holdout", "updated_at": "2026-12-30T00:00:00+00:00",
        "messages": [_msg("uh", "user", "1+1 等于几？"),
                     _msg("ah", "assistant", _long("HOLDOUT_SECRET_MARKER"))],
    }, ensure_ascii=False), encoding="utf-8")
    holdout_before = holdout_jsonl.read_bytes()

    payload = check_examples.generate(ws, refresh=True)
    raw = (ws / "share/review/check_examples.json").read_text(encoding="utf-8")
    assert "REAL_MARKER" in raw
    assert "HOLDOUT_SECRET_MARKER" not in raw
    assert "HOLDOUT_SECRET_MARKER" not in json.dumps(payload, ensure_ascii=False)
    assert all("conv_holdout" != e["conv_id"]
               for entry in payload["checks"].values() for e in entry["examples"])
    assert holdout_jsonl.read_bytes() == holdout_before
    assert sorted(p.name for p in holdout.iterdir()) == [
        "conv_holdout.json", "overlong_reply-holdout-v1.jsonl"]


# ---------------------------------------------------------------- cache lifecycle


def test_cache_hit_refresh_and_ttl_expiry(ws):
    from partner.evolution import check_examples

    _write_conv(ws, "conv_c", [
        _msg("u1", "user", "1+1 等于几？", "2026-12-16T16:00:00+00:00"),
        _msg("a1", "assistant", _long("CACHE"), "2026-12-16T16:00:05+00:00"),
    ], updated_at="2026-12-16T16:00:05+00:00")
    cache_file = ws / "share/review/check_examples.json"

    first = check_examples.generate(ws)
    assert first["cache"] == "rebuilt"
    assert cache_file.is_file()
    mtime_after_build = cache_file.stat().st_mtime_ns

    second = check_examples.generate(ws)
    assert second["cache"] == "hit"
    assert second["generated_at"] == first["generated_at"]
    assert second["checks"] == first["checks"]
    assert cache_file.stat().st_mtime_ns == mtime_after_build  # hit reads only

    forced = check_examples.generate(ws, refresh=True)
    assert forced["cache"] == "rebuilt"
    assert forced["generated_at"] != first["generated_at"]  # microsecond timestamp
    assert forced["checks"] == first["checks"]  # deterministic selection

    # TTL expiry: tamper the cached timestamp to be older than ttl_seconds.
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    old_iso = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    cached["generated_at"] = old_iso
    cache_file.write_text(json.dumps(cached, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    expired = check_examples.generate(ws)
    assert expired["cache"] == "rebuilt"
    assert expired["generated_at"] != old_iso
    assert expired["checks"] == first["checks"]

    # Explicit short ttl: a 2s-old cache is stale for ttl=1, fresh for default.
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    cached["generated_at"] = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
    cache_file.write_text(json.dumps(cached, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert check_examples.generate(ws)["cache"] == "hit"
    assert check_examples.generate(ws, ttl_seconds=1)["cache"] == "rebuilt"


def test_cache_invalidated_by_check_version_rule_and_set(ws):
    from partner.evolution import check_examples

    _write_conv(ws, "conv_v", [
        _msg("u1", "user", "1+1 等于几？", "2026-12-16T17:00:00+00:00"),
        _msg("a1", "assistant", _long("VERSION"), "2026-12-16T17:00:05+00:00"),
    ], updated_at="2026-12-16T17:00:05+00:00")

    base = check_examples.generate(ws)
    assert base["cache"] == "rebuilt"
    assert check_examples.generate(ws)["cache"] == "hit"

    # 1) version bump invalidates
    data = _checks_json(ws)
    overlong = next(c for c in data["checks"] if c["check_id"] == "overlong_reply")
    old_version = int(overlong.get("version") or 0)
    overlong["version"] = old_version + 1
    _save_checks(ws, data)
    bumped = check_examples.generate(ws)
    assert bumped["cache"] == "rebuilt"
    assert bumped["checks"]["overlong_reply"]["version"] == old_version + 1
    assert check_examples.generate(ws)["cache"] == "hit"

    # 2) detect.rule change invalidates
    data = _checks_json(ws)
    ps = next(c for c in data["checks"] if c["check_id"] == "premature_stop")
    ps["detect"]["rule"] = "premature_stop_heuristic_v2"
    _save_checks(ws, data)
    ruled = check_examples.generate(ws)
    assert ruled["cache"] == "rebuilt"
    assert ruled["checks"]["premature_stop"]["rule"] == "premature_stop_heuristic_v2"
    assert check_examples.generate(ws)["cache"] == "hit"

    # 3) a new supported check (by detector rule) invalidates and gets examples
    data = _checks_json(ws)
    data["checks"].append({
        "check_id": "custom_long", "name": "自定义长回复", "status": "proposed", "version": 0,
        "definition": "自定义的长回复检查", "detect": {"type": "rule", "rule": "overlong_heuristic_v1"},
        "label_kind": "decision", "direction": "false_positive", "granularity": "single_turn",
        "attribution": "prompt", "reproducible": "replayable", "labels": [], "evidence": [],
    })
    _save_checks(ws, data)
    added = check_examples.generate(ws)
    assert added["cache"] == "rebuilt"
    assert "custom_long" in added["checks"] and added["total"] == 9
    assert added["checks"]["custom_long"]["rule"] == "overlong_heuristic_v1"
    assert len(added["checks"]["custom_long"]["examples"]) >= 1
    assert check_examples.generate(ws)["cache"] == "hit"


# ---------------------------------------------------------------- API contract


def test_api_requires_session(web, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "0")
    anonymous = web.app.test_client()
    response = anonymous.get("/api/improve/check-examples")
    assert response.status_code == 401, response.data
    payload = response.get_json()
    assert payload and payload.get("error")


def test_api_schema_cache_filter_and_refresh(web):
    _write_conv(web.workspace, "conv_api", [
        _msg("u1", "user", "1+1 等于几？", "2026-12-16T18:00:00+00:00"),
        _msg("a1", "assistant", _long("API"), "2026-12-16T18:00:05+00:00"),
    ], updated_at="2026-12-16T18:00:05+00:00")

    r = web.client.get("/api/improve/check-examples")
    assert r.status_code == 200, r.data
    payload = r.get_json()
    assert set(payload) == RESPONSE_KEYS
    assert payload["cache"] == "rebuilt"
    assert isinstance(payload["generated_at"], str) and payload["generated_at"]
    assert payload["total"] == len(payload["checks"]) == 8
    for cid, entry in payload["checks"].items():
        assert set(entry) == CHECK_KEYS and entry["check_id"] == cid
        for ex in entry["examples"]:
            assert set(ex) == EXAMPLE_KEYS
    assert len(payload["checks"]["overlong_reply"]["examples"]) == 1
    assert (web.workspace / "share/review/check_examples.json").is_file()

    # second call is a cache hit (JSON read only, same generated_at)
    started = time.perf_counter()
    r2 = web.client.get("/api/improve/check-examples")
    elapsed = time.perf_counter() - started
    assert r2.status_code == 200
    hit = r2.get_json()
    assert hit["cache"] == "hit" and hit["generated_at"] == payload["generated_at"]
    assert hit["checks"] == payload["checks"]
    assert elapsed < 1.0

    # refresh=1 forces a rebuild with a new timestamp
    r3 = web.client.get("/api/improve/check-examples?refresh=1")
    assert r3.status_code == 200
    rebuilt = r3.get_json()
    assert rebuilt["cache"] == "rebuilt" and rebuilt["generated_at"] != payload["generated_at"]
    assert rebuilt["checks"] == payload["checks"]

    # check_id filters while keeping the same response shape
    one = web.client.get("/api/improve/check-examples?check_id=overlong_reply")
    assert one.status_code == 200
    body = one.get_json()
    assert set(body) == RESPONSE_KEYS
    assert set(body["checks"]) == {"overlong_reply"} and body["total"] == 1
    assert body["checks"]["overlong_reply"]["examples"][0]["conv_id"] == "conv_api"
    unknown = web.client.get("/api/improve/check-examples?check_id=not_a_check")
    assert unknown.status_code == 200
    body = unknown.get_json()
    assert set(body) == RESPONSE_KEYS and body["checks"] == {} and body["total"] == 0


# ---------------------------------------------------------------- performance smoke


def test_performance_smoke_many_conversations(ws):
    from partner.evolution import check_examples

    for i in range(80):
        day = (i % 20) + 1
        cid = f"conv_perf_{i:03d}"
        _write_conv(ws, cid, [
            _msg(f"u{i}", "user", f"第 {i} 个问题：1+1 等于几？", f"2026-12-{day:02d}T10:00:00+00:00"),
            _msg(f"a{i}", "assistant", _long(f"PERF_{i}"), f"2026-12-{day:02d}T10:00:05+00:00"),
        ], updated_at=f"2026-12-{day:02d}T10:00:05+00:00")

    started = time.perf_counter()
    payload = check_examples.generate(ws, refresh=True)
    rebuild_seconds = time.perf_counter() - started
    assert payload["cache"] == "rebuilt"
    assert len(payload["checks"]["overlong_reply"]["examples"]) == 3
    assert rebuild_seconds < 3.0, rebuild_seconds

    started = time.perf_counter()
    hit = check_examples.generate(ws)
    hit_seconds = time.perf_counter() - started
    assert hit["cache"] == "hit"
    assert hit_seconds < 0.5, hit_seconds
