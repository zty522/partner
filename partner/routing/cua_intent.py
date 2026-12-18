"""Conservative detection of user requests that need desktop computer use.

Pure kernel-layer helper (standard library + regex only) so runtime/entry
routing never imports the product-layer CUA package.
"""
from __future__ import annotations

import re

_APP = (r"(?:屏幕|桌面|电脑|窗口|应用|程序|notepad|记事本|浏览器|chrome|edge|微信|excel|word|powerpoint|ppt|"
        r"文件管理器|文件资源管理器|资源管理器|计算器|终端)")
_ACTION = r"(?:点击|单击|双击|右键|输入|键入|打字|按键|按下|滚动|拖动|拖拽|截图|截屏|截张图|屏幕截图|打开|关闭|切换|操作|播放|点开)"
_CUA_VERBS = re.compile(
    r"(?:帮我|请|麻烦|直接|现在|立刻|先|再|然后)?\s*(?:在|对|用|给)?\s*" + _APP +
    r".{0,24}" + _ACTION, re.I,
)
_DIRECT_ACTIONS = re.compile(
    r"(?:帮我|请|麻烦|直接|来|做|执行|操作)?\s*(?:点击|单击|双击|右键|鼠标点击|截个图|截张图|截几张图|截几张画面|截个画面|截张画面|截屏|屏幕截图|桌面截图|"
    r"电脑操作|桌面操作|鼠标操作|键盘输入|按键|输入文字|打字|滚动屏幕|拖动窗口|打开记事本|打开浏览器|播放视频|看视频|打开视频|点开视频)", re.I,
)
_ENGLISH = re.compile(
    r"\b(?:computer use|desktop (?:action|automation)|click (?:on )?|type (?:in|into)|keypress|"
    r"press key|scroll (?:down|up)|take (?:a )?screenshot|screenshot the|mouse|keyboard)\b", re.I,
)
_LOCAL_SCOPE = r"(?:本地|本机|我(?:的)?(?:电脑|计算机)|这台电脑|电脑上|桌面上?)"
_LOCAL_TARGET = r"(?:文件|文件夹|目录|路径|命令|终端|脚本|读取|写入|创建|新建|保存|列出|查看|运行|执行|删除|复制|移动|改名|搜索|查找)"
_LOCAL = re.compile(
    _LOCAL_SCOPE + r".{0,24}" + _LOCAL_TARGET + r"|" + _LOCAL_TARGET + r".{0,12}" + _LOCAL_SCOPE, re.I,
)
_LOCAL_DIRECT = re.compile(
    r"(?:本地文件|本地目录|本地命令|本地能力|本机文件|本机目录|本机命令|local_(?:list|read|write|run))", re.I,
)
_LOCAL_ENGLISH = re.compile(
    r"\b(?:local files?|local (?:directories|directory|commands?|folders?)|on (?:my|the user's) computer|my computer|files? on my computer)\b",
    re.I,
)


def detect_cua_request(text: str) -> bool:
    """True only for imperative desktop/app actions, not code questions."""

    value = " ".join(str(text or "").split())
    if not value:
        return False
    if re.search(r"写.{0,8}(?:代码|脚本|函数|程序)|代码实现|伪代码|解释.{0,8}(?:代码|函数)|如何用代码", value):
        if not (_LOCAL.search(value) or _LOCAL_DIRECT.search(value)):
            return False
    if _CUA_VERBS.search(value):
        return True
    if _DIRECT_ACTIONS.search(value):
        if re.search(r"(?:为什么|怎么|是什么|会怎样|会发生什么|原理|如何实现|解释|说明)", value):
            return False
        return True
    if _ENGLISH.search(value) and re.search(r"\b(?:please|can you|could you|help|now|then)\b", value, re.I):
        return True
    if _LOCAL_ENGLISH.search(value) and re.search(
        r"\b(?:please|can you|could you|help|now|then|list|read|write|create|run|execute|show)\b", value, re.I,
    ):
        return True
    if _LOCAL.search(value) or _LOCAL_DIRECT.search(value):
        return True
    return False


__all__ = ["detect_cua_request"]
