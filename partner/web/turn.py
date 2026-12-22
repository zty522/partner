"""Auto-routed turns + append-only work bubbles for the single-page web console.

One user message in the chat page is answered directly when it is a question
(``chat``) or promoted into a bounded work job when it needs multi-step
execution (``work``).  The decision is made by the chat model itself via
``partner.web.chat``'s router marker; this module only wires the pieces:

* ``POST /api/turn`` accepts one message (callback installed into
  ``partner.web.chat``; the reply thread runs the router and, on
  ``WORK_REQUIRED``, starts a work job here).
* a daemon monitor *appends* progress steps to the assistant bubble (it never
  rewrites the bubble text), so a work bubble is a flow-like trace: every step
  (计划 / 路由 / 执行 / 验证 / 结算 / 完成) with its own timestamp survives.
* when the job reaches a terminal status the bubble text is written exactly
  once (summary + artifact download links) and a final step is appended.
* ``recover_interrupted_turns`` runs at web startup: running bubbles are
  finalized from the job's terminal state, or their monitor is resumed.
* ``GET /api/models`` lists the models configured in ``config/api.json`` so the
  UI can offer a model picker now and grow later without frontend changes.
* ``GET /api/work/<job_id>/result`` exposes the summary + artifacts.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from flask import abort, jsonify, request, send_file

logger = logging.getLogger("partner.web.turn")

TERMINAL_STATUSES = {"completed", "failed", "cancelled", "blocked", "expired"}
UPLOAD_REL = Path("state") / "uploads"
MAX_UPLOAD_FILES = 5
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_UPLOAD_TOTAL_BYTES = 60 * 1024 * 1024
# Append-only work bubbles: at most this many steps are kept, the final text is
# capped so one bubble stays readable.
WORK_STEP_LIMIT = 40
WORK_TEXT_LIMIT = 0  # 0 = no user-visible cap
# The bounded action reply ends with a four-line receipt contract.  When two
# nodes both surface that terminal block the bubble printed it twice; keep the
# first copy of each labelled line so the user sees one truthful receipt.
_CONTRACT_LINE = re.compile(r"^\u3010(\u4ea7\u51fa|\u6267\u884c|\u771f\u5b9e\u53d1\u73b0|\u672a\u89e3\u51b3|\u4e1a\u52a1\u4ea7\u7269)\u3011")


def _dedupe_contract_lines(text: str) -> str:
    """Collapse a repeated execute-contract block in one bubble body."""
    seen: set[str] = set()
    kept: list[str] = []
    for line in str(text or "").splitlines():
        match = _CONTRACT_LINE.match(line.strip())
        if match:
            label = match.group(1)
            if label in seen:
                continue
            seen.add(label)
        kept.append(line)
    return "\n".join(kept)
WORK_STEP_DETAIL_LIMIT = 200
MONITOR_POLL_SECONDS = 2.0
MONITOR_MAX_SECONDS = 60 * 60 * 2
# Event types are namespaced (``project.action_execute``); map them onto the
# five human step labels.  First matching rule wins.
_EVENT_LABEL_RULES = (
    ("intent", "路由"),
    ("route", "路由"),
    ("recall", "路由"),
    ("plan", "计划"),
    ("propose", "计划"),
    ("verify", "验证"),
    ("critic", "验证"),
    ("check", "验证"),
    ("compare", "验证"),
    ("settl", "结算"),
    ("deliver", "结算"),
    ("send", "结算"),
    ("compose", "结算"),
    ("reconcile", "结算"),
    ("reflect", "结算"),
    ("complete", "完成"),
    ("done", "完成"),
    ("final", "完成"),
    ("action", "执行"),
    ("execute", "执行"),
    ("build", "执行"),
    ("freeze", "执行"),
    ("inspect", "执行"),
    ("observe", "执行"),
    ("diagnose", "执行"),
    ("evolve", "执行"),
    ("learn", "执行"),
    ("promote", "执行"),
)
SUMMARY_ARTIFACT_KINDS = ("result_summary", "report_markdown")
# Which artifact kinds belong in the chat bubble, most useful first.
ARTIFACT_PRIORITY = {
    "report_pdf": 0,
    "report_markdown": 1,
    "result_summary": 2,
    "run_summary": 3,
    "figure": 4,
    "image": 4,
    "chart": 4,
    "table": 5,
    "source_file": 6,
    "document": 7,
}
# Work outputs are written by the flow into the job working directory.  The
# artifact index only tracks runtime JSON receipts by default, so the console
# registers the deliverables on demand (idempotent) to give the bubble real
# download links instead of "本次运行没有登记产物".
WORK_OUTPUT_KINDS = {
    ".pdf": "report_pdf",
    ".md": "report_markdown",
    ".json": "result_summary",
    ".csv": "table",
    ".tsv": "table",
    ".png": "figure",
    ".jpg": "figure",
    ".jpeg": "figure",
    ".gif": "figure",
    ".svg": "figure",
    ".txt": "run_summary",
}
# Evidence/process files are not deliverables: they stay downloadable in the
# run record, but the bubble only carries files a reader would actually open.
_BUBBLE_EVIDENCE_NAMES = {
    "receipt.json", "source.txt", "source.bin", "raw.bin", "deep_read.json",
    "source_excerpts.json", "source_metrics.csv", "business_snapshot.json",
    "execution_contract.json", "input_consumption.json", "manifest.json",
    "snapshot.json", "reply_reconciliation.json", "events.jsonl",
    "job_terminal_state.json", "verified_project_artifacts.json",
    "context.json", "prompt.txt", "response.txt", "deep_read_summary.json",
    "evidence_extract.txt", "synthesis.json", "gap_report.json",
}
_BUBBLE_EVIDENCE_PREFIXES = (
    "receipt", "source_", "source_excerpt", "deep_read", "business_snapshot",
    "evidence_",
    "execution_contract", "input_consumption", "manifest", "run_receipt",
    "token_ledger", "job_terminal", "baseline_", "candidate_",
)
# One bubble should point at a few deliverables, not the whole run directory.
BUBBLE_ARTIFACT_LIMIT = 6

_WORK_SYSTEM_NAMES = {
    "execution_contract.json",
    "input_consumption.json",
    "verified_project_artifacts.json",
    "events.jsonl",
    "manifest.json",
    "snapshot.json",
    "reply_reconciliation.json",
    "bet.json",
}
_WORK_SYSTEM_PREFIXES = (
    "base_bet", "stl_bet", "rcpt_bet", "exp_bet", "experiment_",
    "job_terminal_state", "token_ledger",
)
LOCAL_SUBJECT = {
    "subject_id": "local-operator",
    "display_name": "本机管理员",
    "allowed_instances": ["01"],
}

_MONITORS: dict[str, threading.Thread] = {}
_MONITORS_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _workspace() -> Path:
    from partner.web.api import _workspace_root
    return Path(_workspace_root())


def _subject() -> dict:
    from partner.web.api import _resolve_caller_subject
    return _resolve_caller_subject()


def _api_json(workspace: Path) -> dict:
    try:
        return json.loads((workspace / "config" / "api.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def model_catalog(workspace: Path) -> dict:
    """Selectable models from ``config/api.json`` (one row per provider block)."""
    data = _api_json(workspace)
    apis = data.get("apis") or {}
    default_provider = str(data.get("default_provider") or "").strip().lower()
    rows: list[dict[str, Any]] = []
    for name, cfg in apis.items():
        if not isinstance(cfg, dict):
            continue
        model = str(cfg.get("model") or "").strip()
        if not model or not str(cfg.get("api_key") or "").strip():
            continue
        rows.append({
            "id": model,
            "model": model,
            "provider": str(name),
            "label": model,
            "default": str(name).lower() == default_provider,
        })
    rows.sort(key=lambda row: (not row["default"], row["id"]))
    default_model = next((row["model"] for row in rows if row["default"]),
                         rows[0]["model"] if rows else "")
    return {"models": rows, "default": default_model}


def path_for_model(workspace: Path, model: str) -> str | None:
    """Map a model id to a configured provider name; ``""`` = config default."""
    model = str(model or "").strip()
    if not model:
        return ""
    catalog = model_catalog(workspace)
    for row in catalog["models"]:
        if row["model"] == model:
            return "" if row["default"] else row["provider"]
    if catalog["default"] == model:
        return ""
    return None


def _record(workspace: Path, job_id: str) -> dict:
    try:
        from partner.index.job_repository import init as init_repo
        return init_repo(workspace).get_record(job_id) or {}
    except Exception:  # noqa: BLE001 - result rendering must not crash
        logger.exception("turn: failed to read job %s", job_id)
        return {}


def _read_text(workspace: Path, path: str, limit: int = 4000) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = workspace / raw
    try:
        return candidate.read_text(encoding="utf-8", errors="replace").strip()[:limit]
    except OSError:
        return ""


def _artifact_rows(workspace: Path, job_id: str) -> list[dict]:
    try:
        from partner.index import artifact_repository
        repo = artifact_repository.init(workspace)
        return repo.by_job(job_id) or []
    except Exception:  # noqa: BLE001
        logger.exception("turn: artifact lookup failed for %s", job_id)
        return []


def _public_artifact(row: dict) -> dict:
    artifact_id = str(row.get("artifact_id") or "")
    path = str(row.get("path") or "")
    return {
        "artifact_id": artifact_id,
        "name": Path(path).name,
        "kind": str(row.get("kind") or ""),
        "path": path,
        "size_bytes": int(row.get("byte_size") or 0),
        "sha256": str(row.get("sha256") or ""),
        "media_type": str(row.get("media_type") or ""),
        "created_at": row.get("created_at"),
        "download_url": f"/api/artifacts/{artifact_id}/download" if artifact_id else "",
    }


_EXPLICIT_ARTIFACT_REQUEST = (
    r"(?:生成|给我|制作|输出)(?:一[个份张])?(?:可下载的|可下载)?(?:附件|文件|图片|报告)|"
    r"(?:导出|保存为|另存为|下载|附件交付)|\b(?:downloadable|export|deliverable|artifact)\b|"
    r"\.(?:md|pdf|docx|xlsx|csv|tsv|json|py|png|jpe?g)\b"
)


def _wants_explicit_artifact(request: str) -> bool:
    return bool(re.search(_EXPLICIT_ARTIFACT_REQUEST, str(request or ""), re.I))


def _bubble_deliverable(item: dict) -> bool:
    """Whether an artifact is a genuine deliverable for the bubble."""

    name = Path(str(item.get("path") or item.get("name") or "")).name.lower()
    if name in _BUBBLE_EVIDENCE_NAMES:
        return False
    if name.startswith(_BUBBLE_EVIDENCE_PREFIXES):
        return False
    return item.get("kind") in ARTIFACT_PRIORITY


def _bubble_artifacts(rows: list[dict], request: str = "") -> list[dict]:
    """A short list of real deliverables (evidence files stay in the run record).

    The same file can be indexed twice (absolute path from the work-output scan and
    relative path from flow events); collapse those to one bubble entry by name.
    """

    if re.search(
            r"(?:不要|无需|不用|不需要)(?:生成|提供|创建|给我)?(?:附件|文件|报告)", request or ""):
        return []
    explicit = _wants_explicit_artifact(request)
    if request and not explicit:
        from partner.routing import needs_external_retrieval
        if not needs_external_retrieval(request):
            return []
    artifacts = [_public_artifact(row) for row in rows]
    if explicit:
        allowed = {"report_markdown", "report_pdf", "source_file", "document", "run_summary"}
        text = str(request or "").lower()
        if any(needle in text for needle in ("csv", "tsv", "表格", "table")):
            allowed.add("table")
        if any(needle in text for needle in ("png", "jpg", "jpeg", "图片", "图", "figure", "image")):
            allowed |= {"figure", "image", "chart"}
        if "json" in text:
            allowed.add("result_summary")
    else:
        allowed = {"report_markdown", "report_pdf"}
    ranked = sorted(
        (item for item in artifacts if _bubble_deliverable(item)
         and item.get("kind") in allowed),
        key=lambda item: (ARTIFACT_PRIORITY.get(item["kind"], 99), item["name"].lower()),
    )
    limit = BUBBLE_ARTIFACT_LIMIT if explicit else 2
    seen: set[str] = set()
    unique: list[dict] = []
    for item in ranked:
        name = Path(str(item.get("path") or item["name"])).name.lower()
        if name in seen:
            continue
        seen.add(name)
        unique.append(item)
        if len(unique) >= limit:
            break
    return unique


def _elapsed_seconds(record: dict) -> float:
    try:
        from datetime import datetime, timezone
        created = str(record.get("created_at") or "")
        finished = str(record.get("finished_at") or record.get("updated_at") or "")
        if not created:
            return 0.0
        start = datetime.fromisoformat(created.replace("Z", "+00:00"))
        end = datetime.fromisoformat(finished.replace("Z", "+00:00")) if finished else datetime.now(timezone.utc)
        return max(0.0, (end - start).total_seconds())
    except (TypeError, ValueError):
        return 0.0


def _format_elapsed(seconds: float) -> str:
    total = int(max(0, seconds))
    if total < 60:
        return f"{total} 秒"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {secs:02d} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes:02d} 分"


def _clean_flow_summary(text: str) -> str:
    """Reject machine flow dumps/raw JSON/tool traces; keep human summary only."""
    body = str(text or "").strip()
    if not body:
        return ""
    if body.startswith("# Flow 运行摘要") or "每 Event 一行" in body[:200]:
        return ""
    if body.startswith("{") or body.startswith("["):
        return ""
    if body.startswith("<tool_exec") or 'python3 - "$W"' in body[:300]:
        return ""
    return body


def _summary_from_artifacts(workspace: Path, rows: list[dict]) -> str:
    ordered = sorted(
        (row for row in rows if str(row.get("kind") or "") in SUMMARY_ARTIFACT_KINDS),
        key=lambda row: 0 if str(row.get("kind")) == "report_markdown" else 1,
    )
    for row in ordered:
        path = str(row.get("path") or "")
        if "notify" in Path(path).name:
            continue
        text = _clean_flow_summary(_read_text(workspace, path, limit=6000))
        if text:
            return text
    return ""


def _event_rows(workspace: Path, job_id: str) -> list[dict]:
    """Finished events of a job's run log, oldest first (deduplicated)."""
    path = workspace / "state" / "run_logs" / job_id / "events.jsonl"
    rows: list[dict] = []
    seen: set[str] = set()
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(payload, dict):
                    continue
                if str(payload.get("phase") or "") != "finished":
                    continue
                event_id = str(payload.get("event_id") or "").strip()
                event_type = str(payload.get("event_type") or "").strip()
                flow_id = str(payload.get("flow_id") or "")
                if not event_id or not event_type or event_id in seen:
                    continue
                # Lifecycle notification flows are acknowledgements, not work.
                if flow_id.startswith("notify_"):
                    continue
                seen.add(event_id)
                rows.append({
                    "event_id": event_id,
                    "event_type": event_type,
                    "at": payload.get("at"),
                    "flow_id": flow_id,
                    "status": str(payload.get("status") or ""),
                })
    except OSError:
        return []
    return rows


_HUMAN_PHASES = (
    ("source_retrieve", "收集资料"),
    ("retrieve", "收集资料"),
    ("fetch", "收集资料"),
    ("read", "阅读资料"),
    ("execute", "执行分析"),
    ("action", "执行分析"),
    ("verify", "核验结论"),
    ("checked", "核验结论"),
    ("compose", "整理回复"),
    ("message_critic", "审查回复"),
    ("send", "发送结果"),
    ("delivery", "发送结果"),
    ("settl", "结算"),
    ("reflect", "反思"),
    ("remember", "整理经验"),
    ("promote", "整理经验"),
    ("plan", "规划"),
    ("route", "路由"),
    ("understand", "理解请求"),
    ("background", "等待后台回执"),
)


def human_phase(event_id: str) -> str:
    """Human-readable current phase for the running work header."""

    lowered = str(event_id or "").lower()
    for needle, label in _HUMAN_PHASES:
        if needle in lowered:
            return label
    return "执行"


def _event_label(event_type: str) -> str:
    lowered = str(event_type or "").lower()
    for needle, label in _EVENT_LABEL_RULES:
        if needle in lowered:
            return label
    return "执行"


def _append_work_step(workspace: Path, conversation_id: str, message_id: str,
                      label: str, detail: str, status: str = "ok",
                      event_id: str = "", raw_detail: str = "") -> dict | None:
    """Append one step to a work bubble (never touched text; idempotent)."""
    from partner.web import chat as chat_store
    return chat_store.append_step(
        workspace=workspace, conversation_id=conversation_id,
        message_id=message_id, label=label,
        detail=str(detail or "")[:WORK_STEP_DETAIL_LIMIT],
        status=status, event_id=event_id, raw_detail=raw_detail,
        limit=WORK_STEP_LIMIT,
    )


def append_step(workspace: Path, conversation_id: str, message_id: str,
                label: str, detail: str, status: str = "ok") -> dict | None:
    """Append a progress step to a work bubble; old text is never rewritten."""
    return _append_work_step(workspace, conversation_id, message_id, label,
                             detail, status=status)


def _job_progress(workspace: Path, job_id: str, record: dict) -> dict:
    rows = _event_rows(workspace, job_id)
    current = str(record.get("current_event_id") or "")
    return {
        "status": str(record.get("status") or ""),
        "current_event_id": current,
        "phase_label": human_phase(current),
        "completed_events": len(rows),
    }


def _register_work_outputs(workspace: Path, job_id: str) -> int:
    """Register deliverables produced by the job's flow (idempotent)."""
    root = workspace / "state" / "event_runtime" / "work" / job_id
    if not root.exists():
        return 0
    try:
        from partner.index.artifact_repository import init as _init_artifacts
        repo = _init_artifacts(workspace)
    except Exception:  # noqa: BLE001
        logger.exception("cannot open artifact repository for %s", job_id)
        return 0
    registered = 0
    for path in sorted(root.rglob("*")):
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        if any(part.startswith(".") for part in path.parts):
            continue
        kind = WORK_OUTPUT_KINDS.get(path.suffix.lower())
        if not kind:
            continue
        if path.name in _WORK_SYSTEM_NAMES or path.name.startswith(_WORK_SYSTEM_PREFIXES):
            continue
        flow_id = path.parent.name if path.parent.name.startswith("flow_") else ""
        try:
            artifact_id = repo.register_if_new(
                path=str(path), kind=kind, purpose="work_output",
                job_id=job_id, flow_id=flow_id,
            )
        except Exception:  # noqa: BLE001
            logger.exception("cannot register artifact %s", path)
            continue
        if artifact_id:
            registered += 1
    # A workspace task may legitimately write outside the Job work dir (the
    # current project tree).  Register exactly the files the execute node
    # declared as verified artifacts, never a full workspace scan.
    try:
        record = _record(workspace, job_id)
        flow_id = str((record or {}).get("flow_id") or "")
        if flow_id:
            from partner.event_fabric import EventFlowStore

            flow = EventFlowStore(workspace).load(flow_id)
            outputs = (flow.node_outputs or {}) if flow is not None else {}
            execute_sem = ((outputs.get("execute") or {}).get("semantic_output") or {})
            checks = execute_sem.get("artifact_checks") if isinstance(execute_sem, dict) else []
            if not checks and isinstance(execute_sem, dict):
                checks = execute_sem.get("all_artifact_checks") or []
            if not checks and isinstance(execute_sem, dict):
                checks = [{"path": str(path), "valid": True}
                          for path in (execute_sem.get("declared_artifacts") or [])]
            for check in checks if isinstance(checks, list) else []:
                if not isinstance(check, dict) or not check.get("valid"):
                    continue
                path = str(check.get("path") or "")
                if not path or not Path(path).is_file():
                    continue
                ext = Path(path).suffix.lower()
                kind = WORK_OUTPUT_KINDS.get(ext)
                if not kind:
                    if ext in {".py", ".js", ".ts", ".sh"}:
                        kind = "source_file"
                    elif ext in {".docx", ".xlsx", ".pptx"}:
                        kind = "document"
                    else:
                        continue
                artifact_id = repo.register_if_new(
                    path=path, kind=kind, purpose="work_output",
                    job_id=job_id, flow_id=flow_id,
                )
                if artifact_id:
                    registered += 1
    except Exception:  # noqa: BLE001 - artifact registration is additive
        logger.exception("turn: flow artifact registration failed for %s", job_id)
    return registered


def _split_reply_sections(text: str) -> dict:
    """Split the composed reply into primary answer, findings and source links."""

    body = str(text or "")
    headings = ("## 来源", "## 要点", "## 产物")
    positions = []
    for heading in headings:
        index = body.find(heading)
        if index >= 0:
            positions.append((index, heading))
    if not positions:
        return {"answer": body.strip(), "findings": "", "source_text": ""}
    positions.sort()
    first = positions[0][0]
    answer = body[:first].strip()
    sections = {}
    for order, (start, heading) in enumerate(positions):
        end = positions[order + 1][0] if order + 1 < len(positions) else len(body)
        sections[heading] = body[start + len(heading):end].strip()
    return {"answer": answer, "findings": sections.get("## 要点", ""),
            "source_text": sections.get("## 来源", "")}


def _load_flow(workspace: Path, record: dict):
    flow_id = str(record.get("flow_id") or "")
    if not flow_id:
        return None
    try:
        from partner.event_fabric import EventFlowStore

        return EventFlowStore(workspace).load(flow_id)
    except Exception:  # noqa: BLE001 - presentation is best-effort
        return None


def _flow_sources_from_flow(flow) -> list[dict]:
    if flow is None:
        return []
    rows = (((flow.node_outputs or {}).get("source_retrieve") or {})
            .get("semantic_output") or {}).get("sources") or []
    out = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("url"):
            continue
        url = str(row.get("url"))
        title = str(row.get("title") or row.get("label") or "")
        if not title:
            try:
                from urllib.parse import urlparse

                host = urlparse(url).netloc.replace("www.", "")
                title = host or url
            except Exception:  # noqa: BLE001
                title = url
        out.append({"url": url, "title": title,
                    "snippet": str(row.get("snippet") or "")[:1000],
                    "published": str(row.get("published") or "")})
    return out


def _work_presentation(workspace: Path, record: dict, summary: str,
                       artifacts: list[dict]) -> dict:
    sections = _split_reply_sections(summary)
    flow = _load_flow(workspace, record)
    sources = _flow_sources_from_flow(flow)
    if not sources and sections.get("source_text"):
        for match in re.finditer(r"\[([^\]]+)\]\((https?://[^)]+)\)", sections["source_text"]):
            sources.append({"url": match.group(2), "title": match.group(1),
                            "snippet": "", "published": ""})
    verify_sem = {}
    reflect_sem = {}
    round_plan_sem = {}
    try:
        outputs = (flow.node_outputs or {}) if flow is not None else {}
        verify_sem = dict((outputs.get("verify") or {}).get("semantic_output") or {})
        reflect_sem = dict((outputs.get("reflect") or {}).get("semantic_output") or {})
        round_plan_sem = dict((outputs.get("round_plan") or {}).get("semantic_output") or {})
    except Exception:  # noqa: BLE001
        pass
    events = _event_rows(workspace, str(record.get("job_id") or ""))
    failed_steps = sum(1 for row in events
                       if str(row.get("status") or "").lower() in {"failed", "error"})
    verified = bool(verify_sem.get("verified")
                    or verify_sem.get("scientific_claim_supported")
                    or verify_sem.get("business_delta"))
    next_question = str(reflect_sem.get("next_question") or "").strip()
    original = str(record.get("request") or "")
    context_blocks = []
    if original:
        context_blocks.append({"type": "intent", "title": "用户目标",
                               "text": original[:1600]})
    scope_goal = str(round_plan_sem.get("goal") or "").strip()
    if scope_goal:
        context_blocks.append({"type": "scope", "title": "本轮范围",
                               "text": scope_goal[:1200]})
    if sources:
        context_blocks.append({"type": "evidence", "title": "证据来源",
                               "text": "\n".join(
                                   f"- {row.get('title') or row.get('url')}"
                                   for row in sources[:12])})
    if verify_sem:
        context_blocks.append({"type": "decision", "title": "核验结论",
                               "text": "已验证" if verified else "未通过可核验验收"})
    if next_question:
        context_blocks.append({"type": "next", "title": "下一步",
                               "text": next_question[:1200]})
    verify_evidence = verify_sem.get("evidence") if isinstance(verify_sem.get("evidence"), list) else []
    verified_paths = {str(row.get("path") or "") for row in verify_evidence if isinstance(row, dict)}
    for artifact in artifacts:
        path = str(artifact.get("path") or "")
        artifact["verified"] = bool(path and (path in verified_paths or verified))
        artifact["source_stage"] = "执行与核验"
    return {"answer": sections.get("answer") or str(summary or ""),
            "findings": sections.get("findings") or "",
            "sources": sources,
            "artifacts": artifacts,
            "execution": {"sources": len(sources), "artifacts": len(artifacts),
                          "events": len(events), "failed_steps": failed_steps,
                          "verified": verified},
            "context_blocks": context_blocks}


def _flow_entry_reply(workspace: Path, record: dict) -> tuple[str, dict, str]:
    """Read the deterministic answer/CUA trace from a direct/CUA entry flow.

    The flow state is authoritative until the worker materializes metadata;
    this fallback removes any race between terminal job status and bubble
    finalization.
    """

    flow_type = str(record.get("flow_type") or "")
    if flow_type not in {"direct_answer", "computer_use"}:
        return "", {}, flow_type
    flow = _load_flow(workspace, record)
    if flow is None:
        return "", {}, flow_type
    outputs = dict(flow.node_outputs or {})
    reply = ""
    cua: dict = {}
    for key in ("compose", "answer", "computer_use", "verify"):
        row = outputs.get(key)
        if not isinstance(row, dict):
            continue
        for field in ("message", "answer", "text"):
            value = str(row.get(field) or "").strip()
            if value:
                reply = value
                break
        if not reply:
            nested = row.get("semantic_output") if isinstance(row.get("semantic_output"), dict) else {}
            for field in ("message", "answer", "text"):
                value = str(nested.get(field) or "").strip()
                if value:
                    reply = value
                    break
        if isinstance(row.get("cua"), dict) and row["cua"].get("actions") is not None:
            cua = dict(row["cua"])
        if reply:
            if not cua and isinstance(row.get("actions"), list):
                cua = {"session_id": str(row.get("session_id") or ""), "actions": row["actions"]}
            break
    return reply, cua, flow_type


def work_result(workspace: Path, job_id: str) -> dict:
    """Summary + artifacts for one work job (used by the bubble and the API)."""
    from partner.routing import request_is_read_only
    record = _record(workspace, job_id)
    status = str(record.get("status") or "")
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    reply = str(metadata.get("turn_reply") or "").strip()
    flow_reply, flow_cua, flow_type = _flow_entry_reply(workspace, record)
    if not reply and flow_reply:
        reply = flow_reply
    cua = metadata.get("cua") if isinstance(metadata.get("cua"), dict) else flow_cua
    kind = "direct_answer" if reply else "work"
    if status in TERMINAL_STATUSES and not reply:
        _register_work_outputs(workspace, job_id)
    rows = [] if reply else _artifact_rows(workspace, job_id)
    artifacts = _bubble_artifacts(rows, str(record.get("request") or ""))
    from partner.web import job_views
    summary = reply or job_views._delivery_text(workspace, job_id) or ""
    if not summary:
        summary = _summary_from_artifacts(workspace, rows)
    if not summary and record:
        try:
            summary = job_views.job_assistant_text(workspace, record) or ""
        except Exception:  # noqa: BLE001
            summary = ""
    summary = _dedupe_contract_lines(summary)
    presentation = _work_presentation(workspace, record, summary, artifacts)
    return {
        "job_id": job_id,
        "kind": kind,
        "reply": reply,
        "presentation": presentation,
        "status": status,
        "title": str(record.get("title") or ""),
        "request": str(record.get("request") or ""),
        "error": str(record.get("error") or ""),
        "current_event_id": str(record.get("current_event_id") or ""),
        "elapsed_seconds": round(_elapsed_seconds(record), 1),
        "summary": str(summary or ""),
        "artifacts": artifacts,
        "flow_type": flow_type or str(record.get("flow_type") or ""),
        "route": str(record.get("route") or ""),
        "cua": cua or {},
        "protocol_version": int(((record.get("intent_contract") or {}).get("protocol_version") or 0)),
        "read_only": request_is_read_only(str(record.get("request") or "")),
    }


_OUTPUT_DECLARATION = re.compile(
    r"【产出】|【业务产物】|已生成(?:数据)?文件|已创建|写入.{0,12}(?:JSON|json|文件|报告)|"
    r"生成.{0,8}(?:报告|文件)|产物：")


def _body_declares_output(body: str) -> bool:
    """Whether the body already tells the user which output/file was produced."""

    return bool(_OUTPUT_DECLARATION.search(str(body or "")))


def compose_work_text(result: dict) -> str:
    """Render the assistant bubble text for a finished work job."""
    if str(result.get("kind") or "") == "direct_answer":
        text = str(result.get("reply") or result.get("summary") or "").strip()
        return text or "抱歉，这一轮没有生成可用的回答。"
    status = str(result.get("status") or "")
    elapsed = _format_elapsed(float(result.get("elapsed_seconds") or 0.0))
    if status == "completed":
        header = f"工作已完成（用时 {elapsed}）"
    elif status in {"failed", "blocked"}:
        header = f"工作失败（用时 {elapsed}）"
    elif status == "cancelled":
        header = f"工作已取消（用时 {elapsed}）"
    else:
        header = f"工作正在执行（当前事件：{result.get('current_event_id') or '—'}）"
    body = str(result.get("summary") or "").strip()
    if status in {"failed", "blocked"} and not body:
        body = str(result.get("error") or "任务没有给出可用的结果。").strip()
    lines = [header]
    if body:
        lines.append("")
        lines.append(body)
    artifacts = result.get("artifacts") or []
    if artifacts:
        lines.append("")
        lines.append("产物：")
        for row in artifacts[:12]:
            name = row.get("name") or row.get("path") or "产物"
            url = row.get("download_url") or ""
            if url:
                lines.append(f"- [{name}]({url})")
            else:
                lines.append(f"- {name}")
    elif status == "completed" and not _body_declares_output(body) and not result.get("read_only"):
        lines.append("")
        lines.append("本次运行没有登记产物。")
    return "\n".join(lines)


def _start_monitor(workspace: Path, conversation_id: str, message_id: str,
                   job_id: str) -> None:
    with _MONITORS_LOCK:
        if job_id in _MONITORS:
            return
        thread = threading.Thread(
            target=_monitor_job,
            args=(str(workspace), conversation_id, message_id, job_id),
            name=f"work-monitor-{job_id}",
            daemon=True,
        )
        _MONITORS[job_id] = thread
    thread.start()


def _monitor_job(workspace_str: str, conversation_id: str, message_id: str,
                 job_id: str) -> None:
    """Append progress steps to the bubble; never rewrite its text.

    Each finished run-log event becomes one step (deduplicated by ``event_id``,
    so a resumed monitor never duplicates history).  The only write of the
    bubble ``text`` happens once, in ``finalize_work_message``.
    """
    from partner.web import chat as chat_store

    workspace = Path(workspace_str)
    deadline = time.time() + MONITOR_MAX_SECONDS
    seen_events: set[str] = set()
    last_signature: tuple | None = None
    try:
        while True:
            record = _record(workspace, job_id)
            status = str(record.get("status") or "")
            rows = _event_rows(workspace, job_id)
            for row in rows:
                event_id = str(row.get("event_id") or "")
                if not event_id or event_id in seen_events:
                    continue
                seen_events.add(event_id)
                # (2026-12-09) a failed Event used to be appended as an "ok" step,
                # so a degraded message_critic looked like success in the trace.
                _step_status = ("failed"
                                if str(row.get("status") or "").lower() in {"failed", "error"}
                                else "ok")
                _append_work_step(
                    workspace, conversation_id, message_id,
                    _event_label(str(row.get("event_type") or "")),
                    "该阶段执行失败，详情保留在运行记录" if _step_status == "failed" else "",
                    status=_step_status, event_id=event_id,
                    raw_detail=str(row.get("event_type") or ""),
                )
            elapsed = _elapsed_seconds(record) if record else 0.0
            signature = (status, str(record.get("current_event_id") or ""),
                         len(rows), round(elapsed, 1))
            if signature != last_signature:
                last_signature = signature
                chat_store.update_work_progress(
                    workspace=workspace, conversation_id=conversation_id,
                    message_id=message_id,
                    progress=_job_progress(workspace, job_id, record),
                    elapsed_seconds=elapsed,
                )
            if status in TERMINAL_STATUSES:
                finalize_work_message(workspace, conversation_id, message_id)
                return
            if time.time() >= deadline:
                logger.warning("turn: monitor deadline reached for %s", job_id)
                return
            time.sleep(MONITOR_POLL_SECONDS)
    except Exception:  # noqa: BLE001 - monitor must never kill the web process
        logger.exception("turn: work monitor failed for %s", job_id)
    finally:
        with _MONITORS_LOCK:
            _MONITORS.pop(job_id, None)


def _append_cua_action_steps(workspace: Path, conversation_id: str, message_id: str,
                             cua: dict) -> None:
    """Project completed CUA actions into the bubble trace with kind=cua."""

    actions = cua.get("actions") if isinstance(cua, dict) else None
    if not isinstance(actions, list) or not actions:
        return
    from partner.web import chat as chat_store

    for action in actions:
        if not isinstance(action, dict):
            continue
        action_id = str(action.get("action_id") or "")
        status = str(action.get("status") or "")
        label = f"电脑操作 {action.get('app') or ''}/{action.get('action') or ''}".strip()
        detail = f"{action_id} {status}".strip()
        kwargs = dict(workspace=workspace, conversation_id=conversation_id,
                      message_id=message_id, label=label, detail=detail,
                      status=("ok" if status == "done" else
                              "failed" if status in {"failed", "denied", "expired", "timed_out", "disconnected"} else "ok"),
                      event_id=f"cua:{action_id}")
        try:
            chat_store.append_step(kind="cua", **kwargs)
        except TypeError:
            chat_store.append_step(**kwargs)


def finalize_work_message(workspace: Path, conversation_id: str,
                          message_id: str) -> dict | None:
    """Write the final bubble text + artifact links exactly once.

    Idempotent: a bubble that already carries ``extra.finalized`` (or is
    already done/error) is left untouched, which makes monitor threads,
    ``GET /api/chat`` lazy finalisation and startup recovery safe to overlap.
    """
    from partner.web import chat as chat_store

    message = chat_store.find_message(workspace, conversation_id, message_id)
    if not message:
        return None
    extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
    if extra.get("finalized") or message.get("status") in {"done", "error"}:
        return None
    job_id = str(extra.get("job_id") or "").strip()
    if not job_id:
        return None
    result = work_result(workspace, job_id)
    status = str(result.get("status") or "")
    if status not in TERMINAL_STATUSES:
        return None
    done_status = "done" if status == "completed" else "error"
    is_chat = str(result.get("kind") or "") == "direct_answer"
    text = compose_work_text(result)
    elapsed = result.get("elapsed_seconds")
    rows = _event_rows(workspace, job_id)
    # Ensure run-log nodes are projected as steps even when lazy finalization
    # (/api/chat) wins the race against the monitor thread.  event_id makes this
    # idempotent with the monitor's own step appends.
    for row in rows:
        event_id = str(row.get("event_id") or "")
        if not event_id:
            continue
        _step_status = ("failed"
                        if str(row.get("status") or "").lower() in {"failed", "error"}
                        else "ok")
        _append_work_step(
            workspace, conversation_id, message_id,
            _event_label(str(row.get("event_type") or "")),
            "该阶段执行失败，详情保留在运行记录" if _step_status == "failed" else "",
            status=_step_status, event_id=event_id,
            raw_detail=str(row.get("event_type") or ""),
        )
    updated = chat_store.update_message(
        workspace=workspace, conversation_id=conversation_id,
        message_id=message_id, text=text, status=done_status,
        extra={
            "kind": "chat" if is_chat else "work", "job_id": job_id,
            "flow_type": str(result.get("flow_type") or ""),
            "route": str(extra.get("route") or result.get("route") or result.get("flow_type") or ""),
            "protocol_version": int(result.get("protocol_version") or 0),
            "model": str(extra.get("model") or ""),
            "elapsed_seconds": elapsed,
            "artifacts": [] if is_chat else (result.get("artifacts") or []),
            "presentation": {} if is_chat else (result.get("presentation") or {}),
            "cua": (result.get("cua") or {}) if (result.get("cua") or "") else {},
            "progress": {"status": status, "current_event_id": "",
                         "completed_events": len(rows)},
            "finalized": True,
        },
    )
    # P2（2026-12-16）协议自进化 v2：气泡终态的兜底候选检测（后台 monitor / 懒终结
    # 线程，绝不阻塞用户请求）。verify 钩子已命中的同一 turn 会直接跳过；没有
    # delivery.verify 的旧 Flow（research_explain / project_cycle 等）在这里补上。
    if status == "completed":
        try:
            from partner.events.review import review_after_finalize

            review_after_finalize(
                workspace, user_msg=str(result.get("request") or ""),
                reply=str(result.get("summary") or text or ""),
                artifacts=result.get("artifacts") or [],
                conversation_id=conversation_id, message_id=message_id,
                job_id=job_id,
                recent_messages=_recent_messages(workspace, conversation_id),
            )
        except Exception:  # noqa: BLE001 - candidate detection never affects finalization
            logger.debug("review candidate fallback skipped during finalize", exc_info=True)
    if result.get("cua"):
        _append_cua_action_steps(workspace, conversation_id, message_id,
                                 result.get("cua") or {})
    if is_chat:
        return updated
    error = str(result.get("error") or "")
    if status == "completed":
        label, detail, step_status = "完成", f"工作已完成（用时 {_format_elapsed(float(elapsed or 0.0))}）", "ok"
    elif status == "cancelled":
        label, detail, step_status = "已取消", error or "工作已取消", "error"
    elif "interrupted" in error.lower():
        label, detail, step_status = "执行已中断", error or "执行已中断", "error"
    else:
        label, detail, step_status = "失败", error or "工作失败", "error"
    _append_work_step(workspace, conversation_id, message_id, label, detail,
                      status=step_status)
    return updated


def finalize_running_work(workspace: Path, conversation: dict) -> bool:
    """Lazily finalize bubbles whose job already reached a terminal state.

    Covers the web-restart case where the in-process monitor thread died.
    """
    from partner.web import chat as chat_store
    changed = False
    for message in conversation.get("messages") or []:
        if message.get("role") != "assistant":
            continue
        extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
        job_id = str(extra.get("job_id") or "").strip()
        if not job_id or message.get("status") not in {"running", "thinking"}:
            continue
        if finalize_work_message(workspace, str(conversation.get("conversation_id")),
                                 str(message.get("message_id") or "")):
            changed = True
    return changed


def recover_interrupted_turns(workspace: Path) -> dict:
    """Reconcile work bubbles after a (re)start of the web process.

    * terminal job -> append the missing result (text + final step), appending
      only, never rewriting existing history;
    * still-running job with a live record -> resume the step monitor;
    * job record gone -> mark the bubble as an error instead of leaving a
      bubble that looks stuck forever.
    """
    from partner.web import chat as chat_store

    stats = {"scanned": 0, "finalized": 0, "interrupted": 0, "resumed": 0}
    try:
        paths = sorted(chat_store.conversations_root(workspace).glob("conv_*.json"))
    except OSError:
        return stats
    for path in paths:
        stats["scanned"] += 1
        conversation = chat_store.get_conversation(workspace, path.stem)
        if not conversation:
            continue
        conversation_id = str(conversation.get("conversation_id") or path.stem)
        for message in conversation.get("messages") or []:
            if message.get("role") != "assistant":
                continue
            extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
            job_id = str(extra.get("job_id") or "").strip()
            if not job_id or message.get("status") not in {"running", "thinking"}:
                continue
            message_id = str(message.get("message_id") or "")
            try:
                record = _record(workspace, job_id)
            except Exception:  # noqa: BLE001 - one bad record must not abort recovery
                record = {}
            status = str((record or {}).get("status") or "")
            if not record:
                _append_work_step(workspace, conversation_id, message_id, "失败",
                                  "任务记录丢失，无法恢复", status="error")
                chat_store.update_message(
                    workspace=workspace, conversation_id=conversation_id,
                    message_id=message_id,
                    text="任务记录已丢失（服务重启后无法恢复）。",
                    status="error",
                    extra={"kind": "work", "job_id": job_id, "finalized": True},
                )
                stats["interrupted"] += 1
                continue
            if status in TERMINAL_STATUSES:
                if finalize_work_message(workspace, conversation_id, message_id):
                    stats["finalized"] += 1
                    if status in {"failed", "blocked", "cancelled"}:
                        stats["interrupted"] += 1
                continue
            _start_monitor(workspace, conversation_id, message_id, job_id)
            stats["resumed"] += 1
    return stats


def _recent_messages(workspace: Path, conversation_id: str,
                     limit: int = 10) -> list[dict]:
    """Recent conversation turns handed to the one-call entry decision."""
    from partner.web import chat as chat_store

    conversation = chat_store.get_conversation(workspace, conversation_id) or {}
    rows: list[dict] = []
    for message in (conversation.get("messages") or [])[-40:]:
        if message.get("role") not in {"user", "assistant"}:
            continue
        text = str(message.get("text") or "").strip()
        if not text:
            continue
        rows.append({"role": message.get("role"), "text": text[:1500]})
    return rows[-limit:]


def save_uploaded_files(workspace: Path, conversation_id: str, files: list[Any]) -> list[dict[str, Any]]:
    """Persist browser uploads under the workspace; return attachment refs."""

    conversation_id = str(conversation_id or "turn")
    target = Path(workspace).expanduser() / UPLOAD_REL / conversation_id
    target.mkdir(parents=True, exist_ok=True)
    attachments: list[dict[str, Any]] = []
    total = 0
    for storage in list(files or [])[:MAX_UPLOAD_FILES]:
        filename = str(getattr(storage, "filename", "") or "file")
        safe = re.sub(r"[^\w.\-()（） \u4e00-\u9fff]", "_", Path(filename).name)[:120]
        if not safe or safe in {".", ".."}:
            safe = "file"
        data = storage.read()
        size = len(data or b"")
        total += size
        if size > MAX_UPLOAD_BYTES or total > MAX_UPLOAD_TOTAL_BYTES:
            raise ValueError("附件过大（单文件 25MB / 总 60MB 上限）")
        path = target / f"{uuid.uuid4().hex[:10]}_{safe}"
        path.write_bytes(data)
        attachments.append({"path": str(path), "name": safe, "size": size,
                            "content_type": str(getattr(storage, "mimetype", "") or "")})
    return attachments


_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")


def _record_user_attachments(workspace: Path, conversation_id: str,
                             message_id: str, attachments: list[dict[str, Any]]) -> None:
    """Expose uploaded files on the user bubble so images render inline."""
    if not message_id or not attachments:
        return
    from partner.web import chat as chat_store

    rows: list[dict[str, Any]] = []
    for row in attachments:
        if not isinstance(row, dict):
            continue
        name = Path(str(row.get("path") or "")).name
        if not name:
            continue
        content_type = str(row.get("content_type") or "")
        lower = name.lower()
        rows.append({
            "name": str(row.get("name") or name),
            "size": int(row.get("size") or 0),
            "content_type": content_type,
            "is_image": content_type.startswith("image/") or lower.endswith(_IMAGE_EXTS),
            "url": f"/api/chat/{conversation_id}/uploads/{name}",
        })
    if not rows:
        return
    try:
        chat_store.update_message(workspace=workspace, conversation_id=conversation_id,
                                  message_id=message_id, extra={"attachments": rows})
    except Exception:  # noqa: BLE001 - bubble attachment metadata is best-effort
        logger.exception("turn: cannot record user attachments")


def requested_round_budget(text: str) -> int | None:
    """Parse an explicit multi-round request ("至少迭代3轮", "连续跑2轮")."""

    value = str(text or "")
    patterns = (
        r"(?:至少|连续|迭代|重复|做|跑)[^0-9]{0,8}([2-9]|1[0-9])\s*轮",
        r"([2-9]|1[0-9])\s*轮(?:以上|迭代|连续)",
    )
    for pattern in patterns:
        match = re.search(pattern, value)
        if match:
            return int(match.group(1))
    return None


def start_work(workspace: Path, conversation_id: str, message_id: str,
               user_text: str, model: str = "", provider: str = "",
               attachments: list[dict[str, Any]] | None = None,
               entry_route: str = "", cua_approval_mode: str = "manual") -> str:
    """Create the single entry job for one user turn.

    Every message becomes a Job.  The executor's one-call entry decision either
    answers directly (job completes with ``metadata.turn_reply``) or reuses the
    plan for the bounded project flow, so this function never calls a model.
    """
    from partner.application.orchestrator import orchestrate_submit
    from partner.web import chat as chat_store
    from partner.web.api import _intent_contract_for_mode

    text = str(user_text or "").strip()
    if not text:
        raise ValueError("message is required")
    approval_mode = str(cua_approval_mode or "manual").strip().lower()
    if approval_mode not in {"manual", "auto"}:
        raise ValueError("cua_approval_mode must be 'manual' or 'auto'")
    workspace = Path(workspace)
    mode = "project_iteration"
    contract = dict(_intent_contract_for_mode(mode, text) or {})
    contract["entry"] = "turn"
    contract["cua_approval_mode"] = approval_mode
    try:
        from partner.protocol.rules import protocol_version as _protocol_version
        from partner.protocol.rules import rules_dir as _rules_dir

        contract["protocol_version"] = int(_protocol_version(_rules_dir(workspace)))
    except Exception:  # noqa: BLE001 - protocol version is optional metadata
        pass
    contract["entry_provider"] = str(provider or "")
    contract["entry_model"] = str(model or "")
    contract["recent_messages"] = _recent_messages(workspace, conversation_id)
    # Deterministic entry flow routes.  Every message still becomes one Job;
    # CUA / self-change simply pre-register which real flow runs (and for the
    # guard the deterministic notice reply, reusing the same direct_answer flow).
    from partner.cua.intent import detect_cua_request

    self_change = (entry_route == "self_evolution_guard"
                   or (not entry_route and is_partner_self_change_request(text)))
    cua_request = (entry_route == "computer_use"
                   or (not entry_route and not self_change and detect_cua_request(text)))
    entry_flow = ""
    if not attachments:
        if cua_request:
            entry_flow = "computer_use"
        elif self_change:
            entry_flow = "direct_answer"
    if entry_flow:
        contract["entry_flow"] = entry_flow
        contract["profile"] = "quick"
        contract.setdefault("execution_constraints", {})["evolution_cycle"] = False
        if self_change:
            contract["entry_route"] = "self_evolution_guard"
            contract["entry_done"] = True
            contract["entry_reply"] = (
                "这是对 Partner 自身的自进化请求。聊天任务不会直接修改生产代码；"
                "已交给自进化观察器/队列处理，请在“进化”面板查看排队、验证与上线结果。"
            )
            try:
                _handoff_self_evolution(
                    workspace, str(conversation_id), str(message_id), text)
            except Exception:  # noqa: BLE001 - handoff failure must not lose the turn
                logger.exception("self-evolution handoff failed for %s", conversation_id)
        else:
            contract["entry_route"] = "computer_use"
            try:
                from partner.web import chat_loop as _chat_loop

                _session, _conv = _chat_loop.ensure_session(workspace, str(conversation_id))
                contract["web_session_id"] = _session.session_id
            except Exception:  # noqa: BLE001 - session pre-creation is best-effort
                logger.exception("computer_use session pre-creation failed")
        contract["route"] = "project_iteration"
        contract["dispatch_target"] = "computer_use" if cua_request else "project_iteration"
    # Deterministic pre-classification only: the executor's entry decision is
    # still the single model call.  A quick classification selects the short
    # action flow at submit time, which the decision then confirms or overrides
    # (rule-strong local actions win over a chat classification).
    from partner.routing import classify_request, local_evidence_research
    _rule = classify_request(text, recent_messages=contract["recent_messages"])
    if _rule.mode == "project_iteration":
        contract["profile"] = _rule.profile or "deep"
        contract["research_intent"] = bool(_rule.research_intent)
    constraints = dict(contract.get("execution_constraints") or {})
    requested_rounds = requested_round_budget(text)
    if requested_rounds:
        constraints["max_rounds"] = requested_rounds
    if contract.get("profile"):
        constraints.setdefault("profile", contract["profile"])
    # Research over evidence already in the workspace is a bounded brief, not a
    # project-iteration round: it must not enter settlement/evolution/promotion.
    # External research (URLs/arXiv/latest/web) keeps the project flow for now.
    if _rule.mode == "project_iteration" and local_evidence_research(text, workspace):
        contract["workstream_type"] = "research_brief"
        constraints["evolution_cycle"] = False
    contract["execution_constraints"] = constraints
    contract["web_conversation_id"] = str(conversation_id)
    contract["web_message_id"] = str(message_id)
    if attachments:
        try:
            from partner.runtime.worker_iteration import _attachment_excerpt

            excerpts = []
            for row in attachments[:2]:
                path = row.get("path") if isinstance(row, dict) else row
                excerpt = _attachment_excerpt(path, max_chars=3000)
                if excerpt:
                    excerpts.append(excerpt)
            if excerpts:
                contract["attachment_excerpt"] = "\n\n".join(excerpts)
        except Exception:  # noqa: BLE001 - attachment context is optional
            pass
    subject = LOCAL_SUBJECT
    try:
        from partner.evolution.preference_runtime import (apply_preferences_to_contract,
                                                           effective_preferences)

        _prefs = effective_preferences(workspace, user_scope=str(subject.get("subject_id") or ""))
        contract = apply_preferences_to_contract(contract, _prefs)
    except Exception:  # noqa: BLE001 - preferences are optional personalization
        pass
    result = orchestrate_submit(
        workspace_root=str(workspace),
        text=text,
        channel="web",
        sender_id=f"web:{subject['subject_id']}:01",
        sender_name=str(subject.get("display_name") or "WebUser"),
        persona_hint="01",
        project_id="",
        mode=mode,
        scope="",
        execution_constraints=constraints,
        attachments=attachments or None,
        # No automatic report/PDF delivery: the bubble shows the artifacts the
        # work flow itself produced.  Callers may still request a policy.
        report_policy="none",
        request_id="turn_" + uuid.uuid4().hex[:16],
        subject_allowed_instances=subject.get("allowed_instances") or [],
        subject_id=str(subject.get("subject_id") or ""),
        attachments_signature=attachments or None,
        intent_contract=contract,
    )
    job_id = str(getattr(result, "job_id", "") or "")
    if not job_id:
        raise RuntimeError("work submission did not return a job id")
    # The semantic entry decision runs in the executor.  Until it answers, use a
    # normal pending chat bubble for requests the rules do not confidently mark
    # as local work; explicit work requests keep the full work bubble.
    _entry_flow = str(contract.get("entry_flow") or "")
    _entry_route = str(contract.get("entry_route") or _entry_flow)
    if _entry_flow in {"direct_answer", "computer_use"} or (not attachments and _rule.mode != "project_iteration"):
        chat_store.update_message(workspace=workspace, conversation_id=conversation_id,
                                  message_id=message_id, text="", status="running",
                                  extra={"kind": "chat", "job_id": job_id,
                                         "flow_type": _entry_flow, "route": _entry_route,
                                         "finalized": False})
        _start_monitor(workspace, conversation_id, message_id, job_id)
        return job_id
    catalog = model_catalog(workspace)
    chat_store.update_message(
        workspace=workspace, conversation_id=conversation_id,
        message_id=message_id,
        text="",
        status="running",
        extra={
            "kind": "work",
            "job_id": job_id,
            "flow_type": _entry_flow or str(getattr(_rule, "flow", "") or ""),
            "route": _entry_route or "work",
            "model": str(model or catalog.get("default") or ""),
            "elapsed_seconds": None,
            "steps": [],
            "artifacts": [],
            "progress": {"status": "queued", "current_event_id": "",
                         "completed_events": 0},
            "finalized": False,
        },
    )
    _append_work_step(workspace, conversation_id, message_id, "已收到消息",
                      f"附件 {len(attachments)} 个" if attachments else "")
    _append_work_step(workspace, conversation_id, message_id, "路由",
                      f"已进入统一入口（Job {job_id}）")
    _start_monitor(workspace, conversation_id, message_id, job_id)
    return job_id


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------
_PARTNER_CHANGE_TARGET = re.compile(
    r"(?:partner|工作台|前端|界面|气泡|框架|工具链|你自己|"
    r"WorkBubble|Chat\.tsx|rich\.tsx|styles\.css|生产代码|前端代码)", re.I)
_PARTNER_CHANGE_VERB = re.compile(
    r"(?:自进化|自我改进|自我进化|修改|改造|优化|重构|修复|调整|升级|更新|补齐|实现|改成|改一下|改掉)", re.I)


def is_partner_self_change_request(text: str) -> bool:
    """P0-3: a chat message asking Partner to change its own production code."""

    value = str(text or "").strip()
    if not value:
        return False
    try:
        from partner.evolution.feedback_observer import detect_self_evolution_request

        if detect_self_evolution_request(value):
            return True
    except Exception:  # noqa: BLE001 - detection must never break chat
        pass
    return bool(_PARTNER_CHANGE_TARGET.search(value) and _PARTNER_CHANGE_VERB.search(value))


def _handoff_self_evolution(workspace: Path, conversation_id: str, message_id: str,
                            text: str) -> None:
    """Hand a self-change request to the feedback observer/evolution queue."""

    try:
        from partner.evolution.feedback_observer import tick

        tick(workspace, docs_candidate=False, docs_validate=False)
    except Exception:  # noqa: BLE001 - chat must stay safe even if the queue fails
        logger.exception("self-evolution handoff failed for %s", conversation_id)


def register_turn_routes(app: Any) -> None:
    from partner.web import chat as chat_store
    from partner.web import chat_loop

    chat_store.set_work_starter(start_work)
    # Direct answers go through the AgentLoop + session log; chat.py keeps the
    # conversation storage and calls this answerer from the reply worker.
    chat_store.set_direct_answerer(chat_loop.answer_direct_turn)

    @app.get("/api/models")
    def models() -> Any:
        _subject()
        return jsonify(model_catalog(_workspace()))

    @app.post("/api/turn")
    def turn_post() -> Any:
        """One message in: auto-routed to a direct answer or a work job."""
        _subject()
        files = []
        if request.mimetype and request.mimetype.startswith("multipart/"):
            body = request.form.to_dict()
            files = request.files.getlist("files") or request.files.getlist("file")
        else:
            body = request.get_json(silent=True) or {}
        message = str(body.get("message") or "").strip()
        if not message and files:
            message = "请查看我上传的文件。"
        if not message:
            return jsonify({"error": "message is required"}), 400
        cua_approval_mode = str(body.get("cua_approval_mode") or "manual").strip().lower()
        if cua_approval_mode not in {"manual", "auto"}:
            return jsonify({"error": "cua_approval_mode must be 'manual' or 'auto'"}), 400
        conversation_id = str(body.get("conversation_id") or "").strip()
        model = str(body.get("model") or "").strip()
        workspace = _workspace()
        provider = path_for_model(workspace, model)
        if provider is None:
            catalog = model_catalog(workspace)
            return jsonify({"error": "unknown model", "model": model,
                            "models": catalog["models"]}), 400
        try:
            value = chat_store.post_pending_message(
                workspace=workspace, conversation_id=conversation_id, text=message,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except OSError as exc:
            logger.exception("turn: conversation storage failed")
            return jsonify({"error": f"conversation storage unavailable: {exc}"}), 503
        attachments: list[dict[str, Any]] = []
        # One entry: every message starts one Job and runs one real flow.
        # CUA / self-change are deterministic flow choices inside that Job;
        # turn.py never finishes a bubble or runs a side thread itself.
        from partner.cua.intent import detect_cua_request

        entry_route = ""
        if not files:
            if detect_cua_request(message):
                entry_route = "computer_use"
            elif is_partner_self_change_request(message):
                entry_route = "self_evolution_guard"
        try:
            if files:
                attachments = save_uploaded_files(
                    workspace, str(value["conversation_id"]), files)
                _record_user_attachments(
                    workspace, str(value["conversation_id"]),
                    str(value.get("user_message_id") or ""), attachments)
            job_id = start_work(
                workspace, str(value["conversation_id"]), str(value["message_id"]),
                message, model=model, provider=provider, attachments=attachments,
                entry_route=entry_route, cua_approval_mode=cua_approval_mode,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:  # noqa: BLE001 - surface submission failures as 503
            logger.exception("turn: job submission failed")
            return jsonify({"error": f"job submission failed: {exc}"}), 503
        try:
            _pv = int(((_record(workspace, job_id) or {}).get("intent_contract") or {}).get(
                "protocol_version", 0) or 0)
        except Exception:  # noqa: BLE001
            _pv = 0
        return jsonify({
            **value,
            "status": "queued",
            "job_id": job_id,
            "route": entry_route or "work",
            "protocol_version": _pv,
            "attachments": attachments,
            "model": model or model_catalog(workspace)["default"],
        })

    @app.get("/api/chat/<conversation_id>/events")
    def chat_events(conversation_id: str) -> Any:
        """Read-only session events behind one conversation (debug / future UI)."""
        _subject()
        try:
            payload = chat_loop.conversation_events(_workspace(), conversation_id)
        except LookupError:
            return jsonify({"error": "conversation not found"}), 404
        return jsonify(payload)

    @app.get("/api/chat/<conversation_id>/uploads/<path:name>")
    def chat_upload_file(conversation_id: str, name: str) -> Any:
        """Serve one uploaded file so bubbles can show images inline/download."""
        _subject()
        safe_conv = Path(str(conversation_id or "")).name
        safe_name = Path(str(name or "")).name
        base = (_workspace() / UPLOAD_REL / safe_conv).resolve()
        target = (base / safe_name).resolve()
        if not safe_conv or not safe_name or base not in target.parents or not target.is_file():
            abort(404)
        return send_file(str(target))

    @app.get("/api/work/<job_id>/result")
    def work_result_view(job_id: str) -> Any:
        _subject()
        record = _record(_workspace(), job_id)
        if not record:
            return jsonify({"error": "job not found"}), 404
        return jsonify(work_result(_workspace(), job_id))

    @app.post("/api/turn/finalize")
    def turn_finalize() -> Any:
        _subject()
        body = request.get_json(silent=True) or {}
        conversation_id = str(body.get("conversation_id") or "").strip()
        message_id = str(body.get("message_id") or "").strip()
        if not conversation_id or not message_id:
            return jsonify({"error": "conversation_id and message_id are required"}), 400
        message = finalize_work_message(_workspace(), conversation_id, message_id)
        if not message:
            return jsonify({"status": "pending"})
        payload = {"status": "finalized", "message": message}
        _pv = ((message.get("extra") or {}).get("protocol_version") if isinstance(message.get("extra"), dict) else None)
        if _pv is not None:
            payload["protocol_version"] = _pv
        try:
            from partner.web.bubble_view import project_bubble

            payload["bubble"] = project_bubble(message)
        except Exception:  # noqa: BLE001 - projection is optional; message stays authoritative
            pass
        return jsonify(payload)


__all__ = [
    "register_turn_routes", "model_catalog", "path_for_model", "work_result",
    "compose_work_text", "start_work", "finalize_work_message",
    "finalize_running_work", "recover_interrupted_turns", "append_step",
    "TERMINAL_STATUSES", "WORK_STEP_LIMIT", "WORK_TEXT_LIMIT",
]
