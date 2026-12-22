"""No-model instant CUA commands.

A small English grammar matched before any LLM call (Freefall's ``instant``
idea, adapted to Partner's ``computer_use`` service).  A matched line becomes
one ordinary CUA action and runs through the same approval/audit path:

    open <app or path>        launch an app, or open a path through local_open
    launch <app>              launch an app explicitly
    screenshot                take a screenshot
    wait <ms|seconds>         wait (bare numbers are milliseconds)
    scroll up|down [N]        scroll at the current pointer (N notches, default 3)
    scroll X Y DX DY          Freefall-style scroll (vertical only, DX must be 0)
    press <key chord>         press a key/chord (alias: key)
    type <text>               type literal text (quote anything task-like)
    paste <text>              type literal text through the type action
    click [X Y] [left|right|middle] [xN]
    double [X Y]              double click (alias: double click)
    right click [X Y]         right click

The grammar is deliberately small: anything that only *looks* like a command
("open the settings and turn on dark mode", "type a reply to Anna") returns
``None`` and goes to the planner/model.  ``run_instant`` is an internal API; it
does not add a route, page or navigation entry.

Execution goes through :class:`partner.cua.service.CuaService`:
``service.request_action(...)`` then ``service.wait_for_result(...)``.  The
risk gate (``partner.cua.safety.classify_tool_action``) decides whether the
action may auto-approve: only an ``allow`` action in ``auto`` approval mode is
approved immediately; ``confirm`` forces a manual pending action with
``no_approval_expiry=True`` even in auto mode; ``deny`` is refused before any
service call.  Manual pending actions are surfaced honestly as
``status="pending_approval"`` (the existing web approval dock decides them).
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import CuaError
from .safety import ALLOW, CONFIRM, DENY, RiskDecision, classify_tool_action

#: Default app for pointer/keyboard/screenshot commands.  ``open``/``launch``
#: target the named app explicitly; a path uses app ``local``.
DEFAULT_APP = "desktop"
INSTANT_SESSION_ID = "cua:instant"

MAX_TYPE_CHARS = 2000
MAX_OPEN_CHARS = 200
MAX_WAIT_MS = 60_000
MAX_CLICK_COUNT = 3
MAX_COORD = 100_000
MAX_CHORD_KEYS = 5
NOTCH_PX = 120
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
AUTO_REASON = "CUA instant command auto-approved (risk gate allow)"

_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b"
    r"|[,;:!?]",
    re.I,
)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_POLITE = re.compile(r"^(?:please\s+|kindly\s+)+", re.I)
_TRAILING_FOLDER = re.compile(r"\s+(folder|directory|app|application)$", re.I)
_SCREENSHOT = re.compile(r"^(?:take\s+a\s+)?screenshot$", re.I)
_WAIT = re.compile(
    r"^wait(?:\s+for)?\s+(\d+(?:\.\d+)?)\s*(ms|milliseconds?|s|secs?|seconds?)?$", re.I
)
_SCROLL_PAGE = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:notches|steps|lines|times))?)?$",
    re.I,
)
_SCROLL_XY = re.compile(r"^scroll\s+(-?\d+)[\s,]+(-?\d+)[\s,]+(-?\d+)[\s,]+(-?\d+)$", re.I)
_KEY_TOKEN = re.compile(r"^[A-Za-z0-9]+$")
_PUNCT_KEY_TOKENS = frozenset({"=", "-", "/", "\\", ";", ",", ".", "[", "]", "`", "'"})
_COMPOUND_KEYS = {
    "page up": "pageup",
    "page down": "pagedown",
    "caps lock": "capslock",
    "print screen": "printscreen",
    "space bar": "space",
}
_KEY_ALIASES = {
    "return": "enter",
    "control": "ctrl",
    "option": "alt",
    "opt": "alt",
    "win": "cmd",
    "windows": "cmd",
    "command": "cmd",
    "super": "cmd",
    "meta": "cmd",
    "del": "delete",
    "forwarddelete": "delete",
    "escape": "esc",
    "spacebar": "space",
    "pgup": "pageup",
    "pgdn": "pagedown",
}
_URL = re.compile(r"^(?:https?|ftp|file)://", re.I)
_PATH_PREFIX = re.compile(r"^(?:[A-Za-z]:[\\/]|[/\\]|\.{1,2}[\\/]|~[\\/]?)")

#: File extensions that make an ``open`` target a path instead of an app name.
_FILE_EXTENSIONS = frozenset(
    {
        "txt", "md", "rst", "doc", "docx", "xls", "xlsx", "csv", "tsv", "pdf",
        "ppt", "pptx", "png", "jpg", "jpeg", "gif", "webp", "bmp", "svg",
        "mp4", "mov", "avi", "mkv", "wmv", "mp3", "wav", "m4a", "flac",
        "zip", "rar", "7z", "tar", "gz", "json", "xml", "yaml", "yml", "toml",
        "ini", "log", "py", "js", "ts", "tsx", "jsx", "html", "htm", "css",
        "ps1", "bat", "cmd", "sh", "exe", "lnk", "url", "eml", "msg",
    }
)


@dataclass(frozen=True)
class InstantCommand:
    """A parsed instant command: canonical ``name``, ``args`` and raw line."""

    name: str
    args: dict[str, Any]
    raw: str = ""


# --------------------------------------------------------------------------
# parsing helpers
# --------------------------------------------------------------------------
def _translate_quotes(text: str) -> str:
    return text.translate(
        str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})
    )


def _clean(line: str) -> str:
    text = _translate_quotes(line.strip())
    text = re.sub(r"^[-*•>]+\s*", "", text, count=1)
    if len(text) >= 2 and text.startswith("`") and text.endswith("`"):
        text = text.strip("`").strip()
    return text


def _quoted(text: str) -> str | None:
    """Inner text when ``text`` is one quoted string (with simple escapes)."""
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        inner = s[1:-1]
        out: list[str] = []
        index = 0
        while index < len(inner):
            char = inner[index]
            if char == "\\" and index + 1 < len(inner):
                nxt = inner[index + 1]
                out.append(
                    {"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}.get(
                        nxt, "\\" + nxt
                    )
                )
                index += 2
                continue
            out.append(char)
            index += 1
        return "".join(out)
    return None


def _unterminated_quote(text: str) -> bool:
    s = text.strip()
    if not s or s[0] not in "\"'":
        return False
    index = 1
    while index < len(s):
        if s[index] == "\\":
            index += 2
            continue
        if s[index] == s[0]:
            return False
        index += 1
    return True


def _printable(text: str) -> bool:
    return bool(text) and all(char.isprintable() and char not in "\r\n" for char in text)


def _parse_chord(rest: str) -> str | None:
    text = re.sub(r"^(?:the\s+)", "", rest.strip(), flags=re.I)
    text = re.sub(r"\s+(?:key|keys)$", "", text, flags=re.I).strip()
    compound = _COMPOUND_KEYS.get(" ".join(text.lower().split()))
    if compound:
        return compound
    compact = re.sub(r"\s+", "", text)
    if compact.startswith("+") or compact.endswith("+") or "++" in compact:
        return None
    tokens = [token for token in re.split(r"[\s+]+", text) if token]
    if not tokens or len(tokens) > MAX_CHORD_KEYS:
        return None
    normalized: list[str] = []
    for token in tokens:
        lowered = token.lower()
        if not (_KEY_TOKEN.match(lowered) or lowered in _PUNCT_KEY_TOKENS):
            return None
        lowered = _KEY_ALIASES.get(lowered, lowered)
        normalized.append(lowered)
    return "+".join(normalized)


def _looks_like_path(target: str) -> bool:
    value = target.strip()
    if _PATH_PREFIX.match(value):
        return True
    if "/" in value or "\\" in value:
        return True
    if "." in value:
        extension = value.rsplit(".", 1)[-1].lower()
        return extension in _FILE_EXTENSIONS
    return False


def _resolve_app(target: str) -> str:
    name = " ".join(target.strip().split()).lower()
    try:
        from .allowlist import APP_ALIASES  # existing alias table, no IO
    except Exception:  # noqa: BLE001 - alias table is optional
        APP_ALIASES = {}
    for app, aliases in (APP_ALIASES or {}).items():
        if name == app or name in {str(alias).lower() for alias in aliases}:
            return app
    return name


def _parse_open(rest: str, name: str, raw: str) -> InstantCommand | None:
    if not rest:
        return None
    quoted = _quoted(rest)
    if quoted is not None:
        target = quoted.strip()
    else:
        if _unterminated_quote(rest):
            return None
        target = rest.strip()
        target = re.sub(r"^(?:the|my)\s+", "", target, flags=re.I).strip()
        target = re.sub(r"^file\s+", "", target, flags=re.I).strip()
        path_like = _looks_like_path(target)
        if not path_like:
            if _TRAILING_FOLDER.search(target):
                # "open the downloads folder" needs a path resolver; leave it
                # to the planner instead of guessing an app id.
                return None
            if _ARTICLE.match(target) or _TASKY.search(target):
                return None
            if target.endswith("."):
                target = target[:-1].rstrip()
    if not target or len(target) > MAX_OPEN_CHARS or not _printable(target):
        return None
    if _URL.match(target):
        return None  # links are not part of the instant subset
    return InstantCommand(name, {"target": target}, raw)


def _parse_wait(rest: str, raw: str) -> InstantCommand | None:
    match = _WAIT.fullmatch(f"wait {rest}".strip())
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    unit = (match.group(2) or "ms").lower()
    milliseconds = value * (1000.0 if unit.startswith("s") else 1.0)
    if not (0 <= milliseconds <= MAX_WAIT_MS):
        return None
    return InstantCommand("wait", {"ms": int(round(milliseconds))}, raw)


def _parse_scroll(rest: str, raw: str) -> InstantCommand | None:
    page = _SCROLL_PAGE.fullmatch(f"scroll {rest}".strip())
    if page:
        direction = page.group(1).lower()
        notches = DEFAULT_NOTCHES
        if page.group(2):
            notches = int(page.group(2))
        if not 1 <= notches <= MAX_NOTCHES:
            return None
        return InstantCommand(
            "scroll",
            {"delta": notches * NOTCH_PX, "direction": direction},
            raw,
        )
    xy = _SCROLL_XY.fullmatch(f"scroll {rest}".strip())
    if xy:
        x, y, dx, dy = (int(value) for value in xy.groups())
        if not (0 <= x <= MAX_COORD and 0 <= y <= MAX_COORD):
            return None
        if dx != 0 or dy == 0:
            return None  # only vertical scrolling is part of the subset
        return InstantCommand(
            "scroll",
            {
                "x": x,
                "y": y,
                "delta": abs(dy),
                "direction": "down" if dy > 0 else "up",
            },
            raw,
        )
    return None


def _parse_click(rest: str, raw: str, *, noun: str | None = None) -> InstantCommand | None:
    tail = rest.strip()
    tokens = [token for token in re.split(r"[\s,]+", tail) if token]
    x = y = None
    button = "right" if noun == "right" else "left"
    count = 1
    index = 0
    if len(tokens) >= 2 and re.fullmatch(r"-?\d+", tokens[0]) and re.fullmatch(r"-?\d+", tokens[1]):
        x, y = int(tokens[0]), int(tokens[1])
        index = 2
    for token in tokens[index:]:
        lowered = token.lower()
        if lowered in {"left", "right", "middle"}:
            button = lowered
        elif re.fullmatch(r"x[1-3]", lowered):
            count = int(lowered[1:])
        else:
            return None
    if x is not None and y is not None:
        if not (0 <= x <= MAX_COORD and 0 <= y <= MAX_COORD):
            return None
    args: dict[str, Any] = {"button": button, "count": count}
    if x is not None and y is not None:
        args["x"] = x
        args["y"] = y
    if noun == "double":
        args["count"] = 2
    return InstantCommand("click", args, raw)


def _parse_type(rest: str, name: str, raw: str) -> InstantCommand | None:
    if not rest:
        return None
    quoted = _quoted(rest)
    if quoted is not None:
        text = quoted
    else:
        if _unterminated_quote(rest):
            return None
        text = rest
        if _ARTICLE.match(text) or _TASKY.search(text):
            return None
    if len(text) > MAX_TYPE_CHARS or not _printable(text):
        return None
    return InstantCommand(name, {"text": text}, raw)


# --------------------------------------------------------------------------
# public parsing API
# --------------------------------------------------------------------------
def parse_instant(line: str) -> InstantCommand | None:
    """Parse one instant command line, or return ``None`` (send to the model)."""
    if not isinstance(line, str):
        return None
    raw = line.strip()
    if not raw or "\n" in raw or "\r" in raw or len(raw) > 4000:
        return None
    text = _clean(raw)
    text = _POLITE.sub("", text).strip()
    if not text:
        return None
    if _SCREENSHOT.fullmatch(text):
        return InstantCommand("screenshot", {}, raw)
    verb, _, rest = text.partition(" ")
    verb = verb.lower()
    rest = rest.strip()
    if verb in {"open", "launch"}:
        return _parse_open(rest, verb, raw)
    if verb == "wait":
        return _parse_wait(rest, raw)
    if verb == "scroll":
        return _parse_scroll(rest, raw)
    if verb in {"press", "key"}:
        if not rest:
            return None
        chord = _parse_chord(rest)
        if chord is None:
            return None
        return InstantCommand("press", {"keys": chord}, raw)
    if verb in {"type", "paste"}:
        return _parse_type(rest, verb, raw)
    if verb == "click":
        return _parse_click(rest, raw)
    if verb == "double":
        if rest.lower().startswith("click"):
            return _parse_click(rest[5:], raw, noun="double")
        return _parse_click(rest, raw, noun="double")
    if verb == "right" and rest.lower().startswith("click"):
        return _parse_click(rest[5:], raw, noun="right")
    return None


def is_instant(line: str) -> bool:
    """True when ``line`` is a supported instant command."""
    return parse_instant(line) is not None


# --------------------------------------------------------------------------
# command -> CUA action mapping
# --------------------------------------------------------------------------
def _to_action(command: InstantCommand) -> tuple[str, str, dict[str, Any]]:
    name = command.name
    args = command.args
    if name == "open":
        target = str(args.get("target") or "")
        if _looks_like_path(target):
            return "local", "local_open", {"path": target}
        return _resolve_app(target), "open", {}
    if name == "launch":
        return _resolve_app(str(args.get("target") or "")), "open", {}
    if name == "screenshot":
        return DEFAULT_APP, "screenshot", {}
    if name == "wait":
        return DEFAULT_APP, "wait", {"seconds": float(args.get("ms") or 0) / 1000.0}
    if name == "scroll":
        params: dict[str, Any] = {
            "delta": int(args.get("delta") or 0),
            "direction": str(args.get("direction") or "down"),
        }
        if "x" in args:
            params["x"] = int(args["x"])
            params["y"] = int(args["y"])
        return DEFAULT_APP, "scroll", params
    if name == "press":
        return DEFAULT_APP, "key", {"key": str(args.get("keys") or "")}
    if name in {"type", "paste"}:
        return DEFAULT_APP, "type", {"text": str(args.get("text") or "")}
    if name == "click":
        params = {
            "button": str(args.get("button") or "left"),
            "count": int(args.get("count") or 1),
        }
        if "x" in args:
            params["x"] = int(args["x"])
            params["y"] = int(args["y"])
        return DEFAULT_APP, "click", params
    raise ValueError(f"unknown instant command {name!r}")


# --------------------------------------------------------------------------
# execution API
# --------------------------------------------------------------------------
def _risk_payload(risk: RiskDecision) -> dict[str, str]:
    return {
        "decision": risk.decision,
        "category": risk.category,
        "reason": risk.reason,
        "rule": risk.rule,
    }


def _result(
    ok: bool,
    status: str,
    text: str,
    action: Mapping[str, Any] | None,
    error: str,
    risk: RiskDecision | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": bool(ok),
        "status": status,
        "text": text,
        "action": dict(action) if action is not None else None,
        "error": error,
    }
    if risk is not None:
        result["risk"] = _risk_payload(risk)
    return result


def run_instant(
    workspace: str | Path,
    line: str,
    *,
    session_id: str = "",
    provider: str = "",
    approval_mode: str = "manual",
    auto_apps: Sequence[str] = (),
    service: Any = None,
) -> dict[str, Any]:
    """Run one instant command through the CUA service without a model call.

    Returns ``{"ok", "status", "text", "action", "error"}`` plus a ``"risk"``
    dict (decision/category/reason/rule) for auditability.  ``status`` is the
    CUA action status (``done``, ``pending_approval``, ``failed``,
    ``cancelled``, ``timed_out``, ...) with two synthetic values:
    ``unparsed`` (not an instant command) and ``refused`` (risk gate deny).

    An ``allow`` action in ``auto`` approval mode is created already approved;
    a ``confirm`` action is always a manual pending action with
    ``no_approval_expiry=True`` even in auto mode; a ``deny`` action never
    reaches the service.
    """
    command = parse_instant(line)
    if command is None:
        return _result(False, "unparsed", "", None, "not an instant command")
    try:
        app, action, params = _to_action(command)
    except ValueError as exc:
        return _result(False, "invalid", "", None, str(exc))
    risk = classify_tool_action(app, action, params)
    if risk.decision == DENY:
        return _result(False, "refused", risk.reason, None, risk.reason, risk)
    if service is None:
        from .service import get_cua_service

        service = get_cua_service(workspace)
    auto = str(approval_mode or "").strip().lower() == "auto" and risk.decision == ALLOW
    try:
        requested = service.request_action(
            call_id="instant_" + uuid.uuid4().hex[:12],
            app=app,
            action=action,
            params=params,
            session_id=str(session_id or INSTANT_SESSION_ID),
            model_fingerprint=str(provider or "instant"),
            timeout_seconds=None,
            extra_apps=tuple(auto_apps or ()),
            auto_approve=auto,
            auto_reason=AUTO_REASON if auto else "",
            no_approval_expiry=not auto,
        )
    except CuaError as exc:
        return _result(False, "error", exc.message, None,
                       f"{exc.code}: {exc.message}", risk)
    requested = requested if isinstance(requested, Mapping) else {}
    action_id = str(requested.get("action_id") or "")
    if not action_id:
        return _result(False, "error", "CUA service returned no action id", None,
                       "cua_no_action_id", risk)
    try:
        final = service.wait_for_result(action_id)
    except CuaError as exc:
        return _result(False, "error", exc.message, requested,
                       f"{exc.code}: {exc.message}", risk)
    final = final if isinstance(final, Mapping) else {}
    status = str(final.get("status") or requested.get("status") or "unknown")
    if status == "done":
        text = str(final.get("result") or "")
        return _result(True, status, text or "done", final, "", risk)
    if status == "pending_approval":
        # Not an error: the action exists and waits for the web approval dock.
        text = "Waiting for manual approval"
        if risk.decision == CONFIRM and risk.reason:
            text += f": {risk.reason}"
        return _result(False, status, text, final, "", risk)
    error = str(final.get("error") or status or "cua action failed")
    return _result(False, status, error, final, error, risk)


__all__ = [
    "AUTO_REASON", "DEFAULT_APP", "INSTANT_SESSION_ID", "InstantCommand",
    "is_instant", "parse_instant", "run_instant",
]
