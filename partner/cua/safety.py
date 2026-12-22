"""Deterministic CUA risk gate (pure module: no I/O, no service imports).

The Freefall-style planner executes actions that a model wrote as command
lines.  This module is the server-side risk gate in front of that execution:

* ``classify_tool_action`` is the primary hook: the planner calls it with the
  ``computer_use`` app/action/params it is about to dispatch and handles the
  returned :class:`RiskDecision` (``allow`` / ``confirm`` / ``deny``).
* ``classify_command`` maps a Freefall-style line command (name + parsed
  args) to the same decision.
* ``run_instant`` (``partner.cua.instant``) uses the same gate for no-model
  direct commands.
* ``normalize_engine_mode`` / ``mode_allows`` implement the drive / dry-run /
  guide engine modes.

Decisions are deterministic and conservative: risky categories default to
``confirm`` (which must be shown as a manual approval even in auto approval
mode); ``deny`` is reserved for operations that cannot be undone (formatting a
disk, ``dd`` to a device, ``rm -rf /``, wiping a Windows drive root, destroying
shadow copies) and for typed text that spells such a command.  Everything else
keeps the normal approval path.

Rule table
----------
Rules are small functions returning a :class:`RiskDecision` or ``None``; they
are combined by severity (``deny`` > ``confirm`` > ``allow``) and, for ties,
by their order in ``_RULES``.  Adding a rule means appending to that tuple.

The module never reads files, calls a network, imports the CUA service or the
safety policy package.  Context parameters ``task`` (the user request text) and
``recent`` (recent command names, e.g. a preceding ``type``) are the only
extra signals.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

ALLOW = "allow"
CONFIRM = "confirm"
DENY = "deny"

#: Risk categories used in audit/reports.  ``normal`` is the default.
CATEGORIES: tuple[str, ...] = (
    "normal", "message", "delete", "payment", "credentials", "exit", "system",
    "credential_input",
)

ENGINE_MODES: tuple[str, ...] = ("drive", "dry_run", "guide", "background")

#: Guide mode only shows and explains; it never acts.  Used when the command
#: grammar module (``partner.cua.commands``) does not expose its own tuple.
FALLBACK_GUIDE_COMMANDS: frozenset[str] = frozenset(
    {"say", "note", "point", "clear", "done", "open_links"}
)


@dataclass(frozen=True)
class RiskDecision:
    """Result of the deterministic risk gate.

    ``decision`` is one of ``allow`` / ``confirm`` / ``deny``; ``category``
    names the risk family and ``reason`` is a short human-readable sentence.
    ``rule`` names the rule that fired (stable for tests and audits).
    """

    decision: str = ALLOW
    category: str = "normal"
    reason: str = ""
    rule: str = ""


_ALLOW = RiskDecision()


# --------------------------------------------------------------------------
# keyword tables (English + Chinese)
# --------------------------------------------------------------------------
# Intent words for "this task sends something".  App names (wechat/mail) are
# intentionally NOT here: reading messages must not look like sending.
_SEND_INTENT: tuple[str, ...] = (
    "send", "send message", "send a message", "send email", "send an email",
    "send mail", "reply", "respond to", "submit", "post", "publish", "share",
    "forward", "tweet", "发送", "发消息", "发信息", "发给", "发邮件", "回消息",
    "回邮件", "回复", "提交", "发布", "转发", "分享",
)
_SEND_TARGET: tuple[str, ...] = (
    "send", "send now", "send message", "reply", "submit", "post", "publish",
    "share", "forward", "tweet", "发送", "回复", "提交", "发布", "转发", "分享",
)
_DELETE_INTENT: tuple[str, ...] = (
    "delete", "remove", "erase", "wipe", "clear", "purge", "uninstall",
    "format", "trash", "discard", "删除", "删掉", "移除", "清空", "清理",
    "格式化", "卸载", "丢弃",
)
_DELETE_TARGET: tuple[str, ...] = (
    "delete", "remove", "erase", "trash", "discard", "clear", "wipe",
    "uninstall", "delete all", "remove all", "删除", "移除", "清空", "清理",
    "卸载", "丢弃", "永久删除",
)
_PAYMENT_TARGET: tuple[str, ...] = (
    "pay", "pay now", "payment", "purchase", "buy", "checkout", "place order",
    "confirm payment", "donate", "subscribe", "transfer", "top up",
    "支付", "付款", "转账", "购买", "下单", "充值", "结算", "缴费", "订阅",
    "打款", "立即支付", "确认支付",
)
_PAYMENT_KEYWORDS: tuple[str, ...] = (
    "pay", "payment", "checkout", "purchase", "buy", "donate", "subscribe",
    "subscription", "top up", "topup", "place order", "transfer money",
    "wire transfer", "bank transfer", "transfer funds", "send money",
    "支付", "付款", "转账", "打款", "充值", "下单", "购买", "结算", "缴费",
    "买单", "订阅", "收款",
)
_CREDENTIAL_KEYWORDS: tuple[str, ...] = (
    "password", "passwd", "passcode", "pwd", "api key", "api_key", "apikey",
    "access token", "auth token", "token", "secret", "credential", "otp",
    "verification code", "2fa", "password", "密码", "口令", "验证码",
    "校验码", "密钥", "令牌", "凭据", "登录密码",
)
_CREDENTIAL_FIELD: tuple[str, ...] = (
    "password", "passwd", "passcode", "pwd", "secret", "token", "api key",
    "api_key", "apikey", "otp", "verification code", "one-time code", "2fa",
    "密码", "口令", "验证码", "校验码", "密钥", "令牌", "凭据",
)
_EXIT_TARGET: tuple[str, ...] = (
    "close", "close window", "quit", "exit", "log out", "log off", "sign out",
    "shutdown", "shut down", "restart", "reboot", "power off",
    "关闭", "退出", "注销", "登出", "关机", "重启",
)
_SYSTEM_TARGET: tuple[str, ...] = (
    "registry", "regedit", "registry editor", "format", "format disk",
    "diskpart", "disk management", "shutdown", "restart", "reboot",
    "power off", "task manager", "注册表", "注册表编辑器", "格式化",
    "磁盘管理", "磁盘分区", "任务管理器",
)
# Key chords (any order, superset matches) that mean a send/delete/close/system
# action.  Keys are normalized by ``_normalize_key`` before matching.
_SEND_CHORDS: tuple[frozenset[str], ...] = (
    frozenset({"ctrl", "enter"}),
    frozenset({"cmd", "enter"}),
    frozenset({"ctrl", "shift", "enter"}),
    frozenset({"alt", "s"}),
    frozenset({"cmd", "shift", "d"}),
)
_DELETE_CHORDS: tuple[frozenset[str], ...] = (
    frozenset({"shift", "delete"}),
    frozenset({"cmd", "delete"}),
    frozenset({"cmd", "shift", "delete"}),
    frozenset({"cmd", "alt", "delete"}),
)
_CLOSE_CHORDS: tuple[frozenset[str], ...] = (
    frozenset({"alt", "f4"}),
    frozenset({"ctrl", "f4"}),
    frozenset({"ctrl", "w"}),
    frozenset({"ctrl", "q"}),
    frozenset({"cmd", "q"}),
    frozenset({"cmd", "w"}),
    frozenset({"cmd", "alt", "w"}),
)
_SYSTEM_CHORDS: tuple[frozenset[str], ...] = (
    frozenset({"cmd", "r"}),       # Windows Run dialog
    frozenset({"cmd", "l"}),       # Windows lock / session switch
    frozenset({"ctrl", "alt", "delete"}),
)
_MESSAGING_APPS = frozenset(
    {
        "wechat", "weixin", "wecom", "qq", "dingtalk", "dingding", "feishu",
        "lark", "telegram", "whatsapp", "signal", "slack", "teams", "discord",
        "mail", "outlook", "thunderbird", "gmail", "foxmail", "spark",
    }
)
_FILE_MANAGER_APPS = frozenset(
    {
        "explorer", "file explorer", "files", "file manager", "filemanager",
        "desktop", "finder", "nautilus", "dolphin", "thunar", "recycle bin",
        "windows explorer", "onedrive",
    }
)

# Actions/commands handled by each rule family.
_KEY_ACTIONS = frozenset(
    {"key", "press", "hotkey", "keypress", "key_press", "presskey"}
)
_TYPE_ACTIONS = frozenset(
    {"type", "paste", "write", "fill", "input", "type_text", "el_type"}
)
_CLICK_ACTIONS = frozenset(
    {
        "click", "double", "double_click", "doubleclick", "dblclick",
        "rightclick", "right_click", "el_press",
    }
)
_WRITE_ACTIONS = frozenset({"local_write", "write_file"})
_SHELL_ACTIONS = frozenset(
    {"local_run", "run", "shell", "exec", "terminal", "local_exec"}
)

# Actions that can commit a payment while a payment task is in progress.
_PAYMENT_TASK_ACTIONS = (
    _CLICK_ACTIONS | _TYPE_ACTIONS | _KEY_ACTIONS | _SHELL_ACTIONS
    | frozenset({"open", "launch", "local_open", "drag"})
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}", re.I),
    re.compile(r"(?:password|passwd|pwd|secret|token|api[_-]?key)\s*[:=]\s*\S+", re.I),
    re.compile(r"(?:密码|口令|密钥|令牌|验证码)\s*[:：是]?\s*\S+"),
)
# 13-19 digit card-like number (grouped or continuous).
_CARD_PATTERN = re.compile(r"(?<!\d)(?:\d{4}[ -]?){3}\d{1,7}(?!\d)|(?<!\d)\d{13,19}(?!\d)")

# --------------------------------------------------------------------------
# shell command guards (applied to ``local_run`` commands and typed text)
# --------------------------------------------------------------------------
# Command position: start of string, after a shell separator / newline / open
# parenthesis, optionally after "sudo"/"doas" and a "cmd /c" wrapper.
_CMD_PREFIX = (
    r"(?:^|[\n;&|(]\s*)(?:(?:sudo|doas)\s+)?"
    r"(?:(?:cmd(?:\.exe)?)\s+/[cCkK]\s+)?"
)
_DANGEROUS_ROOTS = (
    r"[A-Za-z]:[\\/]?\*?"
    r"|[A-Za-z]:[\\/](?:Windows|System32|Users|Program Files(?: \(x86\))?)(?:[\\/]\*?)?"
    r"|%SystemDrive%[\\/]?\*?"
    r"|\$env:SystemDrive[\\/]?\*?"
)

_SHELL_DENY_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "format_drive",
        re.compile(
            _CMD_PREFIX
            + r"format(?:\.com|\.exe)?\s+(?:[^\n;&|]*?\s)?(?:[A-Za-z]:|/dev/)",
            re.I,
        ),
        "formats a disk or device (cannot be undone)",
    ),
    (
        "mkfs",
        re.compile(_CMD_PREFIX + r"mkfs(?:\.[A-Za-z0-9]+)?\b", re.I),
        "creates a filesystem on a device (cannot be undone)",
    ),
    (
        "dd_device",
        re.compile(
            _CMD_PREFIX + r"dd\b[^\n;&|]*\bof=(?:/dev/|[A-Za-z]:|\\\\|//)", re.I
        ),
        "writes raw data to a device or drive (cannot be undone)",
    ),
    (
        "rm_root",
        re.compile(
            _CMD_PREFIX
            + r"rm\s+(?=[^\n;&|]*?(?:--recursive|-[A-Za-z]*[rR][A-Za-z]*))"
            + r"[^\n;&|]*?\s[\"']?(?:/\*?|~/?\*?|\$HOME/?\*?|\$\{HOME\}/?\*?"
            + r"|/home/?\*?|/etc/?\*?|/usr/?\*?|/var/?\*?|/bin/?\*?|/dev/?\*?"
            + r"|/boot/?\*?|[A-Za-z]:[\\/]?\*?)[\"']?(?=\s|$|[;&|])",
            re.I,
        ),
        "recursively deletes a filesystem root or system directory",
    ),
    (
        "windows_del_root",
        re.compile(
            _CMD_PREFIX
            + r"(?:del|erase|rd|rmdir|deltree)\b(?:\s+/[A-Za-z](?::\S+)?)*\s+"
            + r"[\"']?(?:" + _DANGEROUS_ROOTS + r")[\"']?(?=\s|$|[;&|])",
            re.I,
        ),
        "deletes a drive root, a Windows directory or a user tree",
    ),
    (
        "powershell_del_root",
        re.compile(
            _CMD_PREFIX
            + r"(?:remove-item|ri)\b(?=[^\n;&|]*-recurse\b)[^\n;&|]*?\s"
            + r"[\"']?(?:" + _DANGEROUS_ROOTS + r")[\"']?(?=\s|$|[;&|])",
            re.I,
        ),
        "recursively deletes a drive root, a Windows directory or a user tree",
    ),
    (
        "diskpart_clean",
        re.compile(_CMD_PREFIX + r"diskpart\b[^\n;&|]*\bclean\b", re.I),
        "erases a disk with diskpart clean (cannot be undone)",
    ),
    (
        "vssadmin_delete",
        re.compile(
            _CMD_PREFIX + r"vssadmin\b[^\n;&|]*\bdelete\s+shadows\b", re.I
        ),
        "deletes volume shadow copies / restore points (cannot be undone)",
    ),
    (
        "wmic_shadowcopy_delete",
        re.compile(
            _CMD_PREFIX + r"wmic\b[^\n;&|]*\bshadowcopy\s+delete\b", re.I
        ),
        "deletes volume shadow copies / restore points (cannot be undone)",
    ),
)

_SHELL_CONFIRM_RULES: tuple[tuple[str, str, re.Pattern[str], str], ...] = (
    (
        "delete",
        "shell_delete",
        re.compile(
            r"\b(?:rm|rmdir|unlink|shred|trash|deltree)\b"
            r"|\b(?:del|erase|rd)(?:\.exe)?\b"
            r"|\bremove-item\b"
            r"|\b(?:git\s+clean|dd)\b",
            re.I,
        ),
        "deletes files or data",
    ),
    (
        "payment",
        "shell_payment",
        re.compile(
            r"\b(?:paypal|alipay|stripe|checkout|payment|purchase)\b"
            r"|\bpay\b"
            r"|支付|付款|转账|打款|充值|下单|购买|结算",
            re.I,
        ),
        "performs a payment or transfer",
    ),
    (
        "message",
        "shell_message",
        re.compile(
            r"\b(?:sendmail|send-mailmessage|mailx|mutt|blat|msg)\b"
            r"|\bmailto:"
            r"|\bstart\s+mailto:"
            r"|\b(?:curl|wget)\b[^\n;&|]*(?:-x\s*(?:post|put)|-d\s|--data|--form|-f\s)"
            r"|\bwget\b[^\n;&|]*--post-data"
            r"|\binvoke-(?:restmethod|webrequest)\b[^\n;&|]*-method\s+(?:post|put|patch)",
            re.I,
        ),
        "sends a message or data",
    ),
    (
        "exit",
        "shell_exit",
        re.compile(
            r"\b(?:shutdown|reboot|poweroff|power-off|halt|logoff|logout|exit|quit)\b"
            r"|\b(?:restart-computer|stop-computer)\b",
            re.I,
        ),
        "shuts down, reboots or exits",
    ),
    (
        "system",
        "shell_system",
        re.compile(
            r"\breg(?:\.exe)?\s+(?:add|delete|import|restore|copy|load|unload|save)\b"
            r"|\bregedit(?:\.exe)?\b"
            r"|\bsc(?:\.exe)?\s+(?:stop|delete|config|start|pause|continue|failure)\b"
            r"|\bnet(?:\.exe)?\s+(?:stop|start|pause|continue|user|localgroup|share|use)\b"
            r"|\b(?:stop|restart|set|new|remove|suspend)-service\b"
            r"|\bservice\.exe\b"
            r"|\bwmic\b"
            r"|\bbcdedit\b|\bbootrec\b|\bchkdsk\b|\bsfc\b|\bcipher\b"
            r"|\bdiskpart\b|\bclear-disk\b|\binitialize-disk\b"
            r"|\bformat-volume\b|\bremove-partition\b|\bremove-volume\b"
            r"|\btaskkill\b|\bstop-process\b|\b(?:pkill|killall|kill)\b"
            r"|\b(?:invoke-expression|iex)\b"
            r"|\bpowershell(?:\.exe)?\b[^\n;&|]*-enc(?:odedcommand)?\b"
            r"|\b(?:sudo|doas|runas)\b"
            r"|\b(?:takeown|icacls)\b"
            r"|\bformat(?:\.com|\.exe)?(?=\s|$)"
            r"|\bmkfs(?:\.[a-z0-9]+)?\b",
            re.I,
        ),
        "changes system state, services or processes",
    ),
)

_ENGINE_ALIASES: dict[str, str] = {
    "drive": "drive", "driving": "drive", "live": "drive", "auto": "drive",
    "execute": "drive", "run": "drive", "act": "drive",
    "dry_run": "dry_run", "dry-run": "dry_run", "dryrun": "dry_run",
    "dry run": "dry_run", "plan": "dry_run", "planning": "dry_run",
    "preview": "dry_run",
    "guide": "guide", "guided": "guide", "show": "guide", "observe": "guide",
    "demonstrate": "guide",
    "background": "background", "accessibility": "background", "accessibility_background": "background",
}

_KEY_ALIASES: dict[str, str] = {
    "return": "enter",
    "enter": "enter",
    "del": "delete",
    "forwarddelete": "delete",
    "forward_delete": "delete",
    "option": "alt",
    "opt": "alt",
    "command": "cmd",
    "win": "cmd",
    "windows": "cmd",
    "super": "cmd",
    "meta": "cmd",
    "control": "ctrl",
    "escape": "esc",
    "spacebar": "space",
    "pgup": "pageup",
    "pgdn": "pagedown",
}
_COMPOUND_KEYS = {
    "page up": "pageup",
    "page down": "pagedown",
    "caps lock": "capslock",
    "print screen": "printscreen",
    "space bar": "space",
}


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _app_name(app: str) -> str:
    name = _text(app).strip().lower().replace("\\", "/").rsplit("/", 1)[-1]
    if name.endswith(".exe"):
        name = name[:-4]
    return name.strip()


def _mentions(text: str, keywords: Iterable[str]) -> str:
    """Return the matched keyword, or "" when none matches.

    ASCII keywords match on word boundaries (so ``pay`` does not match
    ``payroll``); CJK keywords match as substrings.
    """
    low = " ".join(str(text or "").lower().split())
    if not low:
        return ""
    for keyword in keywords:
        word = " ".join(str(keyword).lower().split())
        if not word:
            continue
        if word.isascii() and re.fullmatch(r"[a-z0-9_ +./-]+", word):
            if re.search(r"(?<![a-z0-9_])" + re.escape(word) + r"(?![a-z0-9_])", low):
                return keyword
        elif word in low:
            return keyword
    return ""


def _normalize_key(token: str) -> str:
    key = str(token or "").strip().lower()
    return _KEY_ALIASES.get(key, key)


def _chords_for(value: Any) -> list[frozenset[str]]:
    """Parse a key/keys/combination value into normalized chords."""
    if isinstance(value, (list, tuple, set)):
        items = [str(item).strip().lower() for item in value if str(item).strip()]
        if not items:
            return []
        if any("+" in item for item in items):
            out: list[frozenset[str]] = []
            for item in items:
                out.extend(_chords_for(item))
            return out
        return [frozenset(_normalize_key(item) for item in items)]
    if not isinstance(value, str):
        return []
    raw = " ".join(value.strip().lower().split())
    if not raw:
        return []
    raw = _COMPOUND_KEYS.get(raw, raw)
    parts = [part for part in re.split(r"\+|\s+", raw) if part]
    if not parts:
        return []
    return [frozenset(_normalize_key(part) for part in parts)]


def _key_chords(params: Mapping[str, Any]) -> list[frozenset[str]]:
    out: list[frozenset[str]] = []
    for field in ("key", "keys", "combo", "chord", "hotkey", "key_combo"):
        if field in params:
            out.extend(_chords_for(params.get(field)))
    return out


def _any_chord(chords: Sequence[frozenset[str]],
               targets: Sequence[frozenset[str]]) -> bool:
    return any(any(target <= chord for target in targets) for chord in chords)


def _bare_key(chords: Sequence[frozenset[str]], key: str) -> bool:
    return any(chord == frozenset({key}) for chord in chords)


def _typed_text(params: Mapping[str, Any]) -> str:
    for field in ("text", "content", "value", "input"):
        value = params.get(field)
        if isinstance(value, str):
            return value
    return ""


def _label_text(value: Any, depth: int = 0) -> list[str]:
    """Collect visible names from a label/target/element-ish value."""
    if depth > 2:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, Mapping):
        names: list[str] = []
        for key in ("label", "title", "name", "text", "placeholder", "help",
                    "id", "ancestor", "dialog", "selector", "aria_label",
                    "aria-label", "target", "field"):
            if key in value:
                names.extend(_label_text(value.get(key), depth + 1))
        return names
    if isinstance(value, (list, tuple)):
        names = []
        for item in value:
            names.extend(_label_text(item, depth + 1))
        return names
    return []


def _target_labels(params: Mapping[str, Any]) -> str:
    """Names describing what a click/key press targets (not typed content)."""
    parts: list[str] = []
    for key in ("label", "target", "name", "text", "selector", "title",
                "aria_label", "aria-label", "tooltip", "button", "desc",
                "description", "element", "element_name"):
        if key in params:
            parts.extend(_label_text(params.get(key)))
    return " ".join(parts)


def _field_labels(params: Mapping[str, Any]) -> str:
    """Names describing the field a type/paste targets (not the typed text)."""
    parts: list[str] = []
    for key in ("field", "label", "name", "selector", "target", "placeholder",
                "title", "aria_label", "aria-label", "tooltip", "id", "element",
                "element_name"):
        if key in params:
            parts.extend(_label_text(params.get(key)))
    return " ".join(parts)


def _shell_command(params: Mapping[str, Any]) -> str:
    for field in ("command", "cmd", "shell", "script"):
        value = params.get(field)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _is_messaging_app(app: str) -> bool:
    name = _app_name(app)
    return name in _MESSAGING_APPS or name.replace("_", "") in _MESSAGING_APPS


def _is_file_manager_app(app: str) -> bool:
    name = _app_name(app)
    return name in _FILE_MANAGER_APPS or name.replace("_", " ") in _FILE_MANAGER_APPS


def _is_typing_recent(name: str) -> bool:
    value = _text(name).strip().lower()
    return bool(
        value in {"type", "paste", "write", "fill", "input", "text"}
        or value.startswith("type") or value.startswith("paste")
    )


def _true(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


# --------------------------------------------------------------------------
# shell classification
# --------------------------------------------------------------------------
def _deny_shell(command: str) -> RiskDecision | None:
    for rule, pattern, reason in _SHELL_DENY_RULES:
        if pattern.search(command):
            return RiskDecision(DENY, "system", reason, rule)
    return None


def _confirm_shell(command: str) -> RiskDecision | None:
    for category, rule, pattern, reason in _SHELL_CONFIRM_RULES:
        if pattern.search(command):
            return RiskDecision(CONFIRM, category, reason, rule)
    return None


def _classify_shell(command: str, task: str) -> RiskDecision | None:
    command = _text(command)
    if not command.strip():
        return None
    denied = _deny_shell(command)
    if denied is not None:
        return denied
    confirmed = _confirm_shell(command)
    if confirmed is not None:
        return confirmed
    if _mentions(task, _PAYMENT_KEYWORDS):
        return RiskDecision(CONFIRM, "payment",
                            "runs a local command during a payment task",
                            "task_payment")
    return None


# --------------------------------------------------------------------------
# rule table
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class _Context:
    app: str
    action: str
    params: Mapping[str, Any]
    task: str
    recent: tuple[str, ...]
    kind: str  # "tool" | "command"


def _rule_typed_danger(ctx: _Context) -> RiskDecision | None:
    """Typed text that spells an unrecoverable shell command is refused."""
    if ctx.action not in _TYPE_ACTIONS:
        return None
    text = _typed_text(ctx.params)
    if not text:
        return None
    denied = _deny_shell(text)
    if denied is not None:
        return RiskDecision(DENY, "system",
                            "typed text contains a destructive shell command",
                            "typed_" + denied.rule)
    return None


def _rule_shell(ctx: _Context) -> RiskDecision | None:
    if ctx.action not in _SHELL_ACTIONS:
        return None
    return _classify_shell(_shell_command(ctx.params), ctx.task)


def _rule_credential_field(ctx: _Context) -> RiskDecision | None:
    if ctx.action in _TYPE_ACTIONS:
        if _mentions(_field_labels(ctx.params), _CREDENTIAL_FIELD):
            return RiskDecision(CONFIRM, "credential_input",
                                "types into a credential field",
                                "credential_field")
    elif ctx.action in _CLICK_ACTIONS:
        if _mentions(_target_labels(ctx.params), _CREDENTIAL_FIELD):
            return RiskDecision(CONFIRM, "credential_input",
                                "clicks a credential field",
                                "credential_field")
    return None


def _rule_secret_text(ctx: _Context) -> RiskDecision | None:
    if ctx.action not in _TYPE_ACTIONS:
        return None
    text = _typed_text(ctx.params)
    if not text:
        return None
    for pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            return RiskDecision(CONFIRM, "credentials",
                                "types a password, token or API key",
                                "secret_text")
    return None


def _rule_task_credentials(ctx: _Context) -> RiskDecision | None:
    if ctx.action not in _TYPE_ACTIONS:
        return None
    if _mentions(ctx.task, _CREDENTIAL_KEYWORDS):
        return RiskDecision(CONFIRM, "credentials",
                            "types during a credential-related task",
                            "task_credentials")
    return None


def _rule_delete(ctx: _Context) -> RiskDecision | None:
    if ctx.action in _KEY_ACTIONS:
        chords = _key_chords(ctx.params)
        if _any_chord(chords, _DELETE_CHORDS):
            return RiskDecision(CONFIRM, "delete",
                                "delete shortcut can delete files without the Recycle Bin",
                                "delete_chord")
        bare_delete = _bare_key(chords, "delete")
        bare_backspace = _bare_key(chords, "backspace")
        task_delete = bool(_mentions(ctx.task, _DELETE_INTENT))
        if bare_delete and (task_delete or _is_file_manager_app(ctx.app)):
            return RiskDecision(CONFIRM, "delete",
                                "Delete key in a file/destructive context",
                                "delete_key")
        if bare_backspace and task_delete:
            return RiskDecision(CONFIRM, "delete",
                                "BackSpace key in a destructive task",
                                "backspace_key")
        return None
    if ctx.action in _WRITE_ACTIONS:
        params = ctx.params
        if _true(params.get("append")) or params.get("overwrite") is False:
            return None
        return RiskDecision(CONFIRM, "delete",
                            "local_write can overwrite an existing file",
                            "local_write_overwrite")
    if ctx.action in _CLICK_ACTIONS:
        if _mentions(_target_labels(ctx.params), _DELETE_TARGET):
            return RiskDecision(CONFIRM, "delete",
                                "clicks a delete/remove control",
                                "delete_target")
    return None


def _rule_payment(ctx: _Context) -> RiskDecision | None:
    if ctx.action in _CLICK_ACTIONS:
        if _mentions(_target_labels(ctx.params), _PAYMENT_TARGET):
            return RiskDecision(CONFIRM, "payment",
                                "clicks a pay/checkout/transfer control",
                                "payment_target")
    if ctx.action in _TYPE_ACTIONS:
        if _CARD_PATTERN.search(_typed_text(ctx.params)):
            return RiskDecision(CONFIRM, "payment",
                                "types a card-like number",
                                "card_number")
    if ctx.action in _PAYMENT_TASK_ACTIONS and _mentions(ctx.task, _PAYMENT_KEYWORDS):
        return RiskDecision(CONFIRM, "payment",
                            "acts during a payment-related task",
                            "task_payment")
    return None


def _rule_message(ctx: _Context) -> RiskDecision | None:
    if ctx.action in _KEY_ACTIONS:
        chords = _key_chords(ctx.params)
        if _any_chord(chords, _SEND_CHORDS):
            return RiskDecision(CONFIRM, "message",
                                "send shortcut can send a message or email",
                                "message_chord")
        if _bare_key(chords, "enter"):
            recent_typing = any(_is_typing_recent(name) for name in ctx.recent)
            task_send = bool(_mentions(ctx.task, _SEND_INTENT))
            messaging = _is_messaging_app(ctx.app)
            if recent_typing or task_send or messaging:
                return RiskDecision(CONFIRM, "message",
                                    "Enter can send the typed message",
                                    "message_enter")
        return None
    if ctx.action in _CLICK_ACTIONS:
        if _mentions(_target_labels(ctx.params), _SEND_TARGET):
            return RiskDecision(CONFIRM, "message",
                                "clicks a send/reply/submit control",
                                "message_target")
        if _is_messaging_app(ctx.app) and _mentions(ctx.task, _SEND_INTENT):
            return RiskDecision(CONFIRM, "message",
                                "clicks in a messaging app during a send task",
                                "message_click")
    return None


def _rule_exit(ctx: _Context) -> RiskDecision | None:
    if ctx.action in _KEY_ACTIONS:
        if _any_chord(_key_chords(ctx.params), _CLOSE_CHORDS):
            return RiskDecision(CONFIRM, "exit",
                                "shortcut closes a window or quits an app",
                                "exit_chord")
    if ctx.action in _CLICK_ACTIONS:
        if _mentions(_target_labels(ctx.params), _EXIT_TARGET):
            return RiskDecision(CONFIRM, "exit",
                                "clicks a close/quit/exit control",
                                "exit_target")
    return None


def _rule_system(ctx: _Context) -> RiskDecision | None:
    if ctx.action in _KEY_ACTIONS:
        if _any_chord(_key_chords(ctx.params), _SYSTEM_CHORDS):
            return RiskDecision(CONFIRM, "system",
                                "shortcut opens Run, locks the PC or opens the secure screen",
                                "system_chord")
    if ctx.action in _CLICK_ACTIONS:
        if _mentions(_target_labels(ctx.params), _SYSTEM_TARGET):
            return RiskDecision(CONFIRM, "system",
                                "clicks a system/registry/disk control",
                                "system_target")
    return None


_Rules = Callable[[_Context], RiskDecision | None]
_RULES: tuple[_Rules, ...] = (
    _rule_typed_danger,
    _rule_shell,
    _rule_credential_field,
    _rule_secret_text,
    _rule_task_credentials,
    _rule_delete,
    _rule_payment,
    _rule_message,
    _rule_exit,
    _rule_system,
)

_SEVERITY = {ALLOW: 0, CONFIRM: 1, DENY: 2}


def _decide(ctx: _Context) -> RiskDecision:
    best = _ALLOW
    for rule in _RULES:
        decision = rule(ctx)
        if decision is None:
            continue
        if _SEVERITY.get(decision.decision, 0) > _SEVERITY.get(best.decision, 0):
            best = decision
            if best.decision == DENY:
                break
    return best


# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------
def classify_tool_action(
    app: str,
    action: str,
    params: Mapping[str, Any] | None = None,
    *,
    task: str = "",
    recent: Sequence[str] = (),
) -> RiskDecision:
    """Classify one ``computer_use`` action before dispatch.

    ``params`` is the tool's params object.  ``task`` is the user request text
    and ``recent`` the names of recently executed commands (e.g. ``["type"]``
    before a Return, or ``["screenshot"]``); both only refine the decision.
    """
    context = _Context(
        app=_text(app),
        action=_text(action).strip().lower(),
        params=_mapping(params),
        task=_text(task),
        recent=tuple(_text(name).strip().lower() for name in (recent or ()) if _text(name).strip()),
        kind="tool",
    )
    return _decide(context)


def classify_command(
    name: str,
    args: Mapping[str, Any] | None = None,
    *,
    task: str = "",
) -> RiskDecision:
    """Classify a Freefall-style command line by its verb and parsed args.

    ``args`` uses the command grammar's argument names (``text``, ``keys``,
    ``key``, ``label``, ``command``, ``path``, ``append``, ...).  A command
    whose verb is unknown to the risk gate is ``allow``; the grammar itself
    rejects unknown verbs.
    """
    params = _mapping(args)
    context = _Context(
        app=_text(params.get("app")),
        action=_text(name).strip().lower(),
        params=params,
        task=_text(task),
        recent=(),
        kind="command",
    )
    return _decide(context)


def requires_confirmation(
    name: str,
    args: Mapping[str, Any] | None = None,
    *,
    task: str = "",
) -> bool:
    """True when the command needs a human confirmation (``confirm``).

    A ``deny`` decision is a hard refusal and is **not** a confirmation; use
    :func:`classify_command` and check ``decision == "deny"`` to refuse it.
    """
    return classify_command(name, args, task=task).decision == CONFIRM


def normalize_engine_mode(value: Any) -> str:
    """Normalize an engine-mode value to ``drive`` / ``dry_run`` / ``guide``.

    Missing/empty values map to the default ``drive``; common aliases
    (``dry-run``, ``dry run``, ``plan``, ``live``, ``show``, ...) are accepted.
    An unrecognized value also maps to ``drive`` (the documented default);
    callers that want to surface typos should compare the raw value.
    """
    if value is None:
        return "drive"
    raw = " ".join(str(value).strip().lower().split())
    if not raw:
        return "drive"
    key = raw.replace("-", "_")
    if key in _ENGINE_ALIASES:
        return _ENGINE_ALIASES[key]
    return _ENGINE_ALIASES.get(raw.replace("_", " "), "drive")


def _guide_allowed_commands() -> frozenset[str]:
    """Guide-mode command names: the grammar's tuple when available, else fallback."""
    try:
        from partner.cua.commands import GUIDE_ALLOWED_COMMANDS  # lazy, a1 owns it
    except Exception:  # noqa: BLE001 - grammar module absent/in-progress
        return FALLBACK_GUIDE_COMMANDS
    try:
        names = frozenset(
            str(name).strip().lower()
            for name in GUIDE_ALLOWED_COMMANDS
            if str(name).strip()
        )
    except TypeError:
        return FALLBACK_GUIDE_COMMANDS
    return names or FALLBACK_GUIDE_COMMANDS


def mode_allows(mode: str, command_name: str) -> bool:
    """Whether ``mode`` may run ``command_name``.

    ``drive`` executes everything and ``dry_run`` plans everything (execution
    is the planner's job); ``guide`` only allows the read-only guide-safe
    command set (say/note/point/clear/done/open-links style).  Unknown guide
    commands are refused (fail-closed).
    """
    normalized = normalize_engine_mode(mode)
    if normalized in {"drive", "dry_run"}:
        return True
    if normalized != "guide":
        return False
    name = _text(command_name).strip().lower()
    if not name:
        return False
    return name in _guide_allowed_commands()


__all__ = [
    "ALLOW", "CATEGORIES", "CONFIRM", "DENY", "ENGINE_MODES",
    "FALLBACK_GUIDE_COMMANDS", "RiskDecision", "classify_tool_action",
    "classify_command", "mode_allows", "normalize_engine_mode",
    "requires_confirmation",
]
