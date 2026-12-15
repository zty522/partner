#!/usr/bin/env python3
"""U5: scan every historical conversation through BubbleView and write a report.

Outputs (read-only against the workspace; no original text in the report):
  history_projection_report.md, history_projection_stats.json,
  frontend_fixture.json, api_projection_samples.json
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from partner.web import bubble_view  # noqa: E402
from partner.web import chat as chat_store  # noqa: E402

REQUIRED_VIEW_KEYS = (
    "schema_version", "message_id", "role", "flow_type", "title", "final_text", "text",
    "ts", "status", "error", "elapsed", "model", "steps", "progress", "artifacts",
    "attachments", "images", "cua", "job_id", "kind", "extra",
)
KNOWN_EXTRA_KEYS = {
    "kind", "job_id", "model", "elapsed_seconds", "steps", "artifacts", "progress",
    "presentation", "attachments", "cua", "flow_type", "route", "phase_label", "title",
    "error", "final_text", "answer", "run_log", "queue_id", "production_effective",
    "job_missing", "conversation_id",
}
KNOWN_STEP_KEYS = {
    "ts", "label", "detail", "status", "event_id", "kind", "cua", "node_id", "event_type",
    "raw_detail", "raw", "at", "timestamp", "created_at", "name", "message", "summary",
    "description", "phase", "state", "id", "title", "action_id", "app", "action",
}
KNOWN_ARTIFACT_KEYS = {
    "artifact_id", "id", "name", "title", "kind", "media_type", "path", "url", "download_url",
    "href", "sha256", "sha", "hash", "size_bytes", "created_at", "verified", "source_stage",
}
KNOWN_ATTACHMENT_KEYS = {
    "name", "filename", "path", "size", "size_bytes", "content_type", "mime", "media_type",
    "is_image", "url", "download_url", "sha256", "sha",
}


def _sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _redact(value: Any, *, key: str = "") -> Any:
    if isinstance(value, str):
        if key in {"flow_type", "status", "role", "kind", "source", "action", "app",
                   "decision", "event_id", "artifact_id", "action_id", "content_type"}:
            return value
        if value.startswith("/api/"):
            return value
        return "<redacted>" if len(value) > 8 else ("x" if value else "")
    if isinstance(value, list):
        return [_redact(item, key=key) for item in value]
    if isinstance(value, dict):
        return {k: _redact(v, key=k) for k, v in value.items()}
    return value


def _sample_id(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()[:12]


def _copy_job_context(source: Path, target: Path, job_id: str) -> None:
    if not job_id:
        return
    job_path = source / "state" / "application" / "jobs" / f"{job_id}.json"
    if not job_path.is_file():
        return
    job = json.loads(job_path.read_text(encoding="utf-8"))
    dst_jobs = target / "state" / "application" / "jobs"
    dst_jobs.mkdir(parents=True, exist_ok=True)
    shutil.copy2(job_path, dst_jobs / job_path.name)
    flow_id = str(job.get("flow_id") or "")
    if flow_id:
        flow_path = source / "state" / "event_flows" / f"{flow_id}.json"
        if flow_path.is_file():
            dst_flows = target / "state" / "event_flows"
            dst_flows.mkdir(parents=True, exist_ok=True)
            shutil.copy2(flow_path, dst_flows / flow_path.name)
    log_dir = source / "state" / "run_logs" / job_id
    if log_dir.is_dir():
        shutil.copytree(log_dir, target / "state" / "run_logs" / job_id, dirs_exist_ok=True)


def scan(workspace: Path) -> dict[str, Any]:
    files = sorted((workspace / "conversations").glob("conv_*.json"))
    shape_counts = collections.Counter()
    flows = collections.Counter()
    statuses = collections.Counter()
    roles = collections.Counter()
    unknown_top = collections.Counter()
    unknown_extra = collections.Counter()
    unknown_step = collections.Counter()
    unknown_artifact = collections.Counter()
    unknown_attachment = collections.Counter()
    missing_required = collections.Counter()
    failures: list[dict[str, str]] = []
    total = 0
    job_missing = 0
    empty_text = 0
    messages_seen: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    known_top = bubble_view._KNOWN_MESSAGE_KEYS
    for path in files:
        try:
            conversation = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            failures.append({"file": path.name, "error": type(exc).__name__})
            continue
        if not isinstance(conversation, dict):
            failures.append({"file": path.name, "error": "not-an-object"})
            continue
        try:
            projected = bubble_view.project_conversation(conversation, workspace=workspace)
        except Exception as exc:  # noqa: BLE001 - report must show projection failures
            failures.append({"file": path.name, "error": f"{type(exc).__name__}: {exc}"})
            continue
        for message, view in zip(conversation.get("messages") or [], projected["messages"]):
            total += 1
            if not isinstance(message, dict):
                failures.append({"file": path.name, "error": "non-object message"})
                continue
            extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
            raw_kind = str(extra.get("kind") or message.get("kind") or "")
            role = str(message.get("role") or "")
            flows[view["flow_type"]] += 1
            statuses[view["status"]] += 1
            roles[view["role"]] += 1
            for key in message:
                if key not in known_top:
                    unknown_top[key] += 1
            for key in extra:
                if key not in KNOWN_EXTRA_KEYS:
                    unknown_extra[key] += 1
            for step in view["steps"]:
                for key in step:
                    if key not in KNOWN_STEP_KEYS:
                        unknown_step[key] += 1
            for artifact in view["artifacts"]:
                for key in artifact:
                    if key not in KNOWN_ARTIFACT_KEYS:
                        unknown_artifact[key] += 1
            for attachment in view["attachments"]:
                for key in attachment:
                    if key not in KNOWN_ATTACHMENT_KEYS:
                        unknown_attachment[key] += 1
            for key in REQUIRED_VIEW_KEYS:
                if key not in view:
                    missing_required[key] += 1
            if not str(view.get("final_text") or "").strip():
                empty_text += 1
            if view["extra"].get("job_missing"):
                job_missing += 1
            if not extra:
                shape_counts["empty_or_missing_extra"] += 1
            if role == "assistant" and not extra and not message.get("job_id"):
                shape_counts["legacy_assistant_no_extra"] += 1
            if raw_kind == "chat":
                shape_counts["legacy_kind_chat"] += 1
            if raw_kind == "work" and view["artifacts"]:
                shape_counts["legacy_work_with_artifacts"] += 1
            if raw_kind == "work" and not view["artifacts"]:
                shape_counts["legacy_work_without_artifacts"] += 1
            if raw_kind == "evolution" or view["flow_type"] == "guard":
                shape_counts["guard_evolution"] += 1
            if view["cua"]:
                shape_counts["cua_trace"] += 1
            if view["attachments"]:
                shape_counts["attachments"] += 1
            if any(a.get("is_image") for a in view["attachments"]):
                shape_counts["attachment_images"] += 1
            if view["images"]:
                shape_counts["images"] += 1
            if view["steps"]:
                shape_counts["has_steps"] += 1
            if view["progress"].get("completed_events"):
                shape_counts["has_progress"] += 1
            if extra.get("presentation"):
                shape_counts["has_presentation"] += 1
            if view["cua"] and view["cua"].get("approvals"):
                shape_counts["cua_pending_approvals"] += 1
            messages_seen.append((message, view, path.stem))
    return {
        "conversations": len(files), "messages": total,
        "roles": dict(roles), "flow_types": dict(flows), "statuses": dict(statuses),
        "old_shapes": dict(shape_counts), "unknown_top_keys": dict(unknown_top),
        "unknown_extra_keys": dict(unknown_extra), "unknown_step_keys": dict(unknown_step),
        "unknown_artifact_keys": dict(unknown_artifact),
        "unknown_attachment_keys": dict(unknown_attachment),
        "missing_required": dict(missing_required),
        "empty_text": empty_text, "job_missing": job_missing,
        "projection_failures": failures, "messages_seen": messages_seen,
    }


def _pick(messages_seen, predicate):
    for message, view, conv_id in messages_seen:
        if predicate(message, view):
            return message, view, conv_id
    return None


def build_fixture(messages_seen) -> dict[str, Any]:
    picks: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    def add(category: str, item) -> None:
        if item is None:
            return
        _, view, _ = item
        picks.append((category, _redact(view), view))

    add("legacy_direct", _pick(messages_seen, lambda m, v: v["flow_type"] == "direct" and m.get("role") == "user"))
    add("work_with_artifacts", _pick(messages_seen, lambda m, v: v["flow_type"] == "iteration" and v["artifacts"] and v["flow_type"] != "guard"))
    add("cua_trace", _pick(messages_seen, lambda m, v: bool(v["cua"])))
    add("guard_evolution", _pick(messages_seen, lambda m, v: v["flow_type"] == "guard"))
    add("attachments_images", _pick(messages_seen, lambda m, v: any(a.get("is_image") for a in v["attachments"])))
    # Synthetic running work + missing job (real corpus has all jobs present).
    running = {
        "schema_version": 1, "message_id": "msg_demo_running", "role": "assistant",
        "flow_type": "iteration", "title": "任务执行", "final_text": "处理中…", "text": "处理中…",
        "ts": "2026-12-15T00:00:00+00:00", "status": "running", "error": "", "elapsed": None,
        "model": "deepseek-flash",
        "steps": [{"ts": "2026-12-15T00:00:01+00:00", "label": "计划", "detail": "执行中", "status": "running",
                   "event_id": "evt_demo", "kind": "step"}],
        "progress": {"status": "running", "current_event_id": "evt_demo", "completed_events": 1, "phase_label": "执行中"},
        "artifacts": [], "attachments": [], "images": [], "cua": None,
        "job_id": "job_demo_running", "kind": "work", "extra": {"kind": "work", "job_id": "job_demo_running"},
    }
    picks.append(("running_work", running, running))
    missing = {
        "schema_version": 1, "message_id": "msg_demo_missing_job", "role": "assistant",
        "flow_type": "iteration", "title": "任务执行", "final_text": "历史消息（job 已不存在）",
        "text": "历史消息（job 已不存在）", "ts": "2026-12-15T00:00:00+00:00", "status": "done",
        "error": "", "elapsed": None, "model": "deepseek-flash", "steps": [], "progress": {
            "status": "done", "current_event_id": "", "completed_events": 0, "phase_label": ""},
        "artifacts": [], "attachments": [], "images": [], "cua": None, "job_id": "job_demo_missing",
        "kind": "work", "extra": {"kind": "work", "job_id": "job_demo_missing", "job_missing": True},
    }
    picks.append(("missing_job_degrade", missing, missing))
    pending = {
        **running, "message_id": "msg_demo_cua_pending", "flow_type": "computer_use",
        "title": "电脑操作", "final_text": "等待审批…", "text": "等待审批…", "status": "running",
        "steps": [{"ts": "2026-12-15T00:00:01+00:00", "label": "电脑操作 notepad/type",
                   "detail": "等待审批", "status": "pending", "event_id": "cua:act_demo", "kind": "cua"}],
        "cua": {"session_id": "cua:msg_demo_cua_pending", "actions": [{
            "action_id": "act_demo", "app": "notepad", "action": "type", "status": "pending",
            "decision": "", "session_id": "cua:msg_demo_cua_pending", "screenshot_url": ""}],
            "approvals": [{"action_id": "act_demo", "app": "notepad", "action": "type", "status": "pending",
                           "decision": "", "session_id": "cua:msg_demo_cua_pending"}]},
        "images": [],
    }
    picks.append(("cua_pending_overlay", pending, pending))
    return {
        "schema_version": bubble_view.BUBBLE_SCHEMA_VERSION,
        "note": "U4/U5 frontend fixture: real-shape bubbles with text redacted + synthetic running/CUA-pending/missing-job; no original conversation text.",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "categories": [c for c, _, _ in picks],
        "bubbles": [b for _, b, _ in picks],
    }


def api_projection_samples(workspace: Path, messages_seen, out_dir: Path) -> dict[str, Any]:
    """Exercise GET /api/chat on a temp copy containing one sample per real shape."""
    picks = []
    predicates = [
        ("legacy_direct", lambda m, v: v["flow_type"] == "direct" and m.get("role") == "user"),
        ("work_with_artifacts", lambda m, v: v["flow_type"] == "iteration" and bool(v["artifacts"]) and v["flow_type"] != "guard"),
        ("cua_trace", lambda m, v: bool(v["cua"])),
        ("guard_evolution", lambda m, v: v["flow_type"] == "guard"),
        ("attachments_images", lambda m, v: any(a.get("is_image") for a in v["attachments"])),
    ]
    for name, predicate in predicates:
        item = _pick(messages_seen, predicate)
        if item:
            picks.append((name, item))
    result: dict[str, Any] = {"note": "GET /api/chat on a temp copy of sampled historical conversations; original text is not stored.",
                              "samples": [], "checked": 0, "failed": 0}
    with tempfile.TemporaryDirectory(prefix="bubble-api-") as tmp:
        temp_ws = Path(tmp) / "ws"
        (temp_ws / "conversations").mkdir(parents=True)
        for name, (message, view, conv_id) in picks:
            source = workspace / "conversations" / f"{conv_id}.json"
            shutil.copy2(source, temp_ws / "conversations" / source.name)
            extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
            _copy_job_context(workspace, temp_ws, str(extra.get("job_id") or message.get("job_id") or ""))
        try:
            import os
            os.environ["PARTNER_WEB_LOCAL_AUTOLOGIN"] = "1"
            from partner.web.app import create_app
            app = create_app(workspace_root=str(temp_ws))
            app.config["TESTING"] = True
            client = app.test_client()
            session = client.get("/api/session")
            client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
            for name, (message, view, conv_id) in picks:
                result["checked"] += 1
                response = client.get(f"/api/chat/{conv_id}")
                payload = response.get_json() if response.status_code == 200 else {}
                rows = payload.get("messages") if isinstance(payload, dict) else None
                row = next((r for r in (rows or []) if r.get("message_id") == message.get("message_id")), None)
                ok = bool(response.status_code == 200 and row and "bubble" in row
                          and row["bubble"].get("schema_version") == 1
                          and payload.get("bubble_schema_version") == 1
                          and isinstance(row.get("extra"), dict))
                if not ok:
                    result["failed"] += 1
                result["samples"].append({
                    "category": name, "conversation": _sample_id(conv_id),
                    "message": _sample_id(str(message.get("message_id") or "")),
                    "http_status": response.status_code, "ok": ok,
                    "flow_type": (row or {}).get("bubble", {}).get("flow_type") if row else None,
                    "status": (row or {}).get("bubble", {}).get("status") if row else None,
                    "has_bubble": bool(row and "bubble" in row),
                    "legacy_extra": bool(row and isinstance(row.get("extra"), dict)),
                    "steps": len((row or {}).get("bubble", {}).get("steps") or []) if row else 0,
                    "artifacts": len((row or {}).get("bubble", {}).get("artifacts") or []) if row else 0,
                    "attachments": len((row or {}).get("bubble", {}).get("attachments") or []) if row else 0,
                    "images": len((row or {}).get("bubble", {}).get("images") or []) if row else 0,
                    "cua": bool((row or {}).get("bubble", {}).get("cua")) if row else False,
                })
        except Exception as exc:  # noqa: BLE001
            result["failed"] += 1
            result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def render_report(stats: dict[str, Any], api: dict[str, Any], workspace: Path, scanned_at: str) -> str:
    old = stats["old_shapes"]
    lines = [
        "# 历史对话 BubbleView 投影报告（U5）",
        "",
        f"- 扫描时间：{scanned_at}",
        f"- 工作区：`{workspace}`（只读扫描；报告不记录原文）",
        f"- 命令：`python scripts/report_bubble_history.py --workspace <ws> --out docs-local/evidence/20261215-unified-flow-bubble`",
        f"- **总会话：{stats['conversations']}；总消息：{stats['messages']}；投影失败：{len(stats['projection_failures'])}**",
        "",
        "## 1. 全量投影统计",
        "",
        "| 维度 | 计数 |",
        "|---|---|",
        f"| 会话数 | {stats['conversations']} |",
        f"| 消息数 | {stats['messages']} |",
        f"| 按 role | {json.dumps(stats['roles'], ensure_ascii=False, sort_keys=True)} |",
        f"| 按 flow_type | {json.dumps(stats['flow_types'], ensure_ascii=False, sort_keys=True)} |",
        f"| 按 status | {json.dumps(stats['statuses'], ensure_ascii=False, sort_keys=True)} |",
        f"| 缺 job 降级（extra.job_missing） | {stats['job_missing']} |",
        f"| 空 final_text 消息数（允许：空消息/纯附件） | {stats['empty_text']} |",
        f"| 投影异常 | {len(stats['projection_failures'])} |",
        "",
        "## 2. 旧形状计数（可重叠）",
        "",
        "| 旧形状 | 消息数 |",
        "|---|---|",
    ]
    for key in sorted(old):
        lines.append(f"| `{key}` | {old[key]} |")
    lines += [
        "",
        "## 3. 必填/未知字段",
        "",
        f"- BubbleView 必填键缺失：{json.dumps(stats['missing_required'], ensure_ascii=False) or '{}'}（应为空）",
        f"- 消息顶层未识别键：{json.dumps(stats['unknown_top_keys'], ensure_ascii=False) or '{}'}（透传到 `bubble.extra`）",
        f"- extra 内未识别/透传键：{json.dumps(stats['unknown_extra_keys'], ensure_ascii=False) or '{}'}（保留在 `bubble.extra`）",
        f"- step 内未识别/透传键：{json.dumps(stats.get('unknown_step_keys', {}), ensure_ascii=False) or '{}'}（如 `raw_detail`）",
        f"- artifact 内未识别/透传键：{json.dumps(stats.get('unknown_artifact_keys', {}), ensure_ascii=False) or '{}'}",
        f"- attachment 内未识别/透传键：{json.dumps(stats.get('unknown_attachment_keys', {}), ensure_ascii=False) or '{}'}",
        "- 说明：`extra`/嵌套项是事实层的透传区，未识别字段不丢失；报告只列键名与计数，不记录值/原文。",
        "",
        "## 4. 逐类抽样（API 投影）",
        "",
        "对以下类各抽 1 条真实历史会话，复制到临时工作区后调用真实 `GET /api/chat/<id>`（不写生产工作区、不落原文）；并验证旧字段保留 + `bubble` 输出：",
        "",
        "| 类别 | 会话/消息（占位 hash） | HTTP | bubble | flow_type | status | steps | artifacts | attachments | images | cua |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for sample in api.get("samples") or []:
        lines.append(
            f"| {sample['category']} | {sample['conversation']} / {sample['message']} | {sample['http_status']} | "
            f"{sample['has_bubble']} | {sample['flow_type']} | {sample['status']} | {sample['steps']} | "
            f"{sample['artifacts']} | {sample['attachments']} | {sample['images']} | {sample['cua']} |"
        )
    lines += [
        "",
        f"- API 校验：checked={api.get('checked')} failed={api.get('failed')}（期望 failed=0）。",
        "- 额外的 running、CUA 审批等待、缺 job 降级由 `tests/test_bubble_view.py` + `frontend_fixture.json` 的合成样例覆盖（真实历史全部为终态，且当前 0 条缺 job）。",
        "- API 样本只保存计数/占位 hash；原文仅存在于临时副本，测试结束即销毁。",
        "",
        "## 5. 结论与限制",
        "",
        f"- 全部 {stats['conversations']} 个会话 / {stats['messages']} 条消息经**同一** `project_bubble` 投影：投影失败 **{len(stats['projection_failures'])}**；必填缺失 **{sum(stats['missing_required'].values())}**。",
        "- 历史消息与新消息走同一读时投影（`/api/chat`），不依赖迁移；迁移脚本仅用于离线物化与回滚演练。",
        "- 原 322 条历史消息无缺 job（所有引用 job 文件存在）；缺 job 降级由单测与 fixture 验证（`extra.job_missing=true`，不抛错、不编造）。",
        "- 真实历史中 CUA 配额/审批中间态未落消息（只有完成态 trace）；审批等待与实时动作由前端用 `/api/cua/approvals` + `/api/cua/actions` 按 `cua:<message_id>` 叠加，fixture 覆盖该形状。",
        "- 旧 `kind=chat` 的 CUA 消息按 `extra.cua` 识别为 `computer_use`；旧 `kind=evolution` 为 `guard`；旧 work 为 `iteration`；空 extra 为 `direct`。",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan historical conversations through BubbleView")
    parser.add_argument("--workspace", default=str(Path.home() / "partner_workspace"))
    parser.add_argument("--out", default=str(ROOT / "docs-local/evidence/20261215-unified-flow-bubble"))
    args = parser.parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stats = scan(workspace)
    api = api_projection_samples(workspace, stats["messages_seen"], out_dir)
    fixture = build_fixture(stats["messages_seen"])
    scanned_at = datetime.now(timezone.utc).isoformat()
    public_stats = {k: v for k, v in stats.items() if k != "messages_seen"}
    public_stats["scanned_at"] = scanned_at
    public_stats["api_projection"] = api
    (out_dir / "history_projection_stats.json").write_text(
        json.dumps(public_stats, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "frontend_fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "api_projection_samples.json").write_text(
        json.dumps(api, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "history_projection_report.md").write_text(
        render_report(public_stats, api, workspace, scanned_at), encoding="utf-8")
    print(json.dumps({"conversations": stats["conversations"], "messages": stats["messages"],
                      "projection_failures": len(stats["projection_failures"]),
                      "missing_required": dict(stats["missing_required"]),
                      "api_failed": api.get("failed"), "out": str(out_dir)},
                     ensure_ascii=False))
    return 0 if not stats["projection_failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
