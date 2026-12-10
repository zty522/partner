"""Rule-based turn routing.

This module is the single place where "what should happen with this message"
is decided.  It is deliberately dependency-free (only ``rules.json``) so the
keyword tables and the quick/deep profile behaviour can be edited without
touching the flow engine or the LLM prompt.

The LLM entry decision (``partner/runtime/entry_decision.py``) still writes the
final reply / plan, but this module owns the deterministic, auditable part:
whether a request is a local bounded action, an external-research task, or a
plain conversation, and which execution profile applies.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

RULES_PATH = Path(__file__).with_name("rules.json")

QUICK = "quick"
DEEP = "deep"
PROFILES = (QUICK, DEEP)

DIRECT_ANSWER = "direct_answer"
PROJECT_ITERATION = "project_iteration"
MODES = (DIRECT_ANSWER, PROJECT_ITERATION)

_CACHE: dict[str, Any] | None = None


def load_rules(path: str | Path | None = None) -> dict[str, Any]:
    """Load the rule tables (cached unless an explicit path is given)."""
    global _CACHE
    if path is not None:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    if _CACHE is None:
        _CACHE = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return _CACHE


def _words(rules: Mapping[str, Any], key: str) -> tuple[str, ...]:
    raw = (rules.get("keyword_tables") or {}).get(key) or ()
    return tuple(str(word).strip().lower() for word in raw if str(word).strip())


def _hits(text: str, words: Iterable[str]) -> list[str]:
    lowered = str(text or "").lower()
    return [word for word in words if word in lowered]


@dataclass(frozen=True)
class TurnDecision:
    """Deterministic routing result for one message."""

    mode: str = ""
    profile: str = ""
    research_intent: bool = False
    plan: tuple[str, ...] = ()
    reason: str = ""
    reply: str = ""

    @property
    def confident(self) -> bool:
        return self.mode in MODES

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "profile": self.profile,
            "research_intent": self.research_intent,
            "plan": list(self.plan),
            "reason": self.reason,
            "reply": self.reply,
        }


def needs_external_retrieval(text: str, *, rules: Mapping[str, Any] | None = None) -> bool:
    """True only for explicit literature/research intent.

    A bare "读" (read) is NOT research intent: it is exactly the kind of local
    action that the quick profile must execute inline.
    """
    rules = rules or load_rules()
    return bool(_hits(str(text or ""), _words(rules, "research_words")))


LOCAL_FILE_RE = re.compile(
    r"(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:json|jsonl|yaml|yml|md|py|txt|csv|toml|ini)"
)
EDIT_HINT_RE = re.compile(r"(修复|更新|改成|改为|调整为|写入|写一个|补充|删除|移动|重命名)")


def _local_file_targets(text: str) -> list[str]:
    """Concrete local file paths in a message (relative or nested)."""

    return sorted(set(LOCAL_FILE_RE.findall(str(text or ""))))


def classify_request(text: str, *, recent_messages: Iterable[Any] = (),
                     rules: Mapping[str, Any] | None = None) -> TurnDecision:
    """Classify one message into mode + execution profile.

    An empty ``mode`` means "not confident": the caller may ask the model.  The
    deterministic paths are intentionally narrow so a mis-classification cannot
    turn a normal chat message into a long work flow.
    """
    rules = rules or load_rules()
    raw = str(text or "").strip()
    if not raw:
        return TurnDecision(reason="empty")

    research = _hits(raw, _words(rules, "research_words"))
    if research:
        return TurnDecision(
            PROJECT_ITERATION, DEEP, True,
            reason="research intent: " + ", ".join(research[:3]),
        )

    actions = _hits(raw, _words(rules, "local_action_words"))
    contexts = _hits(raw, _words(rules, "local_context_words"))
    if actions and contexts:
        return TurnDecision(
            PROJECT_ITERATION, QUICK, False,
            reason="local action: " + ", ".join(actions[:3]),
        )
    # Two distinct action words in a short message are an imperative even
    # without a workspace noun ("跑一下测试").
    if len(actions) >= 2 and len(raw) <= 60:
        return TurnDecision(
            PROJECT_ITERATION, QUICK, False,
            reason="short imperative: " + ", ".join(actions[:3]),
        )

    # A message that names concrete local files and asks for an edit/read is a
    # bounded local action even when it does not contain one of the short
    # action words ("修复 config/base.yaml 的端口").  Research intent was
    # already handled above, so a paper path plus "论文" stays deep.
    local_files = _local_file_targets(raw)
    if local_files and (actions or EDIT_HINT_RE.search(raw)) and not _hits(
            raw, _words(rules, "research_words")):
        return TurnDecision(
            PROJECT_ITERATION, QUICK, False,
            reason="local file target: " + ", ".join(local_files[:2]),
        )

    markers = _hits(raw, _words(rules, "chat_markers"))
    if markers:
        return TurnDecision(
            DIRECT_ANSWER, QUICK, False,
            reason="conversation marker: " + ", ".join(markers[:3]),
        )

    if len(raw) <= 40 and any(str(m.get("role") or "") == "user" for m in recent_messages
                              if isinstance(m, Mapping)):
        return TurnDecision(DIRECT_ANSWER, QUICK, False, reason="short follow-up")
    return TurnDecision(reason="ambiguous")


def intent_contract_of(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return the intent contract embedded in event-handler params."""
    if not isinstance(params, Mapping):
        return {}
    for holder in (params, params.get("previous") if isinstance(params.get("previous"), Mapping) else {}):
        if not isinstance(holder, Mapping):
            continue
        contract = holder.get("intent_contract")
        if isinstance(contract, Mapping):
            return dict(contract)
    return {}


def profile_of(params: Mapping[str, Any] | None, default: str = DEEP) -> str:
    """Execution profile from params (``intent_contract.profile``)."""
    if isinstance(params, Mapping):
        direct = str(params.get("profile") or "").strip().lower()
        if direct in PROFILES:
            return direct
    contract = intent_contract_of(params)
    candidates = [
        contract.get("profile"),
        (contract.get("execution_constraints") or {}).get("profile")
        if isinstance(contract.get("execution_constraints"), Mapping) else None,
    ]
    for value in candidates:
        value = str(value or "").strip().lower()
        if value in PROFILES:
            return value
    return default


def is_quick(params: Mapping[str, Any] | None) -> bool:
    return profile_of(params) == QUICK


def quick_enabled_flag(params: Mapping[str, Any] | None, key: str) -> bool:
    """Read a profile flag such as ``skip_message_critic`` from rules.json."""
    rules = load_rules()
    profile = profile_of(params)
    flags = (rules.get("profiles") or {}).get(profile) or {}
    return bool(flags.get(key, False))


__all__ = [
    "DEEP", "DIRECT_ANSWER", "MODES", "PROFILES", "PROJECT_ITERATION", "QUICK",
    "RULES_PATH", "TurnDecision", "classify_request", "intent_contract_of",
    "is_quick", "load_rules", "needs_external_retrieval", "profile_of",
    "quick_enabled_flag",
]
