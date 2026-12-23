"""Done-summary quality gate: the report must say what was actually seen.

2026-12-23: the user complained that the final summary is too thin.  A `done`
summary must be a concrete report (time labels, titles, what was opened), not
a one-liner like "已打开并查看了今天的消息".
"""
from __future__ import annotations

from partner.cua.planner import _is_uninformative_done


def test_generic_opened_and_looked_summary_is_rejected():
    assert _is_uninformative_done("已打开微信文件传输助手并查看了今天的消息。") is True


def test_medium_generic_summary_without_data_is_rejected():
    text = "已查看微信文件传输助手的消息，打开后看到的是文章卡片：图片为一张流程图/示意图。"
    assert _is_uninformative_done(text) is True


def test_empty_summary_is_rejected():
    assert _is_uninformative_done("") is True


def test_short_but_concrete_answer_stays_valid():
    # Small tasks genuinely have short answers ("已输入 hello"); the gate is
    # for the generic "opened and looked" non-report, not for brevity itself.
    assert _is_uninformative_done("已输入 hello") is False


def test_concrete_report_with_times_passes():
    text = (
        "今天 0 点后没有新消息；最近的是昨天 20:59 分享的两条卡片："
        "《Skydive 快得飞起，DSH 怎么像是刚刚起步？》和《为什么 DSH 最大的短板是：万物皆插件》。"
    )
    assert _is_uninformative_done(text) is False


def test_long_report_passes_even_without_digits():
    text = (
        "在文章阅读窗里看到了《同样是 Computer Use》的全文，正文讨论了桌面操作代理的延迟与价格，"
        "配图是一张流程图；滚动到底部没有发现更多卡片。"
    )
    assert _is_uninformative_done(text) is False


def test_report_with_counts_and_short_form_passes():
    assert _is_uninformative_done("看到 3 条消息：两条是文章卡片，一条是视频卡片。") is False
