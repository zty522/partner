"""Per-item discussion threads for the /review console (2026-12-16 redesign).

Every review item (protocol rule, rubric, rule patch, or case) can be discussed
in its own thread stored under ``<workspace>/share/review/discussions/<key>.jsonl``.
A user message posted from the console triggers a local LLM assistant reply
(adream / DeepSeek via ``partner.llm.seam``) in a background thread so the page
shows the thread immediately; the reply is appended to the same JSONL file and
the page polls for it.  Protocol agents may also append replies (``role=agent``)
through ``scripts/review_cli.py discuss-reply`` so a human/agent discussion is
preserved as evidence.

This module never approves, rejects or labels anything: it only records the
discussion.  Approvals/rejections stay in the user-only paths
(``protocol_approval`` / ``protocol_patch`` / ``review_store.label_case``).
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DISCUSS_REL = "share/review/discussions"
MAX_TEXT = 4000
_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,140}$")
_INFLIGHT: set[str] = set()
_INFLIGHT_LOCK = threading.Lock()

EFFECT_HINTS = {
    "artifact_policy": (
        "生效后：用户没有明确要求文件/下载/报告/代码文件时，直接回答不附产物，正文也不出现"
        "「产物：」「本次运行没有登记产物」等与对话无关的工作提示；用户明确要文件时照常登记产物"
        "并在正文说明它是什么；目录、脚本日志或内部审计文件不算业务产物。"
    ),
    "reply_shape": (
        "生效后：先给结论/直接答案再给依据；普通问答 2–4 句，解释/方案类至少 3 句；"
        "不把 JSON、mode、flow、路由、哈希、内部编号写进用户可见正文；任务结果区分「已执行并有证据」"
        "与「仅计划/未执行」。"
    ),
    "when_to_ask": (
        "生效后：普通问答不反问；需要操作电脑、修改生产代码、删除/覆盖文件或对外发送时按现有门禁"
        "先确认或审批；工作流内部实现细节可自行决定，影响用户可见结果/范围/成本/不可逆后果的先问；"
        "追问一次只问关键问题并给默认选项。"
    ),
}

SYSTEM_PROMPT = """你是 Partner 交互协议评审的「协议设计助手」，在用户逐条讨论时解释、评估建议和说明后果。规则：
1. 只基于下面给出的条目原文、协议状态与实验证据回答；不确定就明说，不要编造数字或未给出的实验结果。
2. 中文，简洁：先结论，再依据/影响/建议，通常 3–6 句或 3–4 个短条目，不要客套。
3. 用户问「改了之后的效果」时：引用条目条款，说明生效后具体行为变化、可能副作用，以及证据支持到什么程度（没有数据就说明还没有用户确认数据/实验支撑）。
4. 用户提建议时：先复述你理解的改法，再评估影响范围，指出需要改哪条规则/rubric/哪个文件、是否需要重跑三臂实验或重新批准；不要声称你已经改了任何东西。
5. 用户说不想批准时：确认这是允许的，说明不批准的后果（未生效的规则保持不生效；已生效的规则会被撤销并版本 +1；补丁不会被应用），并提示如何重新批准；不要施压，不要代替用户决定。
6. 只有「用户」能批准、不批准、撤销批准或确认标签；你不能执行这些操作，也不要说已完成。操作入口用中文自然描述（例如「点『不批准』按钮」「在案例卡片选『确认本条』」）。
7. 不要输出内部 API 路径、JSON 字段名、哈希或日志编号；必要时用中文名（例如「协议版本」「协议账本」）。"""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def discussions_root(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / DISCUSS_REL


def parse_item(item: str) -> tuple[str, str, str]:
    """Return ``(kind, ident, key)`` for rule/rubric/patch/case/check/item/proposal."""
    raw = str(item or "").strip()
    if not raw:
        raise ValueError("item is required")
    kind, _, ident = raw.partition(":")
    if kind == "rubric":
        ident = ""
    elif kind in ("rule", "patch", "case", "check", "item", "proposal"):
        if not ident:
            raise ValueError(f"bad item: {raw}")
    else:
        raise ValueError(f"unknown item type: {kind}")
    key = kind if not ident else f"{kind}_{ident}"
    if not _KEY_RE.match(key):
        raise ValueError(f"bad item: {raw}")
    return kind, ident, key


def canonical_item(item: str) -> str:
    kind, ident, _ = parse_item(item)
    return f"{kind}:{ident}" if ident else kind


def thread_path(workspace: str | Path, item: str) -> Path:
    _, _, key = parse_item(item)
    return discussions_root(workspace) / f"{key}.jsonl"


def load_thread(workspace: str | Path, item: str) -> list[dict[str, Any]]:
    path = thread_path(workspace, item)
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def pending_reply(workspace: str | Path, item: str) -> bool:
    thread = load_thread(workspace, item)
    return bool(thread) and thread[-1].get("role") == "user"


def _append(workspace: str | Path, key: str, message: dict[str, Any]) -> None:
    path = discussions_root(workspace) / f"{key}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(message, ensure_ascii=False) + "\n")


def _audit(workspace: str | Path, event: str, payload: dict[str, Any]) -> None:
    try:
        from partner.evolution.review_store import append_audit

        append_audit(workspace, event, payload)
    except Exception:  # noqa: BLE001 - discussion must not fail because audit is unavailable
        pass


def post_message(workspace: str | Path, item: str, text: str, *, kind: str = "message",
                 author: str = "user", role: str = "user") -> dict[str, Any]:
    """Append one message to an item thread (user message or a manual reply)."""
    kind_, ident, key = parse_item(item)
    body = str(text or "").strip()
    if not body:
        raise ValueError("text is required")
    if len(body) > MAX_TEXT:
        raise ValueError(f"text too long (max {MAX_TEXT} chars)")
    msg = {
        "id": "m_" + hashlib.sha1(f"{time.time_ns()}|{key}|{body}".encode("utf-8")).hexdigest()[:12],
        "ts": _now(),
        "role": str(role or "user"),
        "kind": str(kind or "message"),
        "author": str(author or role or "user"),
        "text": body,
    }
    _append(workspace, key, msg)
    _audit(workspace, "review.discussion_posted",
           {"item": f"{kind_}:{ident}" if ident else kind_, "role": msg["role"], "chars": len(body)})
    return msg


def _class_name(class_id: str) -> str:
    from partner.evolution.review_store import CLASS_BY_ID

    return str((CLASS_BY_ID.get(class_id) or {}).get("name") or class_id)


def item_context(workspace: str | Path, item: str) -> dict[str, Any]:
    """Collect the item's own text plus the protocol/experiment background for the assistant."""
    kind, ident, key = parse_item(item)
    ws = Path(workspace).expanduser().resolve()
    from partner.evolution import protocol_approval, protocol_patch, review_store

    ctx: dict[str, Any] = {"item": canonical_item(item), "kind": kind, "key": key,
                           "title": "", "status": "", "body": "", "effect": ""}
    if kind == "rule":
        data = protocol_approval.list_rule_drafts(
            directory=protocol_approval._rules_root(ws), workspace=ws)
        rule = next((r for r in data["rules"] if r.get("id") == ident), None)
        if rule is None:
            raise KeyError(f"unknown rule: {ident}")
        ctx.update({
            "title": f"{rule.get('title') or ident}（{ident}）",
            "status": str(rule.get("status") or "proposed"),
            "body": str(rule.get("body") or "").strip(),
            "effect": EFFECT_HINTS.get(ident, ""),
            "meta": {k: rule.get(k) for k in ("version", "scope", "approved_by", "approved_at",
                                               "rejected_by", "rejected_at", "reject_reason")},
            "protocol_version": data["protocol_version"],
            "approved_rules": data["approved_rules"],
        })
    elif kind == "rubric":
        state = protocol_approval.ensure_rubric(ws)
        md, _ = protocol_approval._rubric_paths(ws)
        body = md.read_text(encoding="utf-8") if md.is_file() else ""
        ctx.update({
            "title": "太简略 rubric（too_brief_reply 的判定判据）",
            "status": str(state.get("status") or "proposed"),
            "body": body.strip(),
            "effect": ("生效后：重评与 rubric-check 用这份 rubric 判断一条直接回答是否「太简略」；"
                       "没有它，rubric-check 不会给出太简略判定（T9 只做确定性检查）。"),
            "meta": {k: state.get(k) for k in ("approved_by", "approved_at", "rejected_by",
                                               "rejected_at", "reason", "note")},
        })
    elif kind == "patch":
        patches = protocol_patch.list_patches(ws)
        patch = next((p for p in patches if p.get("patch_id") == ident), None)
        if patch is None:
            raise KeyError(f"unknown patch: {ident}")
        ctx.update({
            "title": f"规则补丁 · {patch.get('claim_id') or ident}",
            "status": str(patch.get("status") or "proposed"),
            "body": str(patch.get("diff") or "").strip()[:3000],
            "effect": (f"生效后：把补丁应用到 rules/{patch.get('target')}，协议版本 +1；"
                       f"来源：T8 三臂实验 {patch.get('claim_id')} verdict={patch.get('verdict')}。"),
            "meta": {k: patch.get(k) for k in ("patch_id", "claim_id", "target", "verdict", "effect",
                                                "label", "approved_by", "approved_at",
                                                "rejected_by", "rejected_at", "reject_reason")},
        })
    elif kind == "case":
        rows = review_store.load_cases(ws)
        case = next((r for r in rows if r.get("case_id") == ident), None)
        if case is None:
            raise KeyError(f"unknown case: {ident}")
        prelabel = case.get("agent_prelabel") or {}
        class_id = str(case.get("class_id") or "")
        body_lines = [
            f"类别：{_class_name(class_id)}（{class_id}）",
            f"用户：{case.get('user_msg', '')}",
            f"Partner 回复：{case.get('reply', '')}",
            f"产物：{case.get('artifacts') or '无'}",
            f"预判：{prelabel.get('label')}（置信 {prelabel.get('confidence')}，{prelabel.get('stratum')}）"
            "——仅用于冒烟/排序，不是用户标签",
            f"用户当前标签：{case.get('user_label') or '未确认'}",
            f"状态：{case.get('status')}",
        ]
        ctx.update({
            "title": f"案例 · {_class_name(class_id)} · {ident}",
            "status": str(case.get("status") or ""),
            "body": "\n".join(body_lines),
            "effect": ("确认标签后该案例进入基线（只计入用户确认的标签）；同一案例的 user_label "
                       "只能确认一次，确认后不可更改。"),
        })
    elif kind == "check":
        from partner.evolution import review_checks

        check = review_checks.check_by_id(ws, ident)
        if check is None:
            raise KeyError(f"unknown check: {ident}")
        ctx.update({
            "title": f"检查项 · {check.get('name')}（{ident}）",
            "status": str(check.get("status") or "proposed"),
            "body": "\n".join([
                f"定义：{check.get('definition', '')}",
                f"检测：{check.get('detect') or {}}",
                f"类型：{check.get('label_kind')} / {check.get('direction')} / {check.get('granularity')}",
                f"归因：{check.get('attribution')}；可复现：{check.get('reproducible')}",
                f"来源：{check.get('source')}；试标：{check.get('trial') or {}}",
                f"标签：{check.get('labels') or []}",
                f"证据：{check.get('evidence') or []}",
        ]),
            "effect": "检查项是用户资产；批准后进入 20 条试标，试标完成后才全量 active。agent 只能提议，不会自动生效。",
            "meta": {k: check.get(k) for k in ("check_id", "name", "status", "source", "version", "created_by",
                                                "approved_by", "approved_at", "trial", "evidence", "detect")},
        })
    elif kind == "item":
        from partner.evolution import review_items

        row = review_items.get_item(ws, ident)
        if row is None:
            raise KeyError(f"unknown item: {ident}")
        prelabel = row.get("agent_prelabel") or {}
        ctx.update({
            "title": f"改进项 · {_class_name(str(row.get('check_id') or ''))} · {ident}",
            "status": str(row.get("status") or ""),
            "body": "\n".join([
                f"检查项：{row.get('check_id')}（{_class_name(str(row.get('check_id') or ''))}）",
                f"用户：{row.get('user_msg', '')}",
                f"Partner 回复：{row.get('reply', '')}",
                f"产物：{row.get('artifacts') or '无'}",
                f"预判：{prelabel.get('label')}（{prelabel.get('confidence')} / {prelabel.get('stratum')}）——仅排序，不是用户标签",
                f"用户标签：{row.get('user_label') or '未确认'}（一次性只读）",
                f"observed：{row.get('observed') or []}",
                f"状态：{row.get('status')}；ever_fixed={row.get('ever_fixed')}",
            ]),
            "effect": "snapshot 永不改；label 只有用户能确认一次；observed 随当前版本重算；标签≠observed 为失败；needs_review 不参与统计。",
            "meta": {k: row.get(k) for k in ("item_id", "check_id", "status", "label_kind", "user_label",
                                              "user_label_at", "observed", "ever_fixed", "snapshot_hash",
                                              "snapshot_ref", "agent_prelabel", "evidence_ref", "signal_ids")},
        })
    elif kind == "proposal":
        from partner.evolution import review_checks

        prop = next((p for p in review_checks.list_proposals(ws)
                     if str(p.get("proposal_id")) == ident or str(p.get("check_id")) == ident), None)
        if prop is None:
            raise KeyError(f"unknown proposal: {ident}")
        ctx.update({
            "title": f"检查项提案 · {prop.get('name')}（{prop.get('check_id')}）",
            "status": str(prop.get("status") or "proposed"),
            "body": "\n".join([
                f"定义：{prop.get('definition', '')}",
                f"检测：{prop.get('detect') or {}}",
                f"来源：{prop.get('source')}；证据：{prop.get('evidence') or []}",
                f"类型：{prop.get('label_kind')} / {prop.get('direction')} / {prop.get('granularity')}",
                f"创建：{prop.get('created_by')} @ {prop.get('created_at')}",
            ]),
            "effect": "提案只有用户批准后才会加入 rules/checks.json 并进入试标；不批准/未采纳会保留记录。",
            "meta": {k: prop.get(k) for k in ("proposal_id", "check_id", "name", "status", "source",
                                               "evidence", "detect", "created_by", "created_at",
                                               "rejected_by", "rejected_at", "reject_reason")},
        })
    # Shared background: protocol state, confirmed counts/baselines and recent rounds.
    try:
        from partner.evolution.review_metrics import review_metrics

        metrics = review_metrics(ws)
        ctx["background"] = {
            "protocol_version": metrics.get("protocol_version"),
            "approved_rules": metrics.get("approved_rules"),
            "classes": metrics.get("classes"),
            "rounds": metrics.get("rounds"),
        }
    except Exception:  # noqa: BLE001 - background is best-effort
        ctx["background"] = {}
    # Experiment report excerpt for "what changed / what evidence" questions.
    report = ws / "docs-local/evidence/20261215-protocol-evolve/REPORT.md"
    if report.is_file():
        try:
            ctx["evidence_excerpt"] = report.read_text(encoding="utf-8")[:2600]
        except OSError:
            pass
    return ctx


def _user_prompt(ctx: dict[str, Any]) -> str:
    parts = [f"【当前讨论的条目】{ctx['item']} · {ctx['title']}", f"状态：{ctx['status']}"]
    if ctx.get("effect"):
        parts.append(f"效果说明：{ctx['effect']}")
    if ctx.get("body"):
        parts.append(f"条目原文：\n{ctx['body']}")
    if ctx.get("meta"):
        parts.append("元信息：" + json.dumps(ctx["meta"], ensure_ascii=False))
    background = ctx.get("background") or {}
    if background:
        parts.append("协议与数据背景：" + json.dumps(background, ensure_ascii=False)[:2400])
    if ctx.get("evidence_excerpt"):
        parts.append("实验与证据摘录（REPORT.md）：\n" + ctx["evidence_excerpt"])
    return "\n\n".join(parts)


def generate_reply(workspace: str | Path, item: str) -> dict[str, Any]:
    """Generate and append one assistant reply for the item's current thread state."""
    ws = Path(workspace).expanduser().resolve()
    try:
        ctx = item_context(ws, item)
    except KeyError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        import asyncio

        from partner.llm.seam import build_provider

        provider = build_provider(str(ws))
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _user_prompt(ctx)},
        ]
        resp = asyncio.run(provider.chat(messages, max_tokens=700, temperature=0.2,
                                         timeout=120.0, purpose="review_discuss"))
        text = str(getattr(resp, "content", "") or "").strip()
    except Exception as exc:  # noqa: BLE001
        _audit(ws, "review.discussion_reply_failed",
               {"item": ctx["item"], "error": f"{type(exc).__name__}: {exc}"})
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if not text:
        _audit(ws, "review.discussion_reply_failed", {"item": ctx["item"], "error": "empty reply"})
        return {"ok": False, "error": "assistant returned empty reply"}
    msg = post_message(ws, item, text, kind="reply", author="协议设计助手（自动）", role="assistant")
    _audit(ws, "review.discussion_replied", {"item": ctx["item"], "chars": len(text)})
    return {"ok": True, "message": msg}


def _lock_for(ws: Path, key: str) -> Any:
    path = discussions_root(ws) / f"{key}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w", encoding="utf-8")
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except Exception:  # noqa: BLE001 - locking is best-effort (e.g. Windows dev box)
        pass
    return handle


def spawn_reply(workspace: str | Path, item: str) -> bool:
    """Start a background reply job (returns False when one is already in flight)."""
    _, _, key = parse_item(item)
    ws_path = Path(workspace).expanduser().resolve()
    marker = f"{ws_path}|{key}"
    with _INFLIGHT_LOCK:
        if marker in _INFLIGHT:
            return False
        _INFLIGHT.add(marker)

    def _run() -> None:
        lock = _lock_for(ws_path, key)
        try:
            generate_reply(ws_path, item)
        finally:
            try:
                lock.close()
            except Exception:  # noqa: BLE001
                pass
            with _INFLIGHT_LOCK:
                _INFLIGHT.discard(marker)

    threading.Thread(target=_run, name=f"review-discuss-{key}", daemon=True).start()
    return True


def reply_inflight(workspace: str | Path, item: str) -> bool:
    _, _, key = parse_item(item)
    marker = f"{Path(workspace).expanduser().resolve()}|{key}"
    with _INFLIGHT_LOCK:
        return marker in _INFLIGHT


def _item_from_key(key: str) -> str:
    if key == "rubric":
        return "rubric"
    kind, sep, ident = key.partition("_")
    if sep and kind in ("rule", "patch", "case", "check", "item", "proposal") and ident:
        return f"{kind}:{ident}"
    return ""


def all_threads(workspace: str | Path) -> dict[str, dict[str, Any]]:
    """Summaries keyed by canonical item string (``rule:artifact_policy`` …)."""
    root = discussions_root(workspace)
    out: dict[str, dict[str, Any]] = {}
    if not root.is_dir():
        return out
    for path in sorted(root.glob("*.jsonl")):
        item = _item_from_key(path.stem)
        if not item:
            continue
        thread = load_thread(workspace, item)
        if not thread:
            continue
        last = thread[-1]
        out[item] = {
            "key": path.stem,
            "count": len(thread),
            "last_role": last.get("role"),
            "last_ts": last.get("ts"),
            "pending": last.get("role") == "user" or reply_inflight(workspace, item),
            "preview": str(last.get("text") or "")[:80],
        }
    return out


__all__ = ["DISCUSS_REL", "EFFECT_HINTS", "SYSTEM_PROMPT", "all_threads", "canonical_item",
           "discussions_root", "generate_reply", "item_context", "load_thread", "parse_item",
           "pending_reply", "post_message", "reply_inflight", "spawn_reply", "thread_path"]
