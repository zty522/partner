"""Freefall-style line-command grammar for the Partner CUA planner.

One command per line; the planner executes each line as soon as it arrives.

    move X Y                              click X Y [left|right|middle] [xN]
    double X Y                            drag X1 Y1 X2 Y2
    scroll X Y DX DY                      inspect X Y W H
    screenshot [window]                   type "text"
    press KEY[+KEY]                       key KEY[+KEY]
    paste                                 wait MS
    say "short reply"                     note "text"
    done "summary"                        open "app-or-path"
    point "label" | point X Y "label"     clear
    task add "..." | task done ID         app "name" (alias: use)

Coordinates are **raw screen pixels** in the attached screenshot (origin
top-left), which is also what Partner's ``computer_use`` service expects: the
screenshot is shown at roughly 1024 px wide and carries a red grid every 100
screen pixels, so the model can read a target's screen coordinates off the
grid.  ``inspect`` maps to a cropped screenshot (``params.region``).

This module is deliberately import-light (standard library only) and has no
web/session imports.  It is shared with ``partner.cua.safety`` and
``partner.cua.instant``.

Why a separate parser instead of freefall's?  Partner's bridge exposes a
smaller action vocabulary than freefall's macOS actor, so every command also
knows its translation to the Partner ``computer_use`` tool call
(:meth:`Command.to_tool`).  Commands handled entirely by the planner
(``say``, ``note``, ``done``, ``point``, ``clear``, ``task``, ``app``) return
``None`` from ``to_tool``.

Lenient parsing: bullets, numbering, inline backticks, code fences, smart
quotes, commas between numbers and ``click(10, 20)`` all parse.  Prose lines
are not errors; they are collected (``ParsedLine.prose``) so a planner turn
that ends with plain prose can still produce a final answer.  Strict
validation still rejects unknown verbs that look like commands, unclosed
quotes, over-long lines, out-of-range waits, negative/non-numeric coordinates,
bad key combos and wrong argument counts.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: Partner's CUA app used when no ``app "name"`` command selected another one.
DEFAULT_APP = "desktop"

#: Hard limits (mirrors freefall's line limits where Partner has no reason to
#: differ).  A line is capped so a runaway model cannot force unbounded work.
MAX_LINE_CHARS = 4096
MAX_WAIT_MS = 10_000
MAX_TYPE_CHARS = 2_000
MAX_SAY_CHARS = 1_000
MAX_NOTE_CHARS = 2_000
MAX_DONE_CHARS = 4_000
MAX_OPEN_CHARS = 1_000
MAX_LABEL_CHARS = 200
MAX_TASK_TEXT_CHARS = 1_000
MAX_CLICK_COUNT = 3
MAX_COORDINATE = 100_000
MAX_SCROLL = 100_000
MAX_TASK_ID = 100_000

#: Commands that operate the pointer / screen (all map to a bridge action).
POINTER_COMMANDS = ("move", "click", "double", "drag", "scroll", "inspect", "screenshot")
#: Commands that feed input to the focused app (all map to a bridge action).
INPUT_COMMANDS = ("type", "press", "key", "paste", "wait")
#: Control commands handled by the planner itself (no bridge action).  ``open``
#: is the one control command that still becomes a bridge action.
UI_COMMANDS = ("say", "note", "done", "point", "clear", "task", "app", "use")
#: Every canonical command name accepted by :func:`parse_line`.
COMMAND_NAMES = frozenset(POINTER_COMMANDS + INPUT_COMMANDS + UI_COMMANDS + ("open",))
#: Commands that can change the outside world.  Safety rules and timing use
#: this set; ``screenshot``/``inspect``/``wait`` are not mutating.
MUTATING = frozenset(
    {"move", "click", "double", "drag", "scroll", "type", "press", "key", "paste", "open"}
)
#: Commands that dispatch a ``computer_use`` action (everything except the
#: planner-only UI commands and the ``app``/``use`` selector).
ACTION_COMMANDS = frozenset(
    set(POINTER_COMMANDS) | set(INPUT_COMMANDS) | {"open"}
)
#: Commands accepted in ``guide`` mode: the model teaches and points instead of
#: operating the computer.  Anything not listed here is refused with feedback.
GUIDE_ALLOWED_COMMANDS = ("say", "note", "point", "clear", "done")

VERB_ALIASES = {
    "doubleclick": "double",
    "double_click": "double",
    "dblclick": "double",
    "rightclick": "click",
    "right_click": "click",
    "mouse_move": "move",
    "hover": "move",
    "hotkey": "press",
    "keypress": "press",
    "sleep": "wait",
    "finish": "done",
    "write": "type",
    "launch": "open",
    "pointer": "point",
}

#: Partner app ids / aliases used by ``open "..."``.
OPEN_APP_ALIASES = {
    "excel": "excel",
    "xlsx": "excel",
    "word": "word",
    "docx": "word",
    "powerpoint": "powerpoint",
    "ppt": "powerpoint",
    "pptx": "powerpoint",
    "notepad": "notepad",
    "text": "notepad",
    "edge": "edge",
    "browser": "edge",
    "wechat": "wechat",
    "weixin": "wechat",
    "calc": "calc",
    "calculator": "calc",
    "explorer": "explorer",
    "desktop": "desktop",
    "fake": "fake",
}
#: Office/document suffixes that open in their own Partner app.
FILE_APP_BY_SUFFIX = {
    ".xlsx": "excel", ".xls": "excel", ".xlsm": "excel", ".csv": "excel",
    ".docx": "word", ".doc": "word",
    ".pptx": "powerpoint", ".ppt": "powerpoint",
    ".txt": "notepad", ".md": "notepad", ".log": "notepad",
}

# Keyboard names.  Windows is the product platform (ctrl is the shortcut key;
# win/cmd is the Windows key); names are canonicalised so the bridge receives
# one stable spelling.
MODIFIER_KEYS = {
    "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl",
    "alt": "alt", "option": "alt", "opt": "alt",
    "shift": "shift",
    "win": "win", "windows": "win", "cmd": "win", "command": "win", "super": "win", "meta": "win",
}
MODIFIER_NAMES = frozenset(MODIFIER_KEYS.values())
NAMED_KEYS = {
    "enter": "enter", "return": "enter",
    "escape": "escape", "esc": "escape",
    "tab": "tab", "space": "space", "spacebar": "space",
    "backspace": "backspace", "bksp": "backspace",
    "delete": "delete", "del": "delete",
    "insert": "insert", "ins": "insert",
    "home": "home", "end": "end",
    "pageup": "pageup", "pgup": "pageup", "page_up": "pageup",
    "pagedown": "pagedown", "pgdn": "pagedown", "page_down": "pagedown",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "capslock": "caps_lock", "caps_lock": "caps_lock",
    "printscreen": "print_screen", "print_screen": "print_screen", "prtsc": "print_screen",
    "pause": "pause", "menu": "menu", "contextmenu": "menu",
    "minus": "-", "plus": "+", "comma": ",", "period": ".", "dot": ".",
    "slash": "/", "backslash": "\\", "semicolon": ";", "colon": ":",
    "quote": "'", "apostrophe": "'", "equal": "=", "equals": "=",
    "bracketleft": "[", "bracketright": "]", "grave": "`", "backtick": "`",
}
NAMED_KEYS.update({f"f{i}": f"f{i}" for i in range(1, 13)})

_NUM = r"[-+]?\d+(?:\.\d+)?"
_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})
_PREFIX = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?")
_CALL = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\((.*)\)\s*;?$", re.S)
_VERB = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\b(.*)$", re.S)
_LABEL_ONLY = re.compile(r"^\s*(?:[-+]?\d|\(|\"|'|\[)")


class CommandError(ValueError):
    """Raised by :func:`require_command` when a line is not a valid command."""


@dataclass(frozen=True)
class Command:
    """One validated command line."""

    name: str
    args: Dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    index: int = 0
    #: The line exactly as the model wrote it (raw may be normalised).
    source: str = ""

    def summary(self) -> str:
        return self.raw or self.name

    def to_tool(self, *, app: str = DEFAULT_APP) -> Optional[Dict[str, Any]]:
        """Translate to a Partner ``computer_use`` call shape.

        Returns ``{"app", "action", "params"}`` for commands that operate the
        computer and ``None`` for planner-only commands (``say``, ``done``,
        ...).  ``open`` resolves its own app from the target (an app id, a file
        suffix, a URL, or a path opened with ``local_open``).
        """
        target = _normalise_app(app)
        a = self.args
        name = self.name
        if name == "move":
            return {"app": target, "action": "move", "params": {"x": a["x"], "y": a["y"]}}
        if name == "click":
            params: Dict[str, Any] = {"x": a["x"], "y": a["y"]}
            if a.get("button") and a["button"] != "left":
                params["button"] = a["button"]
            if int(a.get("count") or 1) > 1:
                params["count"] = int(a["count"])
            return {"app": target, "action": "click", "params": params}
        if name == "double":
            # Partner's bridge has a click action; a double click is one click
            # carrying count=2 (see the mapping table in the CUA planner doc).
            return {"app": target, "action": "click",
                    "params": {"x": a["x"], "y": a["y"], "count": 2}}
        if name == "drag":
            return {"app": target, "action": "drag",
                    "params": {"x1": a["x1"], "y1": a["y1"], "x2": a["x2"], "y2": a["y2"]}}
        if name == "scroll":
            # dy is the vertical amount; `delta` is the spelling Partner's
            # existing CUA playbook uses, so both are sent (the bridge reads
            # the one it knows).
            return {"app": target, "action": "scroll",
                    "params": {"x": a["x"], "y": a["y"], "dx": a["dx"], "dy": a["dy"],
                               "delta": a["dy"]}}
        if name == "inspect":
            inspect_params: Dict[str, Any] = {"region": [a["x"], a["y"], a["w"], a["h"]]}
            if a.get("attach"):
                inspect_params["attach"] = True
            return {"app": target, "action": "screenshot", "params": inspect_params}
        if name == "screenshot":
            params: Dict[str, Any] = {"window": True} if a.get("window") else {}
            if a.get("attach"):
                params = {**params, "attach": True}
            return {"app": target, "action": "screenshot", "params": params}
        if name == "type":
            return {"app": target, "action": "type", "params": {"text": a["text"]}}
        if name in ("press", "key"):
            return {"app": target, "action": "key", "params": {"key": a["key"]}}
        if name == "paste":
            return {"app": target, "action": "key", "params": {"key": "ctrl+v"}}
        if name == "wait":
            return {"app": target, "action": "wait",
                    "params": {"seconds": round(float(a["ms"]) / 1000.0, 3)}}
        if name == "open":
            return open_target_to_tool(a.get("text", ""))
        return None


@dataclass(frozen=True)
class ParsedLine:
    """Result of parsing one line.

    ``kind`` is one of ``command`` / ``error`` / ``prose`` / ``comment`` /
    ``blank``.  Commands expose ``.command`` (name/args/raw); rejected lines
    expose ``.error``; natural-language lines expose ``.prose``.
    """

    raw: str = ""
    kind: str = "blank"
    command: Optional[Command] = None
    error: str = ""
    prose: str = ""
    index: int = 0
    source: str = ""

    @property
    def ok(self) -> bool:
        return self.kind == "command" and self.command is not None

    @property
    def is_error(self) -> bool:
        return self.kind == "error"


def require_command(parsed: ParsedLine) -> Command:
    """Return the command or raise :class:`CommandError` with its reason."""
    if parsed.command is None:
        raise CommandError(parsed.error or "not a command")
    return parsed.command


def _normalise_app(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if re.fullmatch(r"[a-z0-9_.-]{1,40}", text) else DEFAULT_APP


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def _unquote(text: str) -> str:
    s = str(text).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
        out: List[str] = []
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                out.append({"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}.get(nxt, "\\" + nxt))
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    return s


def _unterminated_quote(text: str) -> bool:
    """True when ``text`` opens a quote that never closes (a cut-off line)."""
    s = str(text).strip()
    if not s or s[0] not in "\"'":
        return False
    i = 1
    while i < len(s):
        if s[i] == "\\":
            i += 2
            continue
        if s[i] == s[0]:
            return False
        i += 1
    return True


def _clean(line: str) -> str:
    s = str(line or "").translate(_SMART).strip()
    s = _PREFIX.sub("", s, count=1).strip()
    s = s.strip("`").strip()
    s = _CALL.sub(r"\1 \2", s)
    if s.endswith(";"):
        s = s.rstrip(";").rstrip()
    return s


def parse_key_combo(text: str) -> Optional[str]:
    """Normalise ``KEY[+KEY]`` to ``mod+mod+key``; ``None`` when invalid.

    A single modifier is accepted (``press alt`` opens the Windows menu bar);
    a multi-key combo must end in a non-modifier key.
    """
    raw = str(text or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = _unquote(raw)
    raw = raw.replace(" ", "").replace("＋", "+")
    if not raw:
        return None
    parts = raw.split("+")
    if any(not part for part in parts):
        return None
    normalised: List[str] = []
    for part in parts:
        low = part.lower()
        if low in MODIFIER_KEYS:
            normalised.append(MODIFIER_KEYS[low])
            continue
        if low in NAMED_KEYS:
            normalised.append(NAMED_KEYS[low])
            continue
        if len(part) == 1 and part.isprintable() and part != "+":
            normalised.append(part)
            continue
        return None
    if len(normalised) > 1 and normalised[-1] in MODIFIER_NAMES:
        return None
    if len(normalised) != len(set(normalised)):
        return None
    return "+".join(normalised)


def _nums(tokens: Sequence[str], count: int) -> Optional[List[int]]:
    if len(tokens) < count:
        return None
    out: List[int] = []
    for token in tokens[:count]:
        if not re.fullmatch(_NUM, token):
            return None
        value = float(token)
        if not (-(2 ** 31) <= value <= 2 ** 31 - 1):
            return None
        out.append(int(round(value)))
    return out


def _in_range(x: int, y: int, width: Optional[int] = None,
              height: Optional[int] = None) -> bool:
    if x < 0 or y < 0 or x > MAX_COORDINATE or y > MAX_COORDINATE:
        return False
    if width is not None and x >= int(width):
        return False
    if height is not None and y >= int(height):
        return False
    return True


def _label_tail(tail: str) -> Optional[str]:
    """Optional quoted label after ``point X Y``: ``""`` absent, ``None`` bad."""
    tail = str(tail or "").strip()
    if tail.startswith(":"):
        tail = tail[1:].strip()
    if not tail:
        return ""
    if len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]:
        text = " ".join(_unquote(tail).split())
        if len(text) > MAX_LABEL_CHARS or not text.isprintable():
            return None
        return text
    return None


def open_target_to_tool(target: str) -> Dict[str, Any]:
    """Map ``open "<target>"`` to Partner's ``computer_use`` call shape.

    * a URL (``http(s)://`` / ``mailto:``) opens in ``edge``;
    * a path with a known Office/text suffix opens in that app with
      ``params.path``;
    * any other path-like target uses ``app="local", action="local_open"``
      (Partner's default-program opener);
    * a bare app id/alias (``excel``, ``word``, ``notepad``, ...) opens that
      app with no path.
    """
    text = str(target or "").strip()
    low = text.lower()
    if re.match(r"^[a-z][a-z0-9+.-]*://", low) or low.startswith("mailto:"):
        return {"app": "edge", "action": "open", "params": {"path": text}}
    suffix = os.path.splitext(text)[1].lower()
    path_like = ("\\" in text or "/" in text or bool(re.match(r"^[A-Za-z]:", text))
                 or text.startswith("~") or text.startswith("."))
    if suffix in FILE_APP_BY_SUFFIX or path_like:
        app = FILE_APP_BY_SUFFIX.get(suffix)
        if app:
            return {"app": app, "action": "open", "params": {"path": text}}
        return {"app": "local", "action": "local_open", "params": {"path": text}}
    if low in OPEN_APP_ALIASES:
        return {"app": OPEN_APP_ALIASES[low], "action": "open", "params": {}}
    if re.fullmatch(r"[a-z0-9_.-]{1,40}", low):
        return {"app": low, "action": "open", "params": {}}
    return {"app": DEFAULT_APP, "action": "open", "params": {}}


# ---------------------------------------------------------------------------
# parse_line
# ---------------------------------------------------------------------------


def _looks_like_call(rest: str) -> bool:
    """True when an unknown verb's arguments look like a command, not prose."""
    return bool(_LABEL_ONLY.match(str(rest or "")))


def parse_line(line: str, *, index: int = 0, width: Optional[int] = None,
               height: Optional[int] = None) -> ParsedLine:
    """Parse one line into a command, an error, prose, a comment or a blank.

    ``width``/``height`` are optional screen bounds in screen pixels; when
    given, pointer coordinates must fall inside them.  Negative coordinates are
    always rejected.
    """
    source = str(line if line is not None else "").rstrip("\r\n")
    if len(source) > MAX_LINE_CHARS:
        return ParsedLine(raw=source[:80], kind="error",
                          error=f"line longer than {MAX_LINE_CHARS} chars",
                          source=source[:200], index=index)
    s = _clean(source)
    if not s:
        return ParsedLine(raw="", kind="blank", source=source, index=index)
    if s.startswith("#") or s.startswith("//"):
        return ParsedLine(raw=s, kind="comment", source=source, index=index)
    match = _VERB.match(s)
    if not match:
        return ParsedLine(raw=s, kind="prose", prose=s, source=source, index=index)
    word = match.group(1)
    rest = match.group(2).strip()
    lower = word.lower()
    verb = VERB_ALIASES.get(lower, lower)
    capitalised = bool(word[:1].isupper())

    def prose() -> ParsedLine:
        return ParsedLine(raw=s, kind="prose", prose=s, source=source, index=index)

    def error(reason: str) -> ParsedLine:
        return ParsedLine(raw=s, kind="error", error=reason, source=source, index=index)

    def prose_or_error(reason: str) -> ParsedLine:
        # "Click the Apply button" is a sentence; "click the button" is a
        # malformed command.  A capitalised verb with a non-numeric argument
        # is prose, everything else is an error.
        if capitalised and not re.match(r"^\s*[-+]?\d", rest or ""):
            return prose()
        return error(reason)

    def ok(name: str, args: Dict[str, Any], *,
           raw: Optional[str] = None) -> ParsedLine:
        command = Command(name=name, args=args, raw=raw if raw is not None else s,
                          index=index, source=source)
        return ParsedLine(raw=command.raw, kind="command", command=command,
                          source=source, index=index)

    if verb not in COMMAND_NAMES:
        if _looks_like_call(rest):
            return error(f"unknown command {word!r}")
        return prose()

    # -- point (guide annotation): point "label" or point X Y "label" --------
    if verb == "point":
        if re.match(r"^\s*[-+]?\d", rest or ""):
            pm = re.match(rf"({_NUM})[\s,，]+({_NUM})(.*)$", rest, re.S)
            xy = _nums([pm.group(1), pm.group(2)], 2) if pm else None
            if xy is None:
                return error('point needs X Y "label"')
            if not _in_range(xy[0], xy[1], width, height):
                return error(f"point coordinates out of range: {xy[0]},{xy[1]}")
            label = _label_tail(pm.group(3) if pm else "")
            if label is None:
                return error('point X Y takes an optional quoted label: point X Y "label"')
            return ok("point", {"x": xy[0], "y": xy[1], "label": label})
        tail = rest[1:].strip() if rest.startswith(":") else rest
        if _unterminated_quote(tail):
            return error("unterminated quoted string")
        if not tail and capitalised:
            return prose()
        text = _unquote(tail)
        if not text.strip():
            return error('point needs a label: point "label"')
        if len(text) > MAX_LABEL_CHARS or not text.isprintable():
            return error(f"point needs one short label (1-{MAX_LABEL_CHARS} printable chars)")
        return ok("point", {"label": " ".join(text.split())})

    # -- string commands ----------------------------------------------------
    if verb in ("type", "say", "note", "done", "open"):
        tail = rest[1:].strip() if rest.startswith(":") else rest
        quoted = len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]
        if not quoted and capitalised:
            return prose()
        if _unterminated_quote(tail):
            return error("unterminated quoted string")
        text = _unquote(tail)
        if verb == "type":
            if not text:
                return error("type needs text")
            if len(text) > MAX_TYPE_CHARS:
                return error(f"type text longer than {MAX_TYPE_CHARS} chars")
        elif verb == "say":
            if not text.strip():
                return error("say needs text")
            if len(text) > MAX_SAY_CHARS:
                return error(f"say text longer than {MAX_SAY_CHARS} chars")
        elif verb == "note":
            if not text.strip():
                return error("note needs text")
            if len(text) > MAX_NOTE_CHARS:
                return error(f"note text longer than {MAX_NOTE_CHARS} chars")
        elif verb == "done":
            if len(text) > MAX_DONE_CHARS:
                return error(f"done text longer than {MAX_DONE_CHARS} chars")
        else:  # open
            if not text.strip():
                return error('open needs an app, path or link')
            if len(text) > MAX_OPEN_CHARS:
                return error(f"open target longer than {MAX_OPEN_CHARS} chars")
            if not text.isprintable():
                return error("open target must be one printable line")
        return ok(verb, {"text": text})

    tokens = [t for t in re.split(r"[\s,，]+", rest) if t]

    if verb in ("move", "double"):
        xy = _nums(tokens, 2) if len(tokens) == 2 else None
        if xy is None:
            return prose_or_error(f"{verb} needs X Y")
        if not _in_range(xy[0], xy[1], width, height):
            return error(f"{verb} coordinates out of range: {xy[0]},{xy[1]}")
        return ok(verb, {"x": xy[0], "y": xy[1]})

    if verb == "click":
        xy = _nums(tokens, 2) if len(tokens) >= 2 else None
        if xy is None:
            return prose_or_error("click needs X Y")
        if not _in_range(xy[0], xy[1], width, height):
            return error(f"click coordinates out of range: {xy[0]},{xy[1]}")
        button = "right" if lower in ("rightclick", "right_click") else "left"
        count = 1
        for token in tokens[2:]:
            low = token.lower()
            if low in ("left", "right", "middle"):
                button = low
            elif re.fullmatch(r"x[1-9]\d*", low):
                count = int(low[1:])
                if not 1 <= count <= MAX_CLICK_COUNT:
                    return error(f"click count must be 1-{MAX_CLICK_COUNT}")
            else:
                return error(f"unknown click option {token!r}")
        return ok("click", {"x": xy[0], "y": xy[1], "button": button, "count": count})

    if verb in ("drag", "scroll", "inspect"):
        arity = {"drag": "X1 Y1 X2 Y2", "scroll": "X Y DX DY", "inspect": "X Y W H"}[verb]
        toks = list(tokens)
        inspect_attach = False
        if verb == "inspect" and toks and toks[-1].lower() in ("show", "attach", "keep", "visible"):
            inspect_attach = True
            toks = toks[:-1]
        values = _nums(toks, 4) if len(toks) == 4 else None
        if values is None:
            return prose_or_error(f"{verb} needs {arity}")
        if verb == "drag":
            if not (_in_range(values[0], values[1], width, height)
                    and _in_range(values[2], values[3], width, height)):
                return error(f"drag coordinates out of range: "
                             f"{values[0]},{values[1]} -> {values[2]},{values[3]}")
            return ok("drag", {"x1": values[0], "y1": values[1],
                               "x2": values[2], "y2": values[3]})
        if verb == "scroll":
            if not _in_range(values[0], values[1], width, height):
                return error(f"scroll coordinates out of range: {values[0]},{values[1]}")
            if abs(values[2]) > MAX_SCROLL or abs(values[3]) > MAX_SCROLL:
                return error(f"scroll amount must be within +/-{MAX_SCROLL}")
            return ok("scroll", {"x": values[0], "y": values[1],
                                 "dx": values[2], "dy": values[3]})
        if values[2] <= 0 or values[3] <= 0:
            return error("inspect needs positive W H")
        if not _in_range(values[0], values[1], width, height):
            return error(f"inspect coordinates out of range: {values[0]},{values[1]}")
        if values[2] > MAX_COORDINATE or values[3] > MAX_COORDINATE:
            return error("inspect region too large")
        inspect_args: Dict[str, Any] = {"x": values[0], "y": values[1],
                                        "w": values[2], "h": values[3]}
        if inspect_attach:
            inspect_args["attach"] = True
        return ok("inspect", inspect_args)

    if verb in ("press", "key"):
        combo = parse_key_combo(rest)
        if combo is None:
            return prose_or_error(f"{verb} needs KEY[+KEY]")
        return ok(verb, {"key": combo, "keys": combo.split("+")})

    if verb == "paste":
        if rest:
            return error('paste takes no arguments; use type "..." to enter text')
        return ok("paste", {})

    if verb == "screenshot":
        window = False
        attach = False
        if rest:
            for token in re.split(r"[\s,]+", rest.lower().strip()):
                if token in ("window", "window=true", "window:true", "app"):
                    window = True
                elif token in ("show", "attach", "keep", "visible"):
                    attach = True
                elif token in ("full", "screen", "desktop"):
                    continue
                else:
                    return error("screenshot takes no arguments, 'window' or 'show'")
        shot_args: Dict[str, Any] = {"window": window}
        if attach:
            shot_args["attach"] = True
        return ok("screenshot", shot_args)

    if verb == "wait":
        values = _nums(tokens, 1) if len(tokens) == 1 else None
        if values is None:
            return prose_or_error("wait needs MS")
        if not 0 <= values[0] <= MAX_WAIT_MS:
            return error(f"wait must be 0-{MAX_WAIT_MS} ms")
        return ok("wait", {"ms": values[0]})

    if verb == "clear":
        if rest:
            return error("clear takes no arguments")
        return ok("clear", {})

    if verb == "task":
        parts = rest.split(None, 1)
        sub = parts[0].lower() if parts else ""
        tail = parts[1].strip() if len(parts) > 1 else ""
        if sub == "add":
            if _unterminated_quote(tail):
                return error("unterminated quoted string")
            text = _unquote(tail).strip()
            if not text:
                return error("task add needs text")
            if len(text) > MAX_TASK_TEXT_CHARS:
                return error(f"task text longer than {MAX_TASK_TEXT_CHARS} chars")
            return ok("task", {"op": "add", "text": text})
        if sub == "done":
            tid = _unquote(tail).strip()
            if not re.fullmatch(r"\d{1,18}", tid or ""):
                return error("task done needs a numeric ID")
            number = int(tid)
            if not 1 <= number <= MAX_TASK_ID:
                return error("task done needs a numeric ID")
            return ok("task", {"op": "done", "id": number})
        return error("task needs add|done")

    if verb in ("app", "use"):
        tail = rest[1:].strip() if rest.startswith(":") else rest
        if _unterminated_quote(tail):
            return error("unterminated quoted string")
        if not tail and capitalised:
            return prose()
        name = _unquote(tail).strip().lower()
        if not re.fullmatch(r"[a-z0-9_.-]{1,40}", name):
            return error("app needs one app id (letters, digits, _ . -)")
        return ok("app", {"app": name})

    return prose_or_error(f"unsupported command {verb!r}")


# ---------------------------------------------------------------------------
# Streaming line parser / parse_lines
# ---------------------------------------------------------------------------


_DSML_NAME_RE = re.compile(r'name\s*=\s*"([^"<\n]{1,200})')
_DSML_TEXT_RE = re.compile(r">([^<>\n]{1,300})<")
_DSML_INVOKE_RE = re.compile(r'invoke[^>\n]*name="([A-Za-z_][A-Za-z0-9_]*)"[^>\n]*>([^<]*)<')
_MARKUP_LINE_RE = re.compile(r"^\s*</?[A-Za-z_][\w:.-]*(?:\s[^>]*)?>\s*$")


def is_markup_line(line: str) -> bool:
    """True for a DSML/XML tool-call markup line (never a command or prose)."""
    s = str(line or "").strip()
    if not s:
        return False
    if "DSML" in s or "｜｜" in s or "function_calls" in s:
        return True
    return bool(_MARKUP_LINE_RE.match(s))


def _dsml_candidates(line: str) -> List[str]:
    """Extract command-line candidates from native tool-call (DSML) markup.

    deepseek-flash occasionally wraps a Freefall command in its native
    tool-call markup, e.g. ``<｜｜DSML｜｜ invoke name="inspect 0 0 200 1200...``.
    Their payload is either a usable command (``inspect 0 0 200 1200``) or
    ignored; raw markup must never become the prose final answer.
    """
    s = str(line or "")
    if not ("DSML" in s or "｜｜" in s or "function_calls" in s or "<invoke" in s):
        return []
    cands: List[str] = []
    for m in _DSML_INVOKE_RE.finditer(s):
        verb, text = m.group(1), _clean(m.group(2))
        if verb in COMMAND_NAMES and text:
            cands.append(f'{verb} "{text}"')
    for m in _DSML_NAME_RE.finditer(s):
        c = _clean(m.group(1))
        if c:
            cands.append(c)
    for m in _DSML_TEXT_RE.finditer(s):
        c = _clean(m.group(1))
        if c:
            cands.append(c)
    stripped = _clean(re.sub(r"[<>｜]+", " ", re.sub(r"<[^>]*>", " ", s)))
    if stripped:
        cands.append(stripped)
    return cands


@dataclass
class LineParser:
    """Incremental parser: feed streamed text, get complete lines back.

    ``feed`` returns parsed results for every complete line in the chunk; the
    incomplete tail stays buffered until a newline or :meth:`flush`.  Code
    fences toggle and are not parsed themselves (a one-line fenced command is
    still parsed).  Prose lines are returned *and* collected in ``prose``.
    """

    width: Optional[int] = None
    height: Optional[int] = None
    buffer: str = ""
    count: int = 0
    in_fence: bool = False
    prose: List[str] = field(default_factory=list)
    comments: List[str] = field(default_factory=list)
    _discarding: bool = False

    def feed(self, chunk: str) -> List[ParsedLine]:
        self.buffer += str(chunk or "")
        out: List[ParsedLine] = []
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            if self._discarding:
                self._discarding = False
                continue
            out.extend(self._line(line))
        if not self._discarding and len(self.buffer) > MAX_LINE_CHARS:
            # No newline yet and already too long to be a valid command:
            # report it once and drop the rest of the line.
            out.append(ParsedLine(
                raw=self.buffer[:80], kind="error", index=self.count,
                error=f"line longer than {MAX_LINE_CHARS} chars",
                source=self.buffer[:200]))
            self.buffer = ""
            self._discarding = True
        return out

    def flush(self) -> List[ParsedLine]:
        line, self.buffer = self.buffer, ""
        if self._discarding:
            self._discarding = False
            return []
        if not line.strip():
            return []
        return self._line(line)

    def _line(self, line: str) -> List[ParsedLine]:
        stripped = line.strip()
        if stripped.startswith("```"):
            self.in_fence = not self.in_fence
            rest = stripped.lstrip("`").strip()
            # ```text / ``` commands-language tag: ignore.  A fenced command
            # on the fence line itself (```click 1 2```) still parses.
            if not rest:
                return []
            if (re.fullmatch(r"[A-Za-z0-9_+-]+", rest)
                    and rest.lower() not in COMMAND_NAMES
                    and rest.lower() not in VERB_ALIASES):
                return []
            line = rest
        if ("DSML" in line or "｜｜" in line or "function_calls" in line
                or is_markup_line(line)):
            out: List[ParsedLine] = []
            for cand in _dsml_candidates(line):
                parsed = parse_line(cand, index=self.count, width=self.width, height=self.height)
                if parsed.kind == "command":
                    self.count += 1
                    out.append(parsed)
            # Markup is never prose: a model that falls back to tool-call markup
            # must not turn its raw markup into the final user-facing answer.
            return out
        parsed = parse_line(line, index=self.count, width=self.width, height=self.height)
        if parsed.kind == "command":
            self.count += 1
        elif parsed.kind == "prose":
            if parsed.prose:
                self.prose.append(parsed.prose)
        elif parsed.kind == "comment":
            if parsed.raw:
                self.comments.append(parsed.raw)
            return []
        elif parsed.kind == "blank":
            return []
        return [parsed]


def parse_lines(text: str, *, width: Optional[int] = None,
                height: Optional[int] = None) -> List[ParsedLine]:
    """Parse a whole model reply (streaming rules apply) into results."""
    parser = LineParser(width=width, height=height)
    return parser.feed(str(text or "")) + parser.flush()


__all__ = [
    "ACTION_COMMANDS",
    "COMMAND_NAMES",
    "Command",
    "CommandError",
    "DEFAULT_APP",
    "GUIDE_ALLOWED_COMMANDS",
    "INPUT_COMMANDS",
    "LineParser",
    "MAX_DONE_CHARS",
    "MAX_LABEL_CHARS",
    "MAX_LINE_CHARS",
    "MAX_NOTE_CHARS",
    "MAX_OPEN_CHARS",
    "MAX_SAY_CHARS",
    "MAX_TYPE_CHARS",
    "MAX_WAIT_MS",
    "MUTATING",
    "POINTER_COMMANDS",
    "ParsedLine",
    "UI_COMMANDS",
    "VERB_ALIASES",
    "open_target_to_tool",
    "parse_key_combo",
    "parse_line",
    "parse_lines",
    "require_command",
]
