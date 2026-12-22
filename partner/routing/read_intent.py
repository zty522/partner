"""Read-only (informational) request detection.

A request that only asks the assistant to read / look up / summarize something
is answered by the answer itself.  It must not be judged by the write-task
evidence gate (``business_delta`` + newly registered artifact), which made every
"看看…/读一下…/总结…" message end with "未获得可验证的业务数据，不计为推进"
and "本次运行没有登记产物" (user report 2026-12-22).

The classifier is deliberately conservative: any write / run / UI action verb
(after the read verb) keeps the request in the regular write-task gate.
"""
from __future__ import annotations

import re

_READ_VERBS = re.compile(
    r"看看|看一下|看一看|看下|读一下|读一读|读读|读取|阅读|查看|查一下|查一查|查查|"
    r"检查|核对|列出|列举|列一下|找出|找到|定位|搜索|搜一下|搜搜|总结|概括|摘要|"
    r"汇总|梳理|回顾|解释|说明|讲一下|介绍|了解一下|分析|对比|比较|审阅|审查|"
    r"是什么|为什么|怎么样|怎么|如何|有哪些|哪些|"
    r"\b(?:read|look|inspect|check|list|find|locate|search|summar\w*|explain|"
    r"describe|overview|what|why|how|which)\b",
    re.IGNORECASE,
)
_WRITE_OR_UI = re.compile(
    r"新建|创建|写入|写到|改成|修改|更新|删除|删掉|保存|导出|安装|部署|运行|跑一下|"
    r"执行|训练|修复|实现|做一[个份]|做成|制作|重命名|移动|复制|"
    r"生成.{0,10}(?:文件|报告|表格|图片|文档|pdf|PDF|excel|Excel)|"
    r"打开|截图|截个图|截屏|截一张|播放|点开|启动|关闭|发给我|发送|"
    r"\b(?:create|write|modify|update|delete|save|export|install|deploy|run|"
    r"execute|train|fix|implement|rename|move|copy|open|screenshot|play|send|"
    r"make|build)\b",
    re.IGNORECASE,
)


def request_is_read_only(request: str) -> bool:
    """Whether ``request`` is purely informational (read / look up / summarize)."""

    text = str(request or "").strip()
    if not text or not _READ_VERBS.search(text):
        return False
    return not _WRITE_OR_UI.search(text)


__all__ = ["request_is_read_only"]
