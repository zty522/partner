"""v2 产出型检查项的成对偏好（pairwise preference，T9 过渡/补充）。

同一问题给两版（A=当前回复，B=按 rubric/简洁要求改写），用户选 A/B；选择是
**偏好标签**，不写入 item.user_label（标签一次性只读规则不适用于生成的新版本）。
生成在用户点击后触发（不在回复同步路径），LLM 调用可注入 mock。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

from partner.evolution import review_items

PAIRWISE_REL = Path("share/review/pairwise.json")
SYSTEM_PROMPT = (
    "你是 Partner 的交互协议评审助手。给定用户问题和 Partner 的当前回复 A，生成一个改进版回复 B；"
    "只输出回复正文，不要解释你做了什么。要求：先给结论；普通解释至少 3 句；给一句依据/限制；"
    "不要暴露内部字段、JSON、job/action id 或工具名。"
)
SYSTEM_PROMPT_OVERLONG = (
    "你是 Partner 的交互协议评审助手。给定用户问题和 Partner 的当前回复 A（过长），生成一个更简洁的版本 B；"
    "只输出回复正文。要求：先给结论；最多 3 句、不超过 300 字；保留关键依据，不重复。"
)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _ws(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve()


def _path(ws: Path) -> Path:
    return ws / PAIRWISE_REL


def _sha(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _audit(ws: Path, event: str, payload: Mapping[str, Any]) -> None:
    try:
        from partner.evolution.review_store import append_audit

        append_audit(ws, event, dict(payload))
    except Exception:  # noqa: BLE001
        pass


def load_pairs(workspace: str | Path) -> list[dict[str, Any]]:
    path = _path(_ws(workspace))
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("pairs") if isinstance(data, dict) else data
    return [dict(r) for r in rows or [] if isinstance(r, Mapping)]


def _save_pairs(ws: Path, rows: list[dict[str, Any]]) -> None:
    path = _path(ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"schema_version": 1, "updated_at": now_iso(), "pairs": rows},
                              ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _prompt(item: Mapping[str, Any], check_id: str) -> tuple[str, str]:
    system = SYSTEM_PROMPT_OVERLONG if check_id == "overlong_reply" else SYSTEM_PROMPT
    user = (
        f"检查项：{check_id}\n"
        f"用户问题：\n{str(item.get('user_msg') or '')[:2000]}\n\n"
        f"当前回复 A：\n{str(item.get('reply') or '')[:3000]}\n\n"
        "请输出改进版回复 B。"
    )
    return system, user


def generate_pair(workspace: str | Path, item_id: str, *, provider: Any = None,
                  reason: str = "user_ask") -> dict[str, Any]:
    """User-triggered pairwise generation; no sync reply path, no auto label."""
    ws = _ws(workspace)
    item = review_items.get_item(ws, item_id)
    if item is None:
        raise KeyError(f"unknown item: {item_id}")
    check_id = str(item.get("check_id") or item.get("class_id") or "")
    if item.get("label_kind") != "preference":
        raise ValueError(f"check {check_id} is not a preference/output check")
    existing = [p for p in load_pairs(ws) if str(p.get("item_id")) == str(item_id)]
    pending = next((p for p in existing if p.get("status") == "pending"), None)
    if pending:
        return {"ok": True, "pair": pending, "reused": True}
    system, user = _prompt(item, check_id)
    try:
        import asyncio

        if provider is None:
            from partner.llm.seam import build_provider

            provider = build_provider(str(ws))
        resp = asyncio.run(provider.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=700, temperature=0.3, timeout=120.0, purpose="review_pairwise"))
        b_text = str(getattr(resp, "content", "") or "").strip()
    except Exception as exc:  # noqa: BLE001
        _audit(ws, "review.pairwise_failed", {"item_id": str(item_id), "error": f"{type(exc).__name__}: {exc}"})
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if not b_text:
        _audit(ws, "review.pairwise_failed", {"item_id": str(item_id), "error": "empty alternative"})
        return {"ok": False, "error": "model returned empty alternative"}
    pair_id = "pair_" + _sha(str(item_id) + b_text + now_iso())[:10]
    pair = {
        "pair_id": pair_id, "item_id": str(item_id), "check_id": check_id,
        "user_msg": str(item.get("user_msg") or ""),
        "a": {"label": "A", "text": str(item.get("reply") or ""), "source": "observed/current"},
        "b": {"label": "B", "text": b_text, "source": "rubric-guided-rewrite"},
        "choice": "", "chosen_at": "", "note": "", "status": "pending",
        "created_at": now_iso(), "reason": str(reason or "user_ask"),
        "model_calls": 1, "provider": type(provider).__name__,
        "preference_kind": "pairwise",
    }
    rows = load_pairs(ws)
    rows.append(pair)
    _save_pairs(ws, rows)
    _audit(ws, "review.pairwise_generated", {"pair_id": pair_id, "item_id": str(item_id),
                                             "check_id": check_id, "actor": "user", "actor_trigger": str(reason or "user_ask"),
                                             "model_calls": 1})
    return {"ok": True, "pair": pair, "reused": False}


def choose_pair(workspace: str | Path, pair_id: str, choice: str, *, note: str = "") -> dict[str, Any]:
    """User-only preference choice A/B; recorded as preference, never writes user_label."""
    ws = _ws(workspace)
    choice = str(choice or "").upper()
    if choice not in {"A", "B"}:
        raise ValueError("choice must be A or B")
    rows = load_pairs(ws)
    pair = next((p for p in rows if str(p.get("pair_id")) == str(pair_id)), None)
    if pair is None:
        raise KeyError(f"unknown pair: {pair_id}")
    if pair.get("choice"):
        raise PermissionError("preference choice is read-only after confirmation")
    pair.update({"choice": choice, "chosen_at": now_iso(), "note": str(note or "")[:200],
                 "status": "chosen"})
    _save_pairs(ws, rows)
    _audit(ws, "review.pairwise_chosen", {"pair_id": pair_id, "item_id": pair.get("item_id"),
                                          "check_id": pair.get("check_id"), "choice": choice,
                                          "actor": "user"})
    return {"ok": True, "pair": pair}


def preference_summary(workspace: str | Path) -> dict[str, Any]:
    pairs = load_pairs(workspace)
    chosen = [p for p in pairs if p.get("choice")]
    by_check: dict[str, dict[str, int]] = {}
    for p in chosen:
        cid = str(p.get("check_id") or "")
        slot = by_check.setdefault(cid, {"A": 0, "B": 0})
        slot[p["choice"]] = slot.get(p["choice"], 0) + 1
    return {"pairs": len(pairs), "chosen": len(chosen), "by_check": by_check,
            "a_rate": (sum(1 for p in chosen if p["choice"] == "A") / len(chosen)) if chosen else None}


__all__ = ["PAIRWISE_REL", "load_pairs", "generate_pair", "choose_pair", "preference_summary"]
