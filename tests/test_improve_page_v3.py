"""Improve page round 3 (2026-12-17): no protocol version, merged criterion,
folded details, always-visible discussions, no confirmation modal, samples.

These are static-markup/visible-text guards; behavioral API/LLM/CDP coverage
lives in tests/test_review_redesign.py, tests/test_check_examples.py and the
evidence directory docs-local/evidence/20261217-improve-v3/.
"""
from __future__ import annotations

import html as html_lib
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "partner/web"


def _visible_text(markup: str) -> str:
    """Approximate what the user sees: drop scripts/styles/tags, unescape entities."""
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", markup, flags=re.S | re.I)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_lib.unescape(text))


def _html(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_improve_page_visible_text_has_no_protocol_version_or_rubric():
    raw = _html("improve_static.html")
    text = _visible_text(raw)
    for banned in ("协议 v", "协议版本", "待批准 rubric", "太简略 rubric", "rubric"):
        assert banned.lower() not in text.lower(), banned
    assert "协议" not in text, "user-visible copy should say 规则/判定标准, not 协议"
    # internal/API identifiers are allowed in scripts, but never rendered.
    # 判定标准/待批准判定标准 are rendered dynamically by the page JS.
    assert "判定标准" in raw
    assert "待批准判定标准" in raw


def test_system_and_legacy_pages_have_no_protocol_version_wording():
    for name in ("system_static.html", "review_static.html"):
        raw = _html(name)
        text = _visible_text(raw)
        # 协议/协议版本 may appear only inside JS display-mapping helpers (or
        # stored user text); static/visible copy must be clean.
        for banned in ("协议 v", "协议版本"):
            assert banned not in text, (name, banned)
        assert "协议" not in text, name
    assert "function sysText" in _html("system_static.html")
    assert "协议自进化" in _html("system_static.html")  # mapping literal only (script)
    # System page: only rules wording; legacy review: criterion wording.
    assert "规则状态" in _html("system_static.html")
    legacy_text = _visible_text(_html("review_static.html"))
    assert "判定标准" in legacy_text
    assert "rubric" not in legacy_text.lower()


def test_improve_page_has_no_confirmation_modal_or_discuss_toggle():
    raw = _html("improve_static.html")
    for banned in (
        'id="modal"', "modal-backdrop", "modal-confirm", "thread-btn", "thread-btn",
        'data-act="toggle-thread"', "data-act=\\\"toggle-thread\\\"",
        'data-act="reject-open"', 'data-act="reject-confirm"', 'data-act="reject-cancel"',
        "askLabelConfirm", "askPairConfirm", "confirmReject", "renderModal", "state.confirm",
        "确认前会再问一次", "选 A/B 前会再确认一次", "确认后不可更改", "再确认一次",
        "不可更改",
    ):
        assert banned not in raw, banned
    # Single-click actions are wired directly.
    for token in (
        'data-act="confirm-label"', 'data-act="choose-pair"',
        'data-act="rule-reject"', 'data-act="rubric-reject"',
        'data-act="patch-reject"', 'data-act="check-reject"', 'data-act="check-retire"',
    ):
        assert token in raw, token
    # A click handler for confirm-label calls doConfirmLabel directly (no modal).
    assert "doConfirmLabel(cidItem, chosenLabel)" in raw
    assert "doChoosePair(el.getAttribute(\"data-item\")" in raw
    assert "已确认的标签（只读）" in raw


def test_improve_page_discussion_is_always_rendered_and_lazy_loaded():
    raw = _html("improve_static.html")
    # No click-to-open gate: cards always call threadBlock; only non-empty
    # threads are fetched, with a small concurrency cap.
    for token in (
        "function threadBlock(card)", "threadBlock(r)", "threadBlock(c)", "threadBlock(p)", "threadBlock(item)",
        "hydrateThreads()", "state.threads", "data-role=\"thread-input\"",
        "data-act=\"send-message\"", "data-act=\"retry-reply\"",
        "active < 3", "state.open",
    ):
        if token == "state.open":
            assert token not in raw, "discussion must not require open state"
        else:
            assert token in raw, token
    assert "正在加载讨论" in raw
    # No "点击讨论" prompt remains.
    assert "点「讨论」" not in raw
    assert "可点讨论" not in raw


def test_improve_page_merges_criterion_into_too_brief_check():
    raw = _html("improve_static.html")
    assert "function criterionBlock(r)" in raw
    assert "function criterionCard(r)" in raw
    assert "rubricCard" not in raw
    assert 'if (isTooBrief) {' in raw
    assert "criterionBlock(rubricObj)" in raw
    assert "待批准判定标准" in raw
    assert "回复太简略 · 判定标准" in raw
    # Old standalone todo section/card is gone.
    assert "待批准 rubric" not in raw
    assert 'badge("rubric"' not in raw
    # Old rubric history/todo is preserved under the same key.
    assert 'key === "rubric"' in raw
    assert 'data-card="rubric"' in raw


def test_improve_page_has_examples_and_folded_details():
    raw = _html("improve_static.html")
    for token in (
        "/api/improve/check-examples", "function examplesHtml", "展开完整回复",
        "暂无已发现样例", "复制引用", "reply_chars", "reply_sentences", "user_chars",
        "card-details", "<summary>详情</summary>", "function examplesFor",
        "loadCheckExamples(true)",
    ):
        assert token in raw, token
    # Metadata is moved into the collapsed details block; the core card keeps
    # the title/status/body/actions/discussion.
    assert 'class="card-details"' in raw
    assert raw.count("<summary>详情</summary>") >= 4
    # Check cards show a one-line detection summary + samples + criterion.
    assert "rule-line-summary" in raw
    assert "数据来自历史对话" not in raw  # wording is "来自历史对话"，不编造数据来源
