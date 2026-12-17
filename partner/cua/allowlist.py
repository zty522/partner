"""Per-request auto-allowlist: apps the user explicitly names are allowed.

The durable allowlist in ``config/cua.json`` stays the static boundary.  On top
of it, a turn whose user message explicitly names an application
("把 word 打开截张图", "open excel and take a screenshot", ...) may operate that
application without editing configuration by hand: the named app is added to
the effective allowlist for that turn and persisted into the workspace
``cua.json`` allowlist so future requests need no manual edit either.

Only apps the local Windows backend knows how to open are recognised.  The
alias table below is the single source of truth for "what the user called the
app"; keep it aligned with ``partner-win/cua_windows_backend.py`` and the CUA
system prompt.  Detection is deterministic (no model call) and conservative:
a token must look like an app name, not just any word.
"""
from __future__ import annotations

import re

# app id -> alias tokens.  Latin tokens match on ASCII word boundaries; CJK
# tokens match as substrings.  Order is the order in which apps are returned.
APP_ALIASES: dict[str, tuple[str, ...]] = {
    "excel": ("excel", "xlsx", "xls", "电子表格", "表格", "工作簿"),
    "word": ("word", "docx", "doc", "文档", "文字处理"),
    "powerpoint": ("powerpoint", "power point", "pptx", "ppt", "幻灯片", "演示文稿"),
    "notepad": ("notepad", "记事本", "文本编辑器"),
    "edge": ("edge", "浏览器", "browser", "网页浏览器"),
    "wechat": ("wechat", "weixin", "微信"),
    "calc": ("calculator", "calc", "计算器"),
    "explorer": ("explorer", "文件资源管理器", "资源管理器", "文件管理器"),
}

# Apps that may be auto-allowed from a user request.  This is exactly the set
# the local Windows backend can open/operate; anything else is never inferred.
AUTO_ALLOWABLE_APPS: tuple[str, ...] = tuple(APP_ALIASES)

_LATIN_RE_CACHE: dict[str, re.Pattern[str]] = {}


def _latin_pattern(token: str) -> re.Pattern[str]:
    pattern = _LATIN_RE_CACHE.get(token)
    if pattern is None:
        pattern = re.compile(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])")
        _LATIN_RE_CACHE[token] = pattern
    return pattern


def _normalise(text: str) -> str:
    return " ".join(str(text or "").split()).lower()


_NEGATION_RE = re.compile(r"(?:不要|不用|不需要|不必|无需|别|勿|don't|do not|never|without|no need)", re.I)
_CLAUSE_SPLIT_RE = re.compile(r"[，,。;；!?！？\n]")


def _matches_alias(value: str, token: str) -> list[tuple[int, int]]:
    if token.isascii():
        return [(m.start(), m.end()) for m in _latin_pattern(token).finditer(value)]
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        idx = value.find(token, start)
        if idx < 0:
            break
        spans.append((idx, idx + len(token)))
        start = idx + 1
    return spans


def requested_apps(text: str) -> list[str]:
    """Return app ids explicitly named in the user's message (deterministic).

    A name preceded within a short window by a negation ("不要打开 excel",
    "don't open word") does not count: we only auto-allow what the user asked
    for, never an app they explicitly excluded.
    """

    value = _normalise(text)
    if not value:
        return []
    found: list[str] = []
    for app, aliases in APP_ALIASES.items():
        hit = False
        for alias in aliases:
            token = alias.lower()
            for start, _end in _matches_alias(value, token):
                window = value[max(0, start - 16):start]
                # Only the clause that names this app decides negation: in
                # "不要打开 word，打开记事本" the exclusion applies to word only.
                parts = _CLAUSE_SPLIT_RE.split(window)
                clause_prefix = parts[-1] if parts else window
                if _NEGATION_RE.search(clause_prefix):
                    continue
                hit = True
                break
            if hit:
                break
        if hit:
            found.append(app)
    return found


def merge_apps(base: list[str] | tuple[str, ...], extra: list[str] | tuple[str, ...]) -> list[str]:
    """Union preserving order: static allowlist first, then auto-allowed apps."""

    merged: list[str] = []
    for app in list(base or []) + list(extra or []):
        name = str(app or "").strip()
        if name and name not in merged:
            merged.append(name)
    return merged


__all__ = ["APP_ALIASES", "AUTO_ALLOWABLE_APPS", "merge_apps", "requested_apps"]
