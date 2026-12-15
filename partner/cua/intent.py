"""Conservative detection of user requests that need desktop computer use."""
from __future__ import annotations

import re

_APP = r"(?:屏幕|桌面|电脑|窗口|应用|程序|notepad|记事本|浏览器|chrome|edge|微信|excel|word|文件管理器|终端)"
_ACTION = r"(?:点击|单击|双击|右键|输入|键入|打字|按键|按下|滚动|拖动|拖拽|截图|截屏|屏幕截图|打开|关闭|切换|操作)"
_CUA_VERBS = re.compile(
    r"(?:帮我|请|麻烦|直接|现在|立刻|先|再|然后)?\s*(?:在|对|用|给)?\s*" + _APP +
    r".{0,24}" + _ACTION, re.I,
)
_DIRECT_ACTIONS = re.compile(
    r"(?:帮我|请|麻烦|直接|来|做|执行|操作)?\s*(?:点击|单击|双击|右键|鼠标点击|截个图|截屏|屏幕截图|桌面截图|"
    r"电脑操作|桌面操作|鼠标操作|键盘输入|按键|输入文字|打字|滚动屏幕|拖动窗口|打开记事本|打开浏览器)", re.I,
)
_ENGLISH = re.compile(
    r"\b(?:computer use|desktop (?:action|automation)|click (?:on )?|type (?:in|into)|keypress|"
    r"press key|scroll (?:down|up)|take (?:a )?screenshot|screenshot the|mouse|keyboard)\b", re.I,
)


def detect_cua_request(text: str) -> bool:
    """True only for imperative desktop/app actions, not code questions.

    Code-writing/explaining requests are excluded so "写一个点击按钮的代码" stays
    in the normal chat path.  False positives fail closed (CUA disabled) or let
    the model answer normally; they never execute an action without approval.
    """

    value = " ".join(str(text or "").split())
    if not value:
        return False
    if re.search(r"写.{0,8}(?:代码|脚本|函数|程序)|代码实现|伪代码|解释.{0,8}(?:代码|函数)|如何用代码", value):
        return False
    if _CUA_VERBS.search(value):
        return True
    if _DIRECT_ACTIONS.search(value):
        # "帮我点击按钮后会发生什么" is a question, not an instruction to act.
        if re.search(r"(?:为什么|怎么|是什么|会怎样|会发生什么|原理|如何实现|解释|说明)", value):
            return False
        return True
    if _ENGLISH.search(value) and re.search(r"\b(?:please|can you|could you|help|now|then)\b", value, re.I):
        return True
    return False


__all__ = ["detect_cua_request"]
