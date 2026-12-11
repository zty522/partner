"""Preference runtime helpers: governed preferences -> contract/style hints.

Only consent=personalize preference signals are used.  Preferences affect
user-level defaults (response style/language/verbosity); they never override
quality guards or route research work into the fast lane.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from partner.evolution.user_signals import summarize_preferences

DEFAULTS = {"verbosity": "normal", "language": "zh", "response_style": ""}


def effective_preferences(workspace: str | Path, user_scope: str = "") -> Dict[str, Any]:
    summary = summarize_preferences(workspace, user_scope)
    values: Dict[str, Any] = dict(DEFAULTS)
    for key, row in (summary.get("preferences") or {}).items():
        value = row.get("value")
        if value is None:
            value = row.get("summary")
        values[str(key)] = value
    if str(values.get("verbosity") or "") not in {"brief", "normal", "detailed"}:
        values["verbosity"] = DEFAULTS["verbosity"]
    if str(values.get("language") or "") not in {"zh", "en", "mixed"}:
        values["language"] = DEFAULTS["language"]
    return values


def style_hint(preferences: Dict[str, Any]) -> str:
    hints = []
    verbosity = str(preferences.get("verbosity") or "normal")
    if verbosity == "brief":
        hints.append("回答简洁，避免冗余")
    elif verbosity == "detailed":
        hints.append("回答详细，包含必要背景与示例")
    language = str(preferences.get("language") or "zh")
    if language == "en":
        hints.append("用英文回答")
    elif language == "mixed":
        hints.append("中英混合回答")
    custom = str(preferences.get("response_style") or "").strip()
    if custom:
        hints.append(custom[:200])
    return "；".join(hints)


def apply_preferences_to_contract(contract: Dict[str, Any], preferences: Dict[str, Any]) -> Dict[str, Any]:
    contract = dict(contract)
    hint = style_hint(preferences)
    contract["user_preferences"] = dict(preferences)
    if hint:
        contract["response_style_hint"] = hint
    return contract


__all__ = ["DEFAULTS", "apply_preferences_to_contract", "effective_preferences",
           "style_hint"]
