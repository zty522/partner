"""2026-12-17 round 3: per-item discussion replies answer the user's latest message.

The old prompt sent only ``[system, user=_user_prompt(ctx)]`` so the assistant
re-reviewed the item and ignored the concrete question (e.g. "那如果用户问1+1怎么办").
These tests pin the repaired prompt structure:

* the thread is loaded before the model call;
* the item context is background in the system message (bounded);
* recent history is kept chronologically (user/assistant, stored order);
* the user's newest message is always the final message, verbatim;
* success/failure audit + append semantics stay unchanged.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    rules = tmp_path / "rules"
    rules.mkdir()
    for rid in ("artifact_policy", "reply_shape", "when_to_ask"):
        (rules / f"{rid}.md").write_text(
            f"---\nid: {rid}\ntitle: {rid} 标题\nversion: 1\nstatus: proposed\n"
            f"approved_by: null\napproved_at: null\nscope: [direct_answer]\n---\n\n"
            f"{rid} 正文：第 1 条；第 2 条；第 3 条。\n",
            encoding="utf-8")
    (rules / "protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}),
                                         encoding="utf-8")
    monkeypatch.setenv("PARTNER_RULES_DIR", str(rules))
    from partner.evolution import review_store

    review_store.ensure_config(tmp_path)
    return tmp_path


class _ReplyProvider:
    def __init__(self, content: str):
        self.content = content
        self.calls: list[tuple[list[dict[str, str]], dict]] = []

    async def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return SimpleNamespace(content=self.content)


def _patch_provider(monkeypatch, provider):
    monkeypatch.setattr("partner.llm.seam.build_provider", lambda *a, **k: provider)


def _events(ws):
    path = ws / "share/review/audit.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _post(ws, item, text, *, role="user", kind="message", author="user"):
    from partner.evolution import review_discuss

    return review_discuss.post_message(ws, item, text, kind=kind, author=author, role=role)


# ---------------------------------------------------------------- (a) history + latest


def test_reply_answers_latest_user_with_history_and_item_context(ws, monkeypatch):
    from partner.evolution import review_discuss, review_store

    user1 = "这份 rubric 的阈值你怎么看？"
    asst1 = "先给结论：第 2 条的「至少 3 句」对简单问句偏硬，建议补一条「简单问句 1–2 句」的判定说明。"
    newest = "那如果用户问1+1怎么办"
    _post(ws, "rubric", user1)
    _post(ws, "rubric", asst1, role="assistant", kind="reply", author="协议设计助手（自动）")
    _post(ws, "rubric", newest)

    reply_text = "按当前 rubric，1+1 属于简单问句：答「2」并给一句理由即可，不必写满 3 句。"
    provider = _ReplyProvider(reply_text)
    _patch_provider(monkeypatch, provider)
    res = review_discuss.generate_reply(ws, "rubric")
    assert res["ok"] is True
    assert res["message"]["role"] == "assistant" and res["message"]["kind"] == "reply"

    msgs, kwargs = provider.calls[0]
    assert kwargs["purpose"] == "review_discuss"
    # 1) system = SYSTEM_PROMPT + item context (title/body/effect/background)
    assert msgs[0]["role"] == "system"
    system = msgs[0]["content"]
    assert system.startswith(review_discuss.SYSTEM_PROMPT)
    assert "太简略 rubric（too_brief_reply 的判定判据）" in system
    assert "条目原文" in system and "至少 3 句" in system
    assert "生效后" in system and "协议与数据背景" in system
    # 2) history preserved chronologically with stored roles
    assert msgs[1] == {"role": "user", "content": user1}
    assert msgs[2] == {"role": "assistant", "content": asst1}
    # 3) user's newest message is last and verbatim
    assert msgs[-1] == {"role": "user", "content": newest}
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
    # 4) reply appended as assistant; success audit written
    thread = review_discuss.load_thread(ws, "rubric")
    assert [m["role"] for m in thread] == ["user", "assistant", "user", "assistant"]
    assert thread[-1]["text"] == reply_text
    assert thread[-1]["kind"] == "reply"
    assert thread[-1]["author"] == "协议设计助手（自动）"
    events = _events(ws)
    assert "review.discussion_posted" in [e["event"] for e in events]
    assert "review.discussion_replied" in [e["event"] for e in events]
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_agent_and_assistant_turns_kept_as_assistant_side_history(ws, monkeypatch):
    from partner.evolution import review_discuss

    _post(ws, "rule:reply_shape", "先看第 2 条的写法。")
    _post(ws, "rule:reply_shape", "协议 agent 补充：第 2 条可以先保留，但阈值需要标注依据。",
          role="agent", kind="reply", author="protocol-agent")
    _post(ws, "rule:reply_shape", "那用户只问「1+1」时也要写满 3 句吗？")
    provider = _ReplyProvider("不用；简单问句给明确答案加一句依据即可。")
    _patch_provider(monkeypatch, provider)
    res = review_discuss.generate_reply(ws, "rule:reply_shape")
    assert res["ok"] is True
    msgs = provider.calls[0][0]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
    assert "协议 agent 补充" in msgs[2]["content"]
    assert "1+1" in msgs[-1]["content"]


# ---------------------------------------------------------------- (b) long history / bounds


def test_long_history_keeps_latest_user_and_recent_only(ws, monkeypatch):
    from partner.evolution import review_discuss

    long_assistant = "历史助手回答 7：" + ("长" * 3000)
    for i in range(15):
        _post(ws, "rubric", f"历史用户问题 {i}：第 {i} 条怎么理解？")
        text = long_assistant if i == 7 else f"历史助手回答 {i}：先给结论，第 {i} 条按上文理解即可。"
        _post(ws, "rubric", text, role="assistant", kind="reply", author="协议设计助手（自动）")
    newest_user = "最新问题：" + ("细节" * 1450)  # ~2900 chars, <= MAX_TEXT (4000)
    _post(ws, "rubric", newest_user)

    provider = _ReplyProvider("直接回答最新问题：按当前条目，先看 1–2 句是否足够。")
    _patch_provider(monkeypatch, provider)
    res = review_discuss.generate_reply(ws, "rubric")
    assert res["ok"] is True
    msgs = provider.calls[0][0]

    # system bounded; 16 most recent history turns + latest user (at most 18 messages)
    assert len(msgs[0]["content"]) <= review_discuss.SYSTEM_MAX_CHARS
    assert review_discuss.HISTORY_MAX_MESSAGES == 16
    assert len(msgs) == 1 + 16 + 1
    # latest user is last and verbatim (no truncation at ~2900 <= 4000)
    assert msgs[-1] == {"role": "user", "content": newest_user}
    assert len(msgs[-1]["content"]) == len(newest_user)
    # the kept history is the most recent 16 turns: user7..assistant14
    assert msgs[1]["role"] == "user" and "历史用户问题 7" in msgs[1]["content"]
    assert "历史助手回答 7" in msgs[2]["content"]
    assert len(msgs[2]["content"]) <= review_discuss.HISTORY_MESSAGE_MAX_CHARS
    assert msgs[2]["content"].endswith("…（历史消息过长，已截断）")
    assert "历史用户问题 14" in msgs[-3]["content"]
    assert "历史助手回答 14" in msgs[-2]["content"]
    # old turns dropped from the prompt but still on disk
    joined = "\n".join(m["content"] for m in msgs[1:])
    assert "历史用户问题 0" not in joined and "历史助手回答 0" not in joined
    assert "历史用户问题 6" not in joined and "历史助手回答 6" not in joined
    # old turns stay on disk (30 history + newest user + appended reply = 32)
    assert len(review_discuss.load_thread(ws, "rubric")) == 32


def test_system_message_is_bounded_for_oversized_item_context(ws, monkeypatch):
    from partner.evolution import review_discuss

    md = ws / "rules/reply_shape.md"
    md.write_text(md.read_text(encoding="utf-8") + "\n" + ("很长的补充说明。" * 1200),
                  encoding="utf-8")
    _post(ws, "rule:reply_shape", "这条到底怎么落地？")
    provider = _ReplyProvider("直接回答：按第 1–3 条执行即可。")
    _patch_provider(monkeypatch, provider)
    res = review_discuss.generate_reply(ws, "rule:reply_shape")
    assert res["ok"] is True
    system = provider.calls[0][0][0]["content"]
    assert len(system) <= review_discuss.SYSTEM_MAX_CHARS
    assert system.startswith(review_discuss.SYSTEM_PROMPT)
    assert "reply_shape" in system and "已截断" in system
    # the latest user question is still the final message even with huge context
    assert provider.calls[0][0][-1] == {"role": "user", "content": "这条到底怎么落地？"}


# ---------------------------------------------------------------- (c) failure semantics


def test_provider_exception_and_empty_reply_post_nothing_and_audit_failure(ws, monkeypatch):
    from partner.evolution import review_discuss, review_store

    _post(ws, "rule:reply_shape", "这条怎么改？")

    class _Boom:
        async def chat(self, messages, **kwargs):
            raise RuntimeError("provider down")

    _patch_provider(monkeypatch, _Boom())
    res = review_discuss.generate_reply(ws, "rule:reply_shape")
    assert res["ok"] is False and "provider down" in res["error"]
    assert [m["role"] for m in review_discuss.load_thread(ws, "rule:reply_shape")] == ["user"]
    failed = [e for e in _events(ws) if e["event"] == "review.discussion_reply_failed"]
    assert len(failed) == 1 and "provider down" in failed[-1]["payload"]["error"]

    class _Empty:
        async def chat(self, messages, **kwargs):
            return SimpleNamespace(content="   ")

    _patch_provider(monkeypatch, _Empty())
    res2 = review_discuss.generate_reply(ws, "rule:reply_shape")
    assert res2["ok"] is False and "empty" in res2["error"]
    assert [m["role"] for m in review_discuss.load_thread(ws, "rule:reply_shape")] == ["user"]
    failed = [e for e in _events(ws) if e["event"] == "review.discussion_reply_failed"]
    assert len(failed) == 2 and failed[-1]["payload"]["error"] == "empty reply"
    assert not any(e["event"] == "review.discussion_replied" for e in _events(ws))
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_thread_without_user_message_fails_without_calling_model(ws, monkeypatch):
    from partner.evolution import review_discuss

    _post(ws, "rule:when_to_ask", "协议 agent 备注", role="agent", kind="reply", author="protocol-agent")
    calls = []

    class _Recorder:
        async def chat(self, messages, **kwargs):
            calls.append(messages)
            return SimpleNamespace(content="不应被调用")

    _patch_provider(monkeypatch, _Recorder())
    res = review_discuss.generate_reply(ws, "rule:when_to_ask")
    assert res["ok"] is False and "no user message" in res["error"]
    assert calls == []
    assert [m["role"] for m in review_discuss.load_thread(ws, "rule:when_to_ask")] == ["agent"]
    failed = [e for e in _events(ws) if e["event"] == "review.discussion_reply_failed"]
    assert failed and failed[-1]["payload"]["error"] == "no user message in thread"


# ---------------------------------------------------------------- (d) prompt contract


def test_prompt_contains_context_and_answer_latest_instructions(ws, monkeypatch):
    from partner.evolution import review_discuss

    _post(ws, "rule:artifact_policy", "改了之后会怎样？")
    provider = _ReplyProvider("生效后只影响明确要文件的场景；目前还没有用户确认数据。")
    _patch_provider(monkeypatch, provider)
    res = review_discuss.generate_reply(ws, "rule:artifact_policy")
    assert res["ok"] is True
    system = provider.calls[0][0][0]["content"]
    # prompt-level rules: answer the latest question first, continue thread, cite
    # concrete items/data, state uncertainty, no internal ID/field dumping, Chinese.
    for needle in ("先直接回答用户最新", "1+1", "这是连续讨论", "不要整段重复",
                   "引用具体条款或数据", "不确定", "不要输出内部字段名", "中文"):
        assert needle in system, needle
    # item context (title/body/effect/background) is present in the system message
    for needle in ("artifact_policy 标题", "artifact_policy", "条目原文", "生效后", "协议与数据背景"):
        assert needle in system, needle
    # and the user prompt is NOT a context dump: only the user's own words remain
    assert provider.calls[0][0][-1] == {"role": "user", "content": "改了之后会怎样？"}
