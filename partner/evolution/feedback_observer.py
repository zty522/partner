"""Automatic feedback observer: read conversation results, infer needs, write docs.

This runs as a separate background process beside the web/executor.  It never
intercepts the user's turn: it reads completed conversation messages, detects
feedback/needs/preferences, records governed signals, appends a local observations
doc, and queues change proposals.  Public docs/feature changes still require the
normal docs/feature gates and approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from partner.evolution.change_router import route_signal
from partner.evolution.user_signals import record_signal

CURSOR_REL = Path("state") / "evolution" / "feedback_observer.json"
OBSERVATIONS_REL = Path("docs-local") / "observations"
SEEN_LIMIT = 5000
MAX_TEXT = 1200

_NEGATIVE = re.compile(r"不对|错了|不是这样|不是这个|失败|有问题|没用|不满意|不喜欢|太慢|太长|太短|不对吧|重来|改一下")
_POSITIVE = re.compile(r"很好|不错|可以了|满意|对的|正确|谢谢|好了|就这样")
_NEED = re.compile(r"我希望|我想要|需要|能不能|可以加|以后|应该|支持|加个|缺少|没有.*功能")
_PREFERENCE = re.compile(r"以后.*(回答|回复|格式|风格)|简短|详细|简洁|用中文|用英文|中英|语气|格式")


def detect_feedback(text: str) -> Optional[Dict[str, str]]:
    value = str(text or "").strip()
    if not value:
        return None
    if _NEGATIVE.search(value):
        return {"kind": "outcome_feedback", "sentiment": "negative",
                "reason": "negative feedback on previous result"}
    if _PREFERENCE.search(value):
        return {"kind": "preference", "sentiment": "neutral",
                "reason": "explicit style/format preference"}
    if _NEED.search(value):
        return {"kind": "need", "sentiment": "neutral",
                "reason": "new/unsatisfied need"}
    if _POSITIVE.search(value):
        return {"kind": "outcome_feedback", "sentiment": "positive",
                "reason": "positive feedback on previous result"}
    return None


def _cursor_path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / CURSOR_REL


def _load_cursor(workspace: str | Path) -> Dict[str, Any]:
    try:
        data = json.loads(_cursor_path(workspace).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cursor(workspace: str | Path, cursor: Dict[str, Any]) -> None:
    path = _cursor_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    seen = list(cursor.get("seen") or [])[-SEEN_LIMIT:]
    path.write_text(json.dumps({**cursor, "seen": seen}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def _conversations(workspace: str | Path) -> List[Path]:
    root = Path(workspace).expanduser() / "conversations"
    if not root.is_dir():
        return []
    return sorted(root.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)


def _observation_path(workspace: str | Path, now: Optional[float] = None) -> Path:
    stamp = time.strftime("%Y-%m", time.localtime(now))
    return Path(workspace).expanduser() / OBSERVATIONS_REL / f"observer-{stamp}.md"


def _append_observation(workspace: str | Path, signal: Dict[str, Any],
                        proposal: Dict[str, Any], *, now: Optional[float] = None) -> Path:
    path = _observation_path(workspace, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        path.write_text("# Feedback observer observations\n\n", encoding="utf-8")
    meta = signal.get("metadata") or {}
    line = (f"- {signal.get('at')} `{signal.get('kind')}` "
            f"from `{meta.get('conversation_id','')}`: {signal.get('summary','')[:300]} "
            f"→ {proposal.get('artifact_type')} / {proposal.get('risk_level')} "
            f"(proposal `{proposal.get('proposal_id')}`)\n")
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
    return path


_SELF_TARGETS = ("partner", "工作台", "你自己", "本产品", "自身")
_SELF_ACTIONS = (
    "自进化", "改进", "优化", "调整", "修复", "升级", "迭代", "修改",
    "改动", "改一下", "改成", "实现", "增加", "加个", "移除", "放到", "挪",
)


def detect_self_evolution_request(text: str) -> bool:
    """Only explicit requests to change Partner itself may trigger evolution.

    Research/discussion messages such as "综述递归自我改进（RSI）在 coding
    agent 的工作" mention self-improvement but are not instructions to modify
    Partner.  Both a self target and an actionable request are required.
    """

    value = str(text or "").strip().lower()
    if not value:
        return False
    has_target = any(target in value for target in _SELF_TARGETS)
    has_action = any(action in value for action in _SELF_ACTIONS)
    return bool(has_target and has_action)


def tick(workspace: str | Path, *, now: Optional[float] = None,
         consent: str = "improve", model_assist: bool = False,
         docs_candidate: bool = True, docs_validate: bool = True,
         docs_model=None) -> Dict[str, Any]:
    """Scan new conversation feedback; idempotent via cursor seen ids."""

    workspace = Path(workspace).expanduser().resolve()
    cursor = _load_cursor(workspace)
    seen = set(str(value) for value in (cursor.get("seen") or []))
    processed = 0
    signals = 0
    proposals = 0
    docs_queued = 0
    observations: List[str] = []
    for path in _conversations(workspace):
        try:
            conversation = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        conversation_id = str(conversation.get("conversation_id") or path.stem)
        messages = conversation.get("messages") or []
        for index, message in enumerate(messages):
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            message_id = str(message.get("message_id") or "")
            if not message_id or message_id in seen:
                continue
            seen.add(message_id)
            processed += 1
            raw_text = str(message.get("text") or "")
            if detect_self_evolution_request(raw_text):
                try:
                    from partner.evolution.queue import enqueue

                    enqueue(workspace, raw_text, origin="auto", apply=True,
                            metadata={"conversation_id": conversation_id,
                                      "message_id": message_id})
                    observations.append("auto self-evolution request from conversation")
                    signals += 1
                except Exception:  # noqa: BLE001 - observer must survive
                    pass
                continue
            if index == 0:
                continue
            previous = messages[index - 1] if index > 0 else {}
            if not isinstance(previous, dict) or previous.get("role") != "assistant":
                continue
            if str(previous.get("status") or "") not in {"done", "error"}:
                continue
            text = str(message.get("text") or "")[:MAX_TEXT]
            feedback = detect_feedback(text)
            if not feedback:
                continue
            # Observed style preferences may personalize the user's own replies;
            # needs/gaps/outcome feedback only authorize product improvement.
            signal_consent = ("both" if feedback["kind"] == "preference"
                              and consent in {"improve", "both", "personalize"} else consent)
            signal_result = record_signal(
                workspace, feedback["kind"], text,
                user_scope=str((message.get("extra") or {}).get("user_scope") or "workspace"),
                consent=signal_consent, privacy="private", source="feedback_observer",
                metadata={"conversation_id": conversation_id, "message_id": message_id,
                          "sentiment": feedback["sentiment"],
                          "reason": feedback["reason"],
                          "previous_result": str(previous.get("text") or "")[:300],
                          "need_key": "observer:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]},
            )
            if not signal_result.get("ok"):
                continue
            signal = signal_result["signal"]
            signals += 1
            routed = route_signal(workspace, signal, model_assist=model_assist)
            if routed.get("ok"):
                proposals += 1
                observation = _append_observation(workspace, signal, routed["proposal"], now=now)
                observations.append(str(observation))
                if docs_candidate and str(routed["proposal"].get("artifact_type")) == "docs":
                    try:
                        from partner.evolution.observer_docs import auto_docs_candidate

                        repo_root = Path(__file__).resolve().parents[2]
                        docs_result = auto_docs_candidate(
                            workspace, repo_root, signal=signal,
                            proposal=routed["proposal"], model_call=docs_model,
                            validate=docs_validate)
                        if docs_result.get("queued"):
                            docs_queued += 1
                    except Exception:  # noqa: BLE001 - observer must survive
                        pass
    cursor["seen"] = list(seen)[-SEEN_LIMIT:]
    cursor["last_tick_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))
    cursor["last_processed"] = processed
    cursor["last_signals"] = signals
    cursor["last_proposals"] = proposals
    _save_cursor(workspace, cursor)
    return {"ok": True, "processed": processed, "signals": signals,
            "proposals": proposals, "docs_queued": docs_queued,
            "observations": sorted(set(observations)),
            "cursor": str(_cursor_path(workspace))}


def recent_signals(workspace: str | Path, limit: int = 20) -> List[Dict[str, Any]]:
    from partner.evolution.user_signals import list_signals

    rows = [row for row in list_signals(workspace, limit=1000)
            if str(row.get("source") or "") == "feedback_observer"]
    return rows[-max(1, int(limit)):]


def recent_observations(workspace: str | Path, limit_lines: int = 20) -> List[str]:
    root = Path(workspace).expanduser() / OBSERVATIONS_REL
    if not root.is_dir():
        return []
    lines: List[str] = []
    for path in sorted(root.glob("observer-*.md")):
        try:
            lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            continue
    return [line for line in lines if line.startswith("- ")][-max(1, int(limit_lines)):]


def observer_feed(workspace: str | Path, limit: int = 10) -> Dict[str, Any]:
    from partner.evolution.observer_docs import list_queue

    signals = recent_signals(workspace, limit=limit)
    queue = list_queue(workspace)[-max(1, int(limit)):]
    observations = recent_observations(workspace, limit_lines=limit)
    return {"signals": signals, "queue": queue, "observations": observations,
            "counts": {"signals": len(signals), "queue": len(queue)}}


def observer_evidence_refs(workspace: str | Path, limit: int = 3) -> List[str]:
    """Stable refs that self-evolution lab can record as evidence."""

    refs: List[str] = []
    for row in recent_signals(workspace, limit=limit):
        refs.append(f"observer_signal:{row.get('id')}")
    root = Path(workspace).expanduser() / OBSERVATIONS_REL
    for path in sorted(root.glob("observer-*.md"))[-1:]:
        refs.append(str(path))
    return refs[: max(1, int(limit)) + 1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(Path.home() / "partner_workspace"))
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--interval", type=float, default=60.0)
    parser.add_argument("--consent", default="improve",
                        choices=["none", "improve", "personalize", "both"])
    parser.add_argument("--model-assist", action="store_true")
    parser.add_argument("--no-docs-candidate", action="store_true")
    args = parser.parse_args(argv)
    docs_candidate = not args.no_docs_candidate
    if not args.loop:
        print(json.dumps(tick(args.workspace, consent=args.consent,
                              model_assist=args.model_assist,
                              docs_candidate=docs_candidate), ensure_ascii=False, indent=2))
        return 0
    while True:
        try:
            result = tick(args.workspace, consent=args.consent,
                          model_assist=args.model_assist,
                          docs_candidate=docs_candidate)
            if result.get("signals"):
                print(json.dumps(result, ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001 - observer must survive bad input
            print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), flush=True)
        time.sleep(max(5.0, float(args.interval)))


if __name__ == "__main__":
    raise SystemExit(main())
