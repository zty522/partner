"""Unified Note Store for Partner (Mind Notes).

Every durable, LLM-usable memory lives here as one typed note in a single
append/replace JSONL ledger under ``share/mind/notes/notes.jsonl``.  Types are
registered in ``NOTE_TYPES`` and are extensible; each type carries its own
schema requirements, status vocabulary and promotion path.

Lifecycle of a note::

    record (judge)  ->  open/candidate  ->  promote (evidence)  ->  active/confirmed
                                          ->  dismiss (no value / falsified)

The store is intentionally dumb: validation and JSONL persistence only.
LLM judgement lives in ``partner/events/notes.py``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
import fcntl
import json
import re
import time
import uuid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text_tokens(text: str) -> set[str]:
    """Tokenize for recall: english words + chinese 2-grams."""
    words = set(re.findall(r"[a-z0-9_]+", text.lower()))
    han = re.findall(r"[\u4e00-\u9fff]+", text)
    bigrams: set[str] = set()
    for chunk in han:
        for i in range(len(chunk) - 1):
            bigrams.add(chunk[i:i + 2])
    return words | bigrams


def _root(workspace: str | Path) -> Path:
    value = Path(workspace).resolve()
    return value.parent.parent if value.parent.name == "instances" else value


# ---------------------------------------------------------------------------
# Type registry
# ---------------------------------------------------------------------------

NOTE_TYPES: dict[str, dict[str, Any]] = {
    "observation": {
        "desc": "运行观察，任务终态自动投影",
        "required": ["content"],
        "statuses": ["recorded"],
        "promote_to": None,
    },
    "lesson": {
        "desc": "可迁移教训，需证据",
        "required": ["content", "evidence_refs"],
        "statuses": ["open", "candidate", "active", "dismissed"],
        "promote_to": "active",
    },
    "habit": {
        "desc": "行动习惯，需 >=2 个不同 flow 的已验证成果才激活",
        "required": ["content", "evidence_refs"],
        "statuses": ["candidate", "active", "dismissed"],
        "promote_to": "active",
    },
    "growth": {
        "desc": "持久成长，需真实改善 + 匹配实验证据",
        "required": ["content", "evidence_refs"],
        "statuses": ["confirmed", "dismissed"],
        "promote_to": "confirmed",
    },
    "belief": {
        "desc": "项目信念，需证据修订",
        "required": ["content", "evidence_refs"],
        "statuses": ["open", "confirmed", "dismissed"],
        "promote_to": "confirmed",
    },
    "preference": {
        "desc": "用户偏好",
        "required": ["content"],
        "statuses": ["active", "dismissed"],
        "promote_to": None,
    },
    "pending": {
        "desc": "待定改进/学习候补：有价值但没想清楚、资料少、风险高，先记录",
        "required": ["content", "gap", "trigger_signal"],
        "statuses": ["open", "progressing", "resolved", "dismissed"],
        "promote_to": "resolved",
    },
    "insight": {
        "desc": "外部资料提炼的想法（学习后不落地就存这里）",
        "required": ["content", "source"],
        "statuses": ["open", "candidate", "adopted", "dismissed"],
        "promote_to": "adopted",
    },
    "issue_note": {
        "desc": "运行问题记录，与 docs/temp.md 互链",
        "required": ["content"],
        "statuses": ["open", "fixed", "dismissed"],
        "promote_to": "fixed",
    },
    "user_insight": {
        "desc": "用户交流中发现（习惯、偏好之外的洞察）",
        "required": ["content"],
        "statuses": ["open", "active", "dismissed"],
        "promote_to": "active",
    },
}

VALID_STATUSES = {t: set(spec["statuses"]) for t, spec in NOTE_TYPES.items()}
VALID_TYPES = set(NOTE_TYPES)


class NoteValidationError(ValueError):
    pass


def validate_record(note_type: str, record: Mapping[str, Any]) -> None:
    """Validate one note before persistence.  Raises NoteValidationError."""
    if note_type not in NOTE_TYPES:
        raise NoteValidationError(f"unknown note_type {note_type!r}; registered: {sorted(VALID_TYPES)}")
    spec = NOTE_TYPES[note_type]
    missing = [k for k in spec["required"] if not str(record.get(k) or "").strip()]
    if missing:
        raise NoteValidationError(f"note_type {note_type} requires fields {missing}")
    status = str(record.get("status") or "open")
    if status not in VALID_STATUSES[note_type]:
        raise NoteValidationError(
            f"note_type {note_type} status {status!r} not in {sorted(VALID_STATUSES[note_type])}")
    evidence = record.get("evidence_refs") or []
    if evidence and not isinstance(evidence, list):
        raise NoteValidationError("evidence_refs must be a list")
    for ref in evidence:
        if not str(ref).strip():
            raise NoteValidationError("evidence_refs contains empty reference")


class NoteStore:
    """Append/replace typed notes in one JSONL ledger.

    The ledger is append-only: new notes and updated versions are appended as
    new rows.  A row is addressed by ``id``; readers keep the *last* row for
    each id (dedupe), so an update is O(1) write even with a large ledger.
    File locking keeps concurrent instances safe.
    """

    def __init__(self, workspace: str | Path):
        self.root = _root(workspace)
        self.directory = self.root / "share/mind/notes"
        self.path = self.directory / "notes.jsonl"

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def _lock(self):
        self._handle = self.path.open("a", encoding="utf-8")
        fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX)
        return self._handle

    def _unlock(self):
        try:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
            self._handle.close()
        except Exception:
            pass

    def append(self, note_type: str, record: Mapping[str, Any], note_id: str | None = None) -> dict[str, Any]:
        note = dict(record)
        note.setdefault("type", note_type)
        note.setdefault("id", note_id or f"note_{uuid.uuid4().hex[:12]}")
        note.setdefault("status", "open")
        note.setdefault("content", "")
        note.setdefault("confidence", 0.5)
        note.setdefault("source", "")
        note.setdefault("evidence_refs", [])
        note.setdefault("created_at", _now())
        note["updated_at"] = _now()
        validate_record(note_type, note)
        self.directory.mkdir(parents=True, exist_ok=True)
        handle = self._lock()
        try:
            handle.write(json.dumps(note, ensure_ascii=False) + "\n")
            handle.flush()
        finally:
            self._unlock()
        return note

    def append_rule(self, note_type: str, record: Mapping[str, Any]) -> dict[str, Any]:
        """(2026-10-31 B3, WALL-E) 规则卡写入前查重合并：同 type + insight 语义相似
        （字符级 Jaccard≥0.6，LLM 生成措辞有微差，精确匹配不可用）且未 dismissed
        的已存在规则 → replace 追加新版本（merge_count+1），不新增重复行，抑制记忆
        规模单调增长。source 含 job_id 每 job 唯一不作合并键——跨 job 同类失配也要
        合并，这正是"按来源合并同类"的核心场景；失配规则沉淀走此入口。"""
        key_insight = str(record.get("insight") or "").strip()
        if key_insight:
            for row in self._rows_current():
                if (row.get("type") == note_type
                        and row.get("status") != "dismissed"
                        and self._insight_similar(str(row.get("insight") or ""), key_insight)):
                    merged = {**row, **dict(record), "id": row.get("id"),
                              "updated_at": _now(),
                              "merge_count": int(row.get("merge_count") or 0) + 1}
                    validate_record(note_type, merged)
                    self.directory.mkdir(parents=True, exist_ok=True)
                    handle = self._lock()
                    try:
                        handle.write(json.dumps(merged, ensure_ascii=False) + "\n")
                        handle.flush()
                    finally:
                        self._unlock()
                    return merged
        return self.append(note_type, record)

    @staticmethod
    def _insight_similar(a: str, b: str) -> bool:
        """字符级 Jaccard 相似度（去空白标点后字符集合）≥0.6 视为同类规则。
        用于 LLM 生成 insight 的去重合并（措辞微差不阻断合并）。"""
        sa = set(re.sub(r"[\s\W]+", "", a))
        sb = set(re.sub(r"[\s\W]+", "", b))
        if not sa or not sb:
            return False
        return len(sa & sb) / len(sa | sb) >= 0.6

    def prune_rules(self) -> dict[str, Any]:
        """(2026-10-31 B3, WALL-E) 规则维护：对 lesson 规则按 insight 相似度聚类，
        同簇重复的保留 confidence/时间最优一条，其余标 dismissed（append 新版本，
        软删除），被证伪/重复的规则不再被 recall 正常召回。轻量幂等，供
        notes.promote 周期触发。"""
        rows = self._rows_current()
        active = [r for r in rows
                  if r.get("type") == "lesson" and r.get("status") != "dismissed"]
        merged = 0
        taken: set[str] = set()
        for i, row in enumerate(active):
            if row.get("id") in taken:
                continue
            group = [row]
            for other in active[i + 1:]:
                if other.get("id") not in taken and self._insight_similar(
                        str(row.get("insight") or ""), str(other.get("insight") or "")):
                    group.append(other)
                    taken.add(other.get("id"))
            if len(group) > 1:
                best = max(group, key=lambda r: (float(r.get("confidence") or 0.0),
                                                 str(r.get("updated_at") or "")))
                for other in group:
                    if other.get("id") != best.get("id"):
                        try:
                            self.replace(other.get("id"), {
                                "status": "dismissed", "reason": "duplicate merged",
                                "merged_into": best.get("id")})
                            merged += 1
                        except Exception:
                            continue
        return {"ok": True, "rules_merged": merged, "lesson_total": len(active)}

    def replace(self, note_id: str, patch: Mapping[str, Any]) -> dict[str, Any] | None:
        """Update one note by id (append new version, readers keep last)."""
        rows = self._dedupe(self._read_all())
        found = None
        for row in rows:
            if row.get("id") == note_id:
                found = row
                break
        if found is None:
            return None
        merged = {**found, **dict(patch), "id": note_id, "updated_at": _now()}
        validate_record(merged.get("type", found.get("type", "observation")), merged)
        handle = self._lock()
        try:
            handle.write(json.dumps(merged, ensure_ascii=False) + "\n")
            handle.flush()
        finally:
            self._unlock()
        return merged

    def record_consumption(self, note_ids: list[str], *, flow_id: str = "",
                           job_id: str = "", effect: str = "") -> dict[str, Any]:
        """Write a consumption receipt: which notes a run actually used and why.

        D2 note-loop closure: recall/round_plan surface notes, and the flow
        finish (promote) records the receipt so note usage is traceable and
        notes that never get consumed can be detected.  Also stamps each
        consumed note with ``last_consumed_at`` so recall can rank by usage.
        """
        note_ids = [str(nid) for nid in note_ids if nid]
        if not note_ids:
            return {"ok": True, "status": "noop", "consumed": []}
        now = _now()
        self.directory.mkdir(parents=True, exist_ok=True)
        for nid in note_ids:
            try:
                self.replace(nid, {"last_consumed_at": now})
            except Exception:
                continue
        receipt = {
            "consumed_at": now, "note_ids": note_ids, "count": len(note_ids),
            "flow_id": str(flow_id), "job_id": str(job_id),
            "effect": str(effect or "")[:500], "source": "notes.record_consumption"}
        with (self.directory / "consumption.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(receipt, ensure_ascii=False) + "\n")
        return {"ok": True, "status": "recorded", "consumed": note_ids,
                "consumed_at": now, "receipt_path": str(self.directory / "consumption.jsonl")}

    @staticmethod
    def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep the last row per note id (append-only versioning)."""
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            nid = row.get("id")
            if not nid:
                continue
            latest[nid] = row
        return list(latest.values())

    def _read_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self.path.open("r", encoding="utf-8", errors="replace") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            try:
                rows = []
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return rows

    def _rows_current(self) -> list[dict[str, Any]]:
        return self._dedupe(self._read_all())

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def list_all(self) -> list[dict[str, Any]]:
        rows = self._rows_current()
        rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return rows

    def recall(self, query: str = "", types: list[str] | None = None,
               statuses: list[str] | None = None, limit: int = 8,
               project_id: str = "") -> list[dict[str, Any]]:
        """Semantic-ish recall: keyword/bigram overlap + status/type filters + recency."""
        rows = self._rows_current()
        tokens = _text_tokens(str(query or ""))
        hits: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            if types and row.get("type") not in types:
                continue
            if statuses and row.get("status") not in statuses:
                continue
            if project_id and row.get("project_id") and row.get("project_id") != project_id:
                continue
            content = (f"{row.get('content','')} {row.get('source','')} {row.get('gap','')} "
                       f"{row.get('insight','')}")
            text_tokens = _text_tokens(content)
            overlap = len(tokens & text_tokens) if tokens else 0
            # (2026-10-31 B2, ExpeL) 提炼规则双召回：insight（if-then 规则卡）命中额外加分，
            # 使规则条目优先于原文快照被召回，降低"原文快照占比"、提升规则可复用性。
            if tokens and row.get("insight") and (tokens & _text_tokens(str(row.get("insight")))):
                overlap += 1
            score = overlap + float(row.get("confidence") or 0.5) * 0.5
            if tokens and overlap == 0:
                continue
            hits.append((score, row))
        hits.sort(key=lambda pair: -pair[0])
        return [row for _, row in hits[:limit]]

    def pending_open(self, limit: int = 10) -> list[dict[str, Any]]:
        return self.recall(query="", types=["pending"], statuses=["open", "progressing"],
                           limit=limit)

    def by_id(self, note_id: str) -> dict[str, Any] | None:
        for row in self._rows_current():
            if row.get("id") == note_id:
                return row
        return None

    def stats(self) -> dict[str, Any]:
        rows = self._rows_current()
        by_type: dict[str, int] = {}
        by_status: dict[str, int] = {}
        for row in rows:
            t = row.get("type") or "?"
            s = row.get("status") or "?"
            by_type[t] = by_type.get(t, 0) + 1
            by_status[s] = by_status.get(s, 0) + 1
        return {"total": len(rows), "by_type": by_type, "by_status": by_status,
                "path": str(self.path)}


def _extract_note_text(value: Any, depth: int = 0) -> str:
    """Recursively pull the most meaningful text out of nested note structures.

    Old memories store ``{'habit': {'content': ..., 'scope': ...}}`` /
    ``{'lesson': {'content': ...}}`` / ``{'design': {'issue': ...}}`` etc.
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict) and depth < 4:
        for k in ("content", "title", "description", "text", "practice", "record",
                  "summary", "note", "symptom", "habit", "lesson", "design", "id"):
            if k in value:
                text = _extract_note_text(value[k], depth + 1)
                if text:
                    return text
        for v in value.values():
            text = _extract_note_text(v, depth + 1)
            if text:
                return text
    if isinstance(value, (list, tuple)) and depth < 4:
        for x in value:
            text = _extract_note_text(x, depth + 1)
            if text:
                return text
    return ""


def _note_text(content: Any, max_len: int = 180) -> str:
    """Render a note content into readable text.

    Old-memory merges stored structured dicts as strings (Python repr with
    single quotes, not JSON). A raw dict dump is unreadable to the LLM and
    defeats the "must obey" contract, so parse both JSON and Python literals
    and recursively extract the meaningful text.
    """
    text = str(content or "")
    s = text.strip()
    if s.startswith("{") or s.startswith("["):
        obj = None
        try:
            obj = json.loads(s)
        except Exception:
            try:
                import ast
                obj = ast.literal_eval(s)
            except Exception:
                obj = None
        if obj is not None:
            extracted = _extract_note_text(obj)
            if extracted:
                text = extracted
    return text[:max_len]


def notes_injection(ctx: Any) -> str:
    """Build the 【长期笔记参考】 prompt segment for the current run context.

    Pulls ``note_injection`` from run_context (or a direct ctx attribute) and
    renders a bounded, user/LLM-readable reference block with the usage
    guidance.  Returns "" when nothing is injected.
    """
    try:
        run_context = getattr(ctx, "run_context", None) or {}
        value = run_context.get("note_injection") if isinstance(run_context, dict) else None
        if not value:
            value = getattr(ctx, "note_injection", None)
        if isinstance(value, str) and value.strip():
            return value
        if not isinstance(value, dict):
            return ""
        notes = value.get("notes") or []
        pending = value.get("pending") or []
        # 全量分类渲染 + 注入预算（2026-10-15）：笔记已浓缩，判断类按角色分组；
        # 但全量注入会让每次 LLM 调用 prompt 过大（实测 20 万+ 字符导致 900s 事件
        # 超时）。预算策略：偏好/约束/pending 必须全量；其余参考组按时间倒序
        # 填充到总预算，超出部分计数并提示"完整库可查 notes.jsonl"。
        groups: dict[str, list[str]] = {}
        for n in notes:
            t = str(n.get('type', 'note'))
            if t == 'observation':
                continue  # observation 是运行投影噪音，不作为约束/经验注入
            # (2026-10-31 B2, ExpeL) 规则卡优先注入：insight（提炼后的 if-then 规则）非空时
            # 用规则卡代替全文注入，控制注入 token；无 insight 保持原文（兼容旧笔记）。
            _inj = str(n.get('insight') or "") if (n.get('insight') or "").strip() else None
            line = f"[{t}·{n.get('status','')}] {_note_text(_inj or n.get('content'), 150)}"
            if n.get("source"):
                line += f"（来源={str(n.get('source'))[:40]}）"
            groups.setdefault(t, []).append(line)
        order = ["preference", "constraint", "habit", "experience", "lesson",
                 "growth", "insight", "belief", "user_insight", "issue_note"]
        hard = groups.get("preference", []) + groups.get("constraint", [])
        pend = []
        for p in pending:
            line = f"[pending·{p.get('status','open')}] {str(p.get('content',''))[:150]}"
            if p.get("gap"):
                line += f"（gap={str(p.get('gap'))[:40]}）"
            if p.get("trigger_signal"):
                line += f"（trigger={str(p.get('trigger_signal'))[:40]}）"
            pend.append(line)
        budget = 60000  # 注入字符总预算（qwen3.8-max 单次调用安全上限）
        blocks = []
        if hard:
            hblock = "【偏好与约束·必须遵守】\n" + "\n".join(hard)
            budget -= len(hblock)
            blocks.append(hblock)
        if pend:
            pblock = "【待办与改进·可解决则落地】\n" + "\n".join(pend)
            budget -= len(pblock)
            blocks.append(pblock)
        omitted_total = 0
        for t in order:
            if t in ("preference", "constraint"):
                continue
            lines = groups.get(t)
            if not lines:
                continue
            label = {"habit": "习惯", "experience": "经验", "lesson": "教训",
                     "growth": "成长", "insight": "洞察", "belief": "信念",
                     "user_insight": "用户认识", "issue_note": "问题记录"}.get(t, t)
            used, omitted = [], 0
            for line in lines:
                if budget - len("\n".join(used)) - len(line) - 24 < 0 and used:
                    omitted += 1
                    continue
                used.append(line)
            omitted_total += omitted
            if used:
                blocks.append(f"【{label}·参考】\n" + "\n".join(used)
                              + (f"\n（其余 {omitted} 条见完整笔记库）" if omitted else ""))
        if not blocks:
            return ""
        return ("【长期笔记参考】这些是长期积累的记录，请真正用于当前步骤，不要当背景忽略：\n"
                + "\n\n".join(blocks)
                + "\n消费要求：在你的输出里体现——1) 与当前步骤相关的偏好/约束必须遵守并注明如何落实；"
                  "2) 能被本次任务解决的 open pending 要落地（转入执行并更新状态）；"
                  "3) 相关经验/习惯可参考借鉴；4) 若本次产生值得记录的新认识，按写入契约输出："
                  "{decision, note_type, content, confidence, gap, trigger_signal, evidence_refs, reason}。"
                  "笔记不等于已验证事实，使用前核对 evidence_refs；与当前步骤无关的略过；"
                  "完整笔记库见 share/mind/notes/notes.jsonl，如需更多某类型笔记可明确要求。\n")
    except Exception:
        return ""
