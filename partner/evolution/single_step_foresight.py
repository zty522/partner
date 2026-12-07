"""Single-step foresight ledger (F2, WorldEvolver family, #204).

A1 gave plan-level weighted lookahead and A2 filters low-confidence foresight;
F2 brings the foresight down to the single executed action: before a
background action runs we record what effect this one step is expected to
produce (from round_plan/design), and after the action returns we resolve the
prediction against the real outcome — matched or mismatch, with the deviation
and a lesson.  This is WorldEvolver's prediction-observation comparison at the
episodic (single-transition) granularity: real transitions become the memory
that later steps reuse.

2026-11-05 repair (审计根因): the ledger held 25 rows whose
``expected_effect`` and ``checkable_evidence`` were both empty strings while
``matched`` was ``true`` on every row.  Two causes, both fixed here:

* ``record_foresight`` accepted empty strings, so "no prediction" was stored
  as a prediction;
* ``resolve_foresight`` short-circuited on ``not expected``, so an empty
  prediction resolved to ``matched = success``.

Now: writing an empty prediction raises, an unverifiable row resolves to
``matched=None`` (a third state, not a pass), and matching requires either the
declared checkable artifact to appear in the real evidence or a token
agreement above ``MATCH_THRESHOLD``.  Legacy rows are annotated by
``audit_existing`` rather than deleted — the audit trail stays intact.

Deterministic and LLM-free.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LEDGER_NAME = "single_step_foresight.jsonl"
_MIN_EFFECT_CHARS = 6
# checkable 锚点是"能在真实产物里找到的最小痕迹"（文件名、专有词），天然比一句
# 预期短；用 6 字门槛会把 `PDF`、`a.json` 这种合法锚点直接拒掉。
_MIN_CHECKABLE_CHARS = 2
MATCH_THRESHOLD = 0.5
# 一个"可核对锚点"（例如「一份非空的 PDF 报告文件」）很少会整串出现在真实产物
# 路径里，但它的大部分词（pdf/报告/文件）会。要求锚点自身的词覆盖率达到这个
# 比例才算命中，否则「前瞻有内容」会永远判不中，等于没修。
ANCHOR_COVERAGE = 0.6


def _ledger_path(workspace: str) -> Path:
    return Path(workspace) / "state" / "application" / "calibration" / _LEDGER_NAME


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tokens(text: str) -> set[str]:
    raw = str(text or "").lower()
    toks = {t for t in re.split(r"[^\w\u4e00-\u9fff]+", raw) if len(t) >= 2}
    for seg in re.findall(r"[\u4e00-\u9fff]+", raw):
        if len(seg) < 2:
            continue
        for i in range(len(seg) - 1):
            toks.add(seg[i:i + 2])
    return toks


def _require_effect(value: Any, name: str, min_chars: int = _MIN_EFFECT_CHARS) -> str:
    body = str(value or "").strip()
    if len(body) < min_chars:
        raise ValueError(
            f"{name} must be a concrete statement of at least {min_chars} chars "
            f"(got {body!r}); an empty prediction cannot be resolved later")
    return body


def record_foresight(workspace: str, step_id: str, action: str,
                     expected_effect: str,
                     checkable_evidence: str = "",
                     *, node_id: str = "", flow_id: str = "") -> dict[str, Any]:
    """Record the expected effect of one action before it runs (pending).

    Raises ``ValueError`` when the expectation or the checkable evidence is
    empty — that is the whole point of the repair.
    """
    effect = _require_effect(expected_effect, "expected_effect")
    checkable = _require_effect(checkable_evidence, "checkable_evidence",
                                min_chars=_MIN_CHECKABLE_CHARS)
    path = _ledger_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "step_id": str(step_id),
        "action": str(action),
        "expected_effect": effect,
        "checkable_evidence": checkable,
        "node_id": str(node_id),
        "flow_id": str(flow_id),
        "status": "pending",
        "recorded_at": _now(),
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def _load(workspace: str) -> list[dict[str, Any]]:
    path = _ledger_path(workspace)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def pending_foresights(workspace: str) -> list[dict[str, Any]]:
    return [r for r in _load(workspace) if r.get("status") == "pending"]


def _anchor_hit(anchor: str, evidence: list[str]) -> bool:
    """Does one declared anchor show up (verbatim or by word coverage)?"""
    needle = str(anchor or "").strip()
    if len(needle) < 2:
        return False
    toks = _tokens(needle)
    for item in evidence:
        text = str(item)
        if text == needle or text.endswith(needle) or needle in text:
            return True
        if toks:
            covered = len(toks & _tokens(text)) / len(toks)
            if covered >= ANCHOR_COVERAGE:
                return True
    return False


def _evidence_hit(checkable: str, evidence: list[str]) -> bool:
    """Any declared anchor may satisfy the claim (anchors are `|`-separated)."""
    if not str(checkable or "").strip():
        return False
    anchors = [a for a in re.split(r"[|,;，；。\n]+", str(checkable)) if len(a.strip()) >= 2]
    return any(_anchor_hit(a, evidence) for a in anchors)


def match_quality(expected: str, actual: str, checkable: str,
                  evidence: list[str]) -> dict[str, Any]:
    """Deterministic comparison with an explicit third outcome."""
    expected = str(expected or "").strip()
    if len(expected) < _MIN_EFFECT_CHARS:
        return {"matched": None, "state": "unverifiable",
                "reason": "no usable expected_effect was recorded", "jaccard": None}
    if _evidence_hit(checkable, evidence):
        return {"matched": True, "state": "matched",
                "reason": "declared checkable evidence appeared in the real evidence",
                "jaccard": None}
    exp = _tokens(expected)
    act = _tokens(actual)
    if not act:
        return {"matched": None, "state": "unverifiable",
                "reason": "the action returned no comparable outcome text", "jaccard": None}
    union = exp | act
    jaccard = (len(exp & act) / len(union)) if union else 0.0
    recall = (len(exp & act) / len(exp)) if exp else 0.0
    matched = jaccard >= MATCH_THRESHOLD or recall >= ANCHOR_COVERAGE
    return {"matched": matched, "state": "matched" if matched else "mismatch",
            "reason": ("token agreement jaccard=%.2f recall=%.2f vs thresholds %.2f/%.2f"
                       % (jaccard, recall, MATCH_THRESHOLD, ANCHOR_COVERAGE)),
            "jaccard": round(jaccard, 4), "recall": round(recall, 4)}


def resolve_foresight(workspace: str, step_id: str, actual_effect: str,
                      evidence: list[str] | None = None, success: bool = True) -> dict[str, Any]:
    """Resolve a pending prediction against the real outcome.

    ``matched`` is ``True`` / ``False`` / ``None``.  ``None`` means the
    prediction was never checkable — it is neither a pass nor a failure, and
    downstream code must not treat it as one.
    """
    rows = _load(workspace)
    target = None
    for r in rows:
        if r.get("step_id") == str(step_id) and r.get("status") == "pending":
            target = r
            break
    if target is None:
        return {"step_id": str(step_id), "status": "not_found"}
    ev = [str(e) for e in (evidence or []) if e]
    expected = str(target.get("expected_effect") or "")
    actual = str(actual_effect or "")
    quality = match_quality(expected, actual, str(target.get("checkable_evidence") or ""), ev)
    if quality["state"] == "unverifiable":
        matched: bool | None = None
        state = "unverifiable"
    elif not success:
        matched = False
        state = "mismatch"
    else:
        matched = bool(quality["matched"])
        state = "matched" if matched else "mismatch"
    resolved = dict(target)
    resolved.update({
        "status": "unverifiable" if state == "unverifiable" else "resolved",
        "state": state,
        "matched": matched,
        "match_reason": quality.get("reason", ""),
        "jaccard": quality.get("jaccard"),
        "recall": quality.get("recall"),
        "actual_effect": actual,
        "evidence": ev[:5],
        "resolved_at": _now(),
    })
    if state == "mismatch":
        resolved["deviation"] = ("预期「%s」，实际「%s」（执行%s）"
                                 % (expected[:200], actual[:200],
                                    "成功但效果不符" if success else "失败"))
        resolved["lesson"] = "单步前瞻失配：下次执行前应重新核对「%s」的条件与产物" % expected[:100]
    path = _ledger_path(workspace)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            if r.get("step_id") == str(step_id) and r.get("status") == "pending":
                r = resolved
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return resolved


def audit_existing(workspace: str) -> dict[str, Any]:
    """Annotate legacy rows that could never have been verified.  Never deletes."""
    rows = _load(workspace)
    if not rows:
        return {"rows": 0, "invalid_empty_evidence": 0, "rewritten": False,
                "path": str(_ledger_path(workspace))}
    invalid = 0
    for row in rows:
        too_short_effect = len(str(row.get("expected_effect") or "").strip()) < _MIN_EFFECT_CHARS
        too_short_evidence = len(str(row.get("checkable_evidence") or "").strip()) < _MIN_CHECKABLE_CHARS
        if too_short_effect or too_short_evidence:
            invalid += 1
            row["invalid_empty_evidence"] = True
            row["invalid_reason"] = ("expected_effect" if too_short_effect
                                     else "checkable_evidence") + " is empty/too short"
            if row.get("status") == "resolved" and row.get("matched") is True:
                # A resolved "match" without an expectation was an empty-vs-empty
                # comparison; keep the row but stop it counting as success.
                row["matched"] = None
                row["state"] = "unverifiable"
                row["legacy_note"] = "matched was vacuously true before the 2026-11-05 repair"
    path = _ledger_path(workspace)
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"rows": len(rows), "invalid_empty_evidence": invalid,
            "rewritten": True, "path": str(path)}


def stats(workspace: str) -> dict[str, Any]:
    rows = [r for r in _load(workspace) if not r.get("invalid_empty_evidence")]
    pending = sum(1 for r in rows if r.get("status") == "pending")
    matched = sum(1 for r in rows if r.get("matched") is True)
    mismatch = sum(1 for r in rows if r.get("matched") is False)
    unverifiable = sum(1 for r in rows if r.get("status") == "unverifiable"
                       or r.get("matched") is None)
    total = len(rows)
    return {"usable_rows": total, "pending": pending, "matched": matched,
            "mismatch": mismatch, "unverifiable": unverifiable,
            "hit_rate": round(matched / total, 4) if total else None,
            "path": str(_ledger_path(workspace))}
