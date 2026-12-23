from partner.cua.planner import _is_uninformative_done
from partner.web import bubble_view


def _shot(action_id, attach=None):
    row = {"action_id": action_id, "action": "screenshot", "app": "wechat",
           "screenshot_sha256": action_id, "screenshot": {"bytes": 1}}
    if attach is not None:
        row["attach"] = attach
    return row


def test_steps_do_not_bypass_attach_filter():
    cua = {"actions": [_shot("a", False), _shot("b", True)]}
    steps = [{"cua": _shot("a", False)}, {"cua": _shot("b", True)}]
    images = bubble_view._collect_images([], [], cua, steps)
    assert len(images) == 1
    assert images[0]["action_id"] == "b"


def test_legacy_summaries_are_still_generic_filtered():
    assert _is_uninformative_done("已打开微信文件传输助手并查看了今天的消息。")
    assert not _is_uninformative_done("昨天 20:59 看到《Skydive 快得飞起》卡片，已打开阅读窗并读到文章标题。")
