"""visual_plan missing_data 规范化回归测试（2026-11-04 TypeError 修复）。

flow_9cdf621faca84a43 pdf_report 的 visual_plan 节点因 LLM 在 missing_data
输出 dict 元素，dict.fromkeys 不可哈希 → TypeError: unhashable type: 'dict'。
修复：_flatten_report_items 把 dict/list 元素 str 化后再合并去重。
"""
import pytest

from partner.events.presentation import _flatten_report_items


def test_dict_items_are_stringified_before_dedup():
    items = ["a", {"reason": "no csv"}, ["x", "y"], "a"]
    out = _flatten_report_items(items)
    assert out[0] == "a"
    assert isinstance(out[1], str) and out[1].startswith("{")
    assert isinstance(out[2], str) and out[2].startswith("[")
    # 去重后的可哈希集合不会抛 TypeError
    dedup = list(dict.fromkeys(out))
    assert dedup[0] == "a"
    assert len(dedup) == 3


def test_none_and_scalars_pass_through():
    out = _flatten_report_items(None)
    assert out == []
    out = _flatten_report_items(["plain", 12, 3.5, True])
    assert out == ["plain", 12, 3.5, True]

