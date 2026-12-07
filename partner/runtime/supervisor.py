# -*- coding: utf-8 -*-
"""Outer-layer Supervisor — cron-driven single-scan live supervision.

Two-layer engine architecture (docs/architecture/two_layer_engine.md):

- OUTER layer: this process.  A cron-invoked, one-shot scan that is fully
  independent of the inner runtime: it collects a runtime snapshot (instances,
  jobs, node stalls, round-plan expectations vs actual traces, outputs), asks
  the LLM (``supervise.live_scan``) to grade problems with evidence, dispatches
  auto-fix repair jobs for small/clear issues (mode=self_improvement with
  ``supervisor_scan:True`` so a repair job never spawns a repair of the
  repair), writes direction-level issues into notes pending for the user, and
  delivers a user-readable report to QQ via the outbound queue.

- INNER layer: the round-based execution loops (project_iteration / cycle
  rounds) whose Round Planner persists expectation documents under
  ``state/supervision/round_plans/<engine>/round_*.json``; the supervisor
  reads those expectations and compares them to actual run traces.

Deterministic code here only collects state and enforces hard gates
(stop control, recursion guard).  All diagnosis, grading and fix selection is
LLM-driven (``supervise.live_scan``).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SUPERVISION_DIR = "state/supervision"
INSTANCES = ("01", "02", "03", "04", "05")
NODE_STALL_SECONDS = 900.0      # a node with no new event for this long is stalled
REPORT_WINDOW = 60 * 60 * 24    # report once per day per problem signature at most
CURSORS_FILE = "state/supervision/cursors.json"
REPORT_MIN_GAP_S = 1800.0       # never push a routine update more often than 30min
FORCE_REPORT_AFTER_S = 3600.0   # if real activity exists but no report for 1h, force one
RUNNING_SILENCE_AFTER_S = 600.0   # P1-1: job running >10min without any report AND new
                                  # events exist => break the ollama-lane silence and send
                                  # a real progress note (R17 silent-15min fix; qwen API era
                                  # no longer contends the local model slot)
TERMINAL_EVENT_TYPES = ("cycle.finish", "metrics.token_aggregate",
                        "project.finish", "active_learning.finish", "improvement.finish")
ISSUES_FILE = "state/supervision/issues.md"   # durable issue ledger (temp.md style)
_ACK_RE = re.compile(r'已收到')


def _load_cursors(ws: Path) -> dict[str, int]:
    try:
        return json.loads((ws / CURSORS_FILE).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cursors(ws: Path, cursors: dict[str, int]) -> None:
    try:
        path = ws / CURSORS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cursors, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _collect_incremental_events(ws: Path, cursors: dict[str, int],
                                instance: str = "") -> tuple[list[dict], dict[str, int]]:
    """Read only the NEW lines of every job's events.jsonl since the last scan.
    Returns (events, updated_cursors).  Deterministic, no LLM.

    (2026-10-19) instance isolation: when instance is given, only events of
    jobs assigned to that instance are collected.  A monitor must report only
    its own instance; other instances' traces are not this monitor's business.
    """
    run_root = ws / "state/application/run_logs" if (ws / "state/application/run_logs").is_dir() else ws / "state/run_logs"
    events: list[dict] = []
    if not run_root.is_dir():
        return events, cursors
    jobs_meta = ws / "state/application/jobs"
    for job_dir in sorted(run_root.iterdir()):
        if not job_dir.is_dir():
            continue
        job_id = job_dir.name
        if instance:
            _assigned = ""
            try:
                _meta = json.loads((jobs_meta / f"{job_id}.json").read_text(encoding="utf-8"))
                _assigned = str(_meta.get("assigned_instance") or "")
            except Exception:
                pass
            if _assigned and _assigned != instance:
                continue
        fp = job_dir / "events.jsonl"
        if not fp.exists():
            continue
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            continue
        prev = int(cursors.get(job_id, 0) or 0)
        if len(lines) <= prev:
            continue
        for line in lines[prev:]:
            try:
                ev = json.loads(line)
            except Exception:
                continue
            ev["job_id"] = job_id
            events.append(ev)
        cursors[job_id] = len(lines)
    return events, cursors


def _last_report_ts(ws: Path) -> float:
    """Latest time a monitor message was actually queued (cadence baseline).
    Reports dir is audit only; outbound queue writes are the delivery evidence."""
    out_root = ws / "state/application/outbound"
    mtimes: list[float] = []
    if out_root.is_dir():
        for inst_dir in out_root.iterdir():
            if not inst_dir.is_dir():
                continue
            for fp in inst_dir.glob("monitor_*.json"):
                mtimes.append(fp.stat().st_mtime)
    if not mtimes:
        # fallback: any outbound file (pre-monitor era) so a fresh deployment
        # does not flood the user on first scan
        for inst_dir in out_root.iterdir() if out_root.is_dir() else []:
            if inst_dir.is_dir():
                for fp in inst_dir.glob("*.json"):
                    mtimes.append(fp.stat().st_mtime)
    return max(mtimes) if mtimes else 0.0


def _recent_messages_text(ws: Path) -> str:
    """Recent delivered messages (dedup / cadence evidence), deterministic."""
    out_root = ws / "state/application/outbound"
    rows: list[str] = []
    if out_root.is_dir():
        for inst_dir in sorted(out_root.iterdir()):
            if not inst_dir.is_dir():
                continue
            files = sorted(inst_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
            for fp in files:
                try:
                    d = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                rows.append(f"[{inst_dir.name}] {str(d.get('created_at') or '')[:16]} "
                            f"{str(d.get('content') or '')[:200]}")
    return "\n".join(rows[-8:]) or "(暂无已发消息)"


def _enqueue_outbound(ws: Path, instance: str, recipient: str, content: str,
                      pdf_artifacts: list[str] | None = None) -> None:
    """Deterministic delivery queue write; the QQ bridge consumes it.
    A queue write is never an acknowledgment — delivery_state stays queued."""
    from datetime import datetime, timezone
    target_dir = ws / "state/application/outbound" / instance
    target_dir.mkdir(parents=True, exist_ok=True)
    job_id = f"monitor_{time.strftime('%Y%m%d%H%M%S')}"
    target = target_dir / f"{job_id}.json"
    payload = {
        "schema_version": 2,
        "job_id": job_id,
        "to_user": recipient,
        "content": content,
        "image_artifacts": [],
        "pdf_artifacts": [str(p) for p in (pdf_artifacts or [])][:1],
        "text_delivered": False,
        "delivery_state": "queued",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, target)


def _deliver_monitor_messages(ws: Path, messages: list[str], args,
                              *, force: bool = False,
                              pdf_artifacts: list[str] | None = None) -> list[str]:
    """Delivery gate for monitor messages: anti-spam min-gap + force fallback.
    Returns the messages actually queued."""
    if not args.recipient:
        return []
    instance = str(args.instance or "01")
    if not messages:
        return []
    if not force:
        gap = time.time() - _last_report_ts(ws)
        if gap < REPORT_MIN_GAP_S:
            return []
    queued: list[str] = []
    for content in messages[:3]:
        try:
            _enqueue_outbound(ws, instance, args.recipient, content,
                              pdf_artifacts=pdf_artifacts)
            queued.append(content[:120])
        except Exception:
            continue
    return queued


def _last_judge_ts(ws: Path) -> float:
    """Latest time a supervisor scan report was written (judge actually ran)."""
    report_dir = ws / SUPERVISION_DIR / "reports"
    if not report_dir.is_dir():
        return 0.0
    mtimes = [p.stat().st_mtime for p in report_dir.glob("scan_*.json")]
    return max(mtimes) if mtimes else 0.0


ROUND_START_FILE = "state/supervision/round_start_sent.json"


def _round_start_detect(ws: Path, snapshot: dict) -> tuple[list[str], str] | None:
    """Deterministic round-start detection (zero LLM).  Reads the latest round
    plan persisted by the inner round_plan event; if that round's start message
    has not been sent yet, returns (messages, dedup_key) for the supervisor to
    deliver through the monitor channel.  Only *new* round starts are reported,
    so the user sees a continuous narrative: 受理 → 第2轮开始 → … → 最终总结.
    """
    plans = snapshot.get("round_plans") or []
    if not plans:
        return None
    latest = plans[-1]
    rnd = 0
    try:
        rnd = int(latest.get("round") or 0)
    except (TypeError, ValueError):
        rnd = 0
    goal = str(latest.get("goal") or "").strip()
    engine = str(latest.get("engine") or "").strip() or "default"
    if not goal:
        return None
    key = f"{engine}#r{rnd}"
    sent = {}
    try:
        sent = json.loads((ws / ROUND_START_FILE).read_text(encoding="utf-8"))
    except Exception:
        sent = {}
    if sent.get(key):
        return None
    if rnd >= 2 and len(plans) >= 2:
        prev_goal = str((plans[-2] or {}).get("goal") or "").strip()
        if prev_goal and prev_goal != goal:
            msg = (f"第 {rnd} 轮开始：接着上轮继续（上轮目标「{prev_goal[:50]}」），"
                   f"本轮做——{goal[:100]}")
        else:
            msg = f"第 {rnd} 轮开始：本轮做——{goal[:120]}"
    else:
        msg = f"第 {rnd} 轮开始：本轮做——{goal[:120]}"
    return [msg[:300]], key


def _mark_round_start(ws: Path, key: str) -> None:
    try:
        sent = json.loads((ws / ROUND_START_FILE).read_text(encoding="utf-8"))
    except Exception:
        sent = {}
    sent[key] = 1
    try:
        (ws / ROUND_START_FILE).parent.mkdir(parents=True, exist_ok=True)
        (ws / ROUND_START_FILE).write_text(
            json.dumps(sent, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _has_terminal_events(events: list[dict]) -> bool:
    """True when the incremental window contains a job-level terminal event
    (finish / token aggregate / final send).  Only these justify breaking the
    routine min-gap: the user must hear the final result promptly."""
    if not events:
        return False
    for ev in events:
        etype = str(ev.get("event_type") or "")
        if etype in TERMINAL_EVENT_TYPES:
            return True
        status = str(ev.get("status") or "")
        if status == "completed" and str(ev.get("node_id") or "") in ("finish", "cycle.finish", "final_send"):
            return True
    return False


REPORTED_FILE = "state/supervision/reported.json"   # {problem_signature: first_reported_ts}


def _load_reported(ws: Path) -> dict[str, float]:
    try:
        return json.loads((ws / REPORTED_FILE).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_reported(ws: Path, reported: dict[str, float]) -> None:
    try:
        path = ws / REPORTED_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(reported, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _dedup_for_message(value: dict[str, Any], ws: Path) -> dict[str, Any]:
    """Drop problems/updates that were already reported to the user within
    REPORT_WINDOW (24h), using a durable signature file.  The LLM is told to
    dedup, but this deterministic gate is the backstop: a repeated problem
    target must never be pushed again the same day.  Dispatch still sees the
    full problem list (see main()).  Returns a shallow copy for compose."""
    recent = _recent_messages_text(ws)
    reported = _load_reported(ws)
    now = time.time()
    out = dict(value)
    problems = value.get("problems") or []
    kept: list[dict] = []
    for p in problems:
        sig = str(p.get("target") or "")[:24]
        if not sig:
            kept.append(p)
            continue
        first = reported.get(sig)
        if first and (now - first) < REPORT_WINDOW:
            continue  # same target already told within the window
        kept.append(p)
        reported[sig] = now  # mark as reported
    updates = value.get("updates") or []
    up_kept: list[dict] = []
    for u in updates:
        sig = str(u.get("what") or "")[:30]
        if sig and sig in recent:
            continue
        up_kept.append(u)
    _save_reported(ws, reported)
    if len(kept) != len(problems) or len(up_kept) != len(updates):
        out["problems"] = kept
        out["updates"] = up_kept
        out.setdefault("_dedup", {})["dropped_problems"] = len(problems) - len(kept)
        out.setdefault("_dedup", {})["dropped_updates"] = len(updates) - len(up_kept)
        # nothing new survives -> this scan has nothing to tell the user;
        # a terminal-event summary is still covered by the force path below.
        if not kept and not up_kept:
            out["message_plan"] = {"should_send": False,
                                   "reason": "全部与最近已发消息重复，无新信息", "urgency": "low"}
    return out


def _collect_pdf_artifacts(events: list[dict]) -> list[str]:
    """Deterministic extraction of report PDFs from incremental events.
    A job's report chain (report -> pdf_fact_check -> pdf_format) carries the
    PDF path in its output; attach it to the next monitor message so the user
    receives the report together with the progress note.

    (2026-10-19) Only local file paths are kept: the QQ bridge delivers PDFs as
    file uploads and cannot fetch remote URLs (a remote https://arxiv.org/pdf/...
    artifact made monitor_20261019114253 delivery_state=blocked after 5 retries).
    Remote .pdf URLs are skipped so the message always ships with what the
    channel can actually deliver."""
    def _local_pdf(s: str) -> bool:
        low = s.lower()
        return low.endswith(".pdf") and not (low.startswith("http://") or low.startswith("https://"))

    pdfs: list[str] = []
    seen: set[str] = set()
    for ev in events:
        out = ev.get("output")
        if not isinstance(out, dict):
            continue
        for key in ("pdf_path", "pdf", "report_path", "artifact_path"):
            v = out.get(key)
            if isinstance(v, str) and _local_pdf(v) and v not in seen:
                seen.add(v)
                pdfs.append(v)
        # some handlers embed the path inside a nested dict / list
        def _walk(o: Any) -> None:
            if isinstance(o, dict):
                for kk, vv in o.items():
                    if isinstance(vv, str) and _local_pdf(vv) and vv not in seen:
                        seen.add(vv)
                        pdfs.append(vv)
                    elif isinstance(vv, (dict, list)):
                        _walk(vv)
            elif isinstance(o, list):
                for item in o:
                    _walk(item)
        _walk(out)
        if len(pdfs) >= 3:
            break
    return pdfs[:3]


def _quality_gate(ws: Path, instance: str, incremental: list[dict]) -> dict:
    """Deterministic delivery / output quality audit (no LLM).

    (2026-10-25, 问题77) 监督此前只做"运行状态"扫描（stall/存活/计划偏差），
    快照里只有每实例最新一条 outbound 消息，看不到：受理回执重复投递、PDF
    附件缺失、消息与执行产物矛盾——st82 的 4 个问题全部漏检。这里加确定性
    质量门：硬事实直接产出 problems（可自动修复的标 auto_fix=True），同时
    把证据摘要喂给 LLM judge 做细化与分级。

    检查项：
      Q1 受理回执重复投递：同一实例 60s 内"已收到…"类消息 >1 条（快路径
         回执与 lifecycle/flow 受理通知双发、文本不一致导致指纹锁失配）。
      Q3 PDF 附件未投递：增量事件含 send_pdf/PDF 产物，但该实例 outbound
         无 send_pdf/pdf 附件投递记录（消息说"见随附 PDF"却无附件）。
      Q4 消息-执行矛盾（启发式）：send/compose 输出含"还没/尚未/未开始"等
         否定声称，但增量窗口存在 completed/failed/artifact 事件。
    """
    problems: list[dict] = []
    out_dir = ws / "state/application/outbound" / instance
    now = time.time()
    # ---- Q1 双回执 ----
    ack_rows: list[tuple[float, str, str]] = []
    if out_dir.is_dir():
        for fp in out_dir.glob("*.sent"):
            try:
                d = json.loads(fp.read_text(encoding="utf-8"))
                c = str(d.get("content") or "")
            except Exception:
                continue
            if _ACK_RE.search(c) and (now - fp.stat().st_mtime) < 60:
                ack_rows.append((fp.stat().st_mtime, fp.name, c[:40]))
    if len(ack_rows) > 1:
        ack_rows.sort(key=lambda r: r[0])
        problems.append({
            "severity": "major",
            "target": f"实例{instance} 受理回执重复投递",
            "evidence": "；".join(
                f"{fp}@{time.strftime('%H:%M:%S', time.localtime(mt))} {c}"
                for mt, fp, c in ack_rows)[:320],
            "diagnosis": f"{len(ack_rows)} 条'已收到'在 60 秒内重复投递（快路径回执与 "
                         f"lifecycle/flow 受理通知双发，两路文本不一致导致内容指纹锁失配）",
            "fix": "delivery.send_text 与 message_agent._send 必须共用同一把实例级 "
                   f".ack_recent_{instance}.lock（60s 过期，与消息文本无关），后到发送点返回 suppressed",
            "auto_fix": True,
        })
    # ---- Q3 PDF 附件未投递 ----
    # 基于时间窗口检查：最近 15 分钟内新增/修改的 PDF 报告产物，若该 job
    # 没有晚于该 PDF 的 send_pdf 投递记录 → 未投递。**不按"历史是否投递过
    # PDF"判定**（历史 send_pdf.sent 会永久满足检查导致新问题漏检），而是
    # 按 job 精确匹配：PDF 所在 job 的 outbound send_pdf 记录必须比 PDF 新。
    pdf_events = [e for e in incremental
                  if "send_pdf" in str(e.get("event_type") or "")
                  or (str(e.get("event_type") or "") in ("project.finish", "cycle.finish")
                      and "pdf" in str(e.get("output") or "").lower())]
    has_pdf_event = bool(pdf_events)
    fresh_pdf_paths = []
    work_dir = ws / "state/event_runtime/work"
    _cutoff = time.time() - 900.0
    if work_dir.is_dir():
        for p in work_dir.rglob("*.pdf"):
            try:
                if p.stat().st_mtime >= _cutoff:
                    fresh_pdf_paths.append(p)
            except Exception:  # noqa: BLE001
                continue
    undelivered: list[str] = []
    if fresh_pdf_paths:
        for pdf in sorted(fresh_pdf_paths, key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
            pdf_mt = pdf.stat().st_mtime
            # job 目录路径形如 work/job_xxx/...：从路径中取 job_id
            parts = pdf.parts
            job_id = next((pt for pt in parts if pt.startswith("job_")), None)
            delivered = False
            if out_dir.is_dir() and job_id:
                for fp in out_dir.glob("*.sent"):
                    if not fp.name.startswith(job_id):
                        continue
                    try:
                        d = json.loads(fp.read_text(encoding="utf-8"))
                    except Exception:  # noqa: BLE001
                        d = None
                    # (2026-10-25 问题82) 投递证据以回执 JSON 内容为准：
                    # 真实投递链在 send.sent 里携带 pdf_artifacts / pdf_delivered /
                    # component_acks[kind=pdf]（含 http_status 与 platform_message_id），
                    # 而不是看文件名是否含 "send_pdf"。此前只查文件名，把
                    # send.sent（pdf_delivered=true）误判为未投递，产生误报。
                    pdf_delivered_flag = False
                    pdf_ack_ok = False
                    if isinstance(d, dict):
                        pdf_delivered_flag = bool(d.get("pdf_delivered"))
                        for a in (d.get("component_acks") or []):
                            if isinstance(a, dict) and a.get("kind") == "pdf":
                                if a.get("http_status") in (200, 201, 202) or a.get("platform_message_id"):
                                    pdf_ack_ok = True
                    if (pdf_delivered_flag or pdf_ack_ok
                            or "send_pdf" in fp.name.lower() or "pdf" in fp.name.lower()):
                        try:
                            if fp.stat().st_mtime >= pdf_mt:
                                delivered = True
                                break
                        except Exception:  # noqa: BLE001
                            continue
            if not delivered:
                undelivered.append(f"{job_id or 'work'}/{pdf.name}")
    if (has_pdf_event or undelivered) and undelivered:        problems.append({
            "severity": "major",
            "target": f"实例{instance} PDF 附件未投递",
            "evidence": "最近 15 分钟新增 PDF 无对应投递记录："
                       + "；".join(undelivered[:3]),
            "diagnosis": "PDF 报告已生成但附件未投递到 QQ（用户只收到'见随附 PDF'文字，附件缺失）",
            "fix": "检查 delivery.send_pdf 投递链：PDF 必须进入 outbound 附件队列并触发 QQ 文件上传；"
                   "投递失败要有 .blocked 状态记录并重试，不能只在文字里声称附件",
            "auto_fix": True,
        })
    # ---- Q4 消息-执行矛盾（2026-10-25 断点4升级：从 minor/仅记录 升为
    # major/可自动修复，让外层监督真正派发修复而不是只写 pending note） ----
    # 之前 Q4 是 minor + auto_fix=False，st82 实证：compose 生成"审视和调研
    # 做完了"，send 却发出"本轮还没有开始核查"——监督只记了一条 pending
    # note，没有派发修复，用户 QQ 收到假消息。现在：检测到矛盾时 severity
    # =major、auto_fix=True，监督会把修复任务派给实例走自进化流程。
    has_artifact = any(
        str(e.get("status") or "") in ("completed", "failed")
        or "artifact" in str(e.get("output") or "").lower()
        for e in incremental)
    neg_msgs: list[str] = []
    for e in incremental:
        evt = str(e.get("event_type") or "")
        if "send" not in evt and "compose" not in evt and "summary" not in evt:
            continue
        c = str(e.get("output") or "")[:600]
        if re.search(r'(还没|尚未|未开始|还没开始|未完成|没读|没做|没有开始)', c):
            # (2026-10-25 问题82) 收窄误报：否定词只有在形成"全盘否定/自我否定"
            # 时才构成矛盾——例如"还没开始/没有开始执行/什么都没做/未产生任何
            # 结果"。消息中"本轮尚未做多方法对照 / 本轮未做对照"属于对特定
            # 子项的事实陈述（执行确实没做对照），与产物事件不矛盾，不报警。
            # 具体判据：消息同时含产物证据（metrics/预测/结果/报告/文件/hash）
            # 且否定词指向"对照/比较/扩展"等可选子项 → 视为正常陈述。
            if re.search(r'(metrics|预测|结果|报告|文件|hash|指标|基线|模型|已保存|已生成|已跑)', c):
                continue
            neg_msgs.append(c[:120])
    if has_artifact and neg_msgs:
        problems.append({
            "severity": "major",
            "target": f"实例{instance} 消息与执行产物矛盾（send 否定已完成的执行）",
            "evidence": "；".join(neg_msgs)[:320],
            "diagnosis": "send/总结消息含'还没/未开始'等否定声称，但增量窗口存在产物/完成事件"
                         "（compose 已生成正确汇报，send 却发出自我否定的假消息——"
                         "message_critic/publish_gate 重写时未保留已核实的执行事实）",
            "fix": "message_critic 失败时降级直投 composer 原文（initial_message），并禁止把"
                   "已核实的执行事实（检索/产物/回执）改写成'还没开始/尚未执行'；"
                   "send 消息与 flow 执行轨迹必须一致",
            "auto_fix": True,
        })
    return {"problems": problems, "checks": len(problems)}


# ---------------------------------------------------------------------------
# (2026-10-19) Deterministic truth gate for monitor judge/compose output.
# qwen2.5:7b hallucinated completion/PDF claims with no supporting events:
# at 13:25 the judge wrote "已完成调研任务…PDF报告已生成，已放在附件里" while
# the job was still retrying its first node and no PDF existed (it had merged
# an old completed job from the snapshot with the new running one).  Prompt
# constraints are soft; this gate is the hard stop.  Claims survive only when
# the incremental event window actually contains the evidence.
# ---------------------------------------------------------------------------
_UNSUPPORTED_MONITOR_PATTERNS = (
    "正在整理", "正整理成", "整理成", "正在归因", "正在检查", "正在分析", "正在生成", "正在推进",
    "尚未重试", "尚未", "通道确认正常", "已确认通道", "确认通道畅通", "通道畅通",
    "将触发", "将进行", "将重新", "将尝试", "将发送", "将生成", "将整理", "将再次",
    "待观察", "待验证", "待进一步", "待确认", "待修复",
    "如果一切顺利", "如果后续", "如果出现问题", "如果超时", "如果失败", "如果一切",
    "接下来会", "我会", "我将", "我会继续跟进", "继续跟进", "确保", "已经确认", "确认正常",
)


def _clean_unsupported(text: str) -> str:
    """Strip monitor LLM filler / future-promise / no-evidence phrases."""
    out = str(text or "")
    for pat in _UNSUPPORTED_MONITOR_PATTERNS:
        out = out.replace(pat, "")
    out = re.sub(r"[，。；、]{2,}", "。", out).strip("，。；、 \t")
    return out


def _strip_completion_claims(text: str) -> str:
    """Remove '任务已完成 / 已生成产物' style claims (no terminal evidence)."""
    out = re.sub(
        r"[^，。；]*?(?:已经完成|已完成|完成了|全部完成|跑完了|收尾完成|圆满结束)[^，。；]*[。；]?",
        "", str(text or ""))
    out = re.sub(
        r"[^，。；]*?(?:已生成|生成了|已产出|产出了)[^，。；]*[。；]?",
        "", out)
    return out.strip("，。；、 \t")


def _strip_pdf_claims(text: str) -> str:
    """Remove 'PDF报告已生成 / 放在附件 / 正在整理成PDF报告' style claims
    (no PDF artifact)."""
    out = re.sub(
        r"[^，。；]*?(?:PDF报告已生成|PDF已生成|已生成PDF|PDF报告.*?已生成|"
        r"PDF.*?已经生成|已经生成.*?PDF|已把.*?放[到在]附件|放在附件|发到附件|"
        r"已附上|附件里|已通过QQ发送PDF|PDF.*?通过QQ|"
        r"(?:整理|做成|形成|输出)(?:成)?(?:正式)? ?PDF ?报告|"
        r"(?:正|正在)?整理.{0,8}PDF ?报告|(?:正式)? ?PDF ?报告)"
        r"[^，。；]*[。；]?",
        "", str(text or ""))
    return out.strip("，。；、 \t")


def _evidence_gate(value: dict[str, Any], incremental: list[dict], pdfs: list[str]) -> dict[str, Any]:
    """Deterministically drop monitor claims the event window does not support.

    - No terminal event in the window -> no "task completed / artifact generated"
      claims may survive (a completion already reported falls out of the window,
      so this also stops duplicate terminal re-reports).
    - No PDF artifact -> no "PDF 已生成/放在附件" claims may survive.
    - Unsupported filler/future-promise phrases are stripped everywhere.
    If nothing meaningful survives, the scan goes silent this round."""
    inc = incremental if isinstance(incremental, list) else []
    has_terminal = any(
        str(e.get("event_type") or "").endswith((".finish",))
        or str(e.get("status") or "") in ("completed", "failed")
        for e in inc)
    has_pdf_event = any(
        "send_pdf" in str(e.get("event_type") or "")
        or "pdf" in str(e.get("output") or "").lower()[:400]
        for e in inc)
    has_pdf = bool(pdfs) or has_pdf_event

    def _clean(text: str) -> str:
        out = _clean_unsupported(text)
        if not has_terminal:
            out = _strip_completion_claims(out)
        if not has_pdf:
            out = _strip_pdf_claims(out)
        return out

    value["summary"] = _clean(str(value.get("summary") or ""))

    cleaned_updates: list[dict[str, Any]] = []
    for u in (value.get("updates") or []):
        if not isinstance(u, dict):
            continue
        u = dict(u)
        for k in ("what", "user_text_hint", "evidence"):
            u[k] = _clean(str(u.get(k) or ""))
        if any(str(u.get(k) or "").strip() for k in ("what", "user_text_hint")):
            cleaned_updates.append(u)
    value["updates"] = cleaned_updates

    cleaned_problems: list[dict[str, Any]] = []
    for p in (value.get("problems") or []):
        if not isinstance(p, dict):
            continue
        p = dict(p)
        for k in ("diagnosis", "evidence", "fix"):
            p[k] = _clean(str(p.get(k) or ""))
        cleaned_problems.append(p)
    value["problems"] = cleaned_problems

    if (not str(value.get("summary") or "").strip()
            and not cleaned_updates
            and not cleaned_problems):
        value["message_plan"] = {"should_send": False,
                                 "reason": "证据门：窗口内无可验证的新事实，本轮静默",
                                 "urgency": "low"}
    return value


def _ws(args) -> Path:
    return Path(args.workspace).resolve()


def _collect_snapshot(ws: Path, instance: str = "") -> dict[str, Any]:
    """Deterministic state collection — no LLM here.

    (2026-10-19) instance isolation: with instance given, only that instance's
    liveness and that instance's jobs are surfaced.  The monitor must never
    report other instances' status unless the user explicitly asks (that is a
    message-flow question, not a periodic monitor report).
    """
    snap: dict[str, Any] = {
        "collected_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "instances": {}, "jobs": [], "round_plans": [], "outputs": {},
    }
    # ---- instances: process liveness + Bot ready heal log ----
    ps = subprocess.run(
        ["ps", "aux"], capture_output=True, text=True, timeout=10)
    ps_text = ps.stdout or ""
    for inst in (([instance] if instance else INSTANCES)):
        alive = f"partner --instance-id {inst} " in ps_text
        heal = Path(f"/tmp/partner{inst}_heal.log")
        bot_ready = False
        heal_age = None
        if heal.exists():
            bot_ready = "Bot ready" in heal.read_text(errors="ignore")
            heal_age = time.time() - heal.stat().st_mtime
        if not bot_ready:
            # (2026-10-19) heal log is watchdog-scoped and may lag; the QQ
            # bridge writes "Bot ready" to the instance's out log on a
            # successful gateway connect.  Trust that as a second source so a
            # healthy bot is not misreported as not-ready every scan.
            try:
                out_log = ws / "instances" / inst / "instance.out.log"
                if out_log.exists():
                    tail = out_log.read_text(errors="ignore")[-2000:]
                    bot_ready = "Bot ready" in tail
            except Exception:
                pass
        snap["instances"][inst] = {
            "alive": alive, "bot_ready": bot_ready, "heal_log_age_s": round(heal_age, 1) if heal_age else None,
        }
    # ---- jobs ----
    jobs_dir = ws / "state/application/jobs"
    if jobs_dir.is_dir():
        rows = []
        for fp in sorted(jobs_dir.glob("job_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            try:
                d = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                continue
            if instance and str(d.get("assigned_instance") or "") != instance:
                continue
            rows.append({
                "job_id": d.get("job_id"), "status": d.get("status"),
                "flow_type": d.get("flow_type"), "instance": d.get("assigned_instance"),
                "title": str(d.get("title") or "")[:140],
                "created_at": d.get("created_at"), "updated_at": d.get("updated_at"),
                "error": str(d.get("error") or "")[:200],
                "current_event": d.get("current_event_id", ""),
                "supervisor_scan": bool((d.get("execution_constraints") or {}).get("supervisor_scan")),
                # (问题49-4) running 判定纳入 worker lease：job status 可能与
                # worker 认领（lease）不同步，lease 未过期即视为仍在运行，
                # 防止监督环误判"无运行"而跳过 stall 检测。
                "lease_owner": d.get("lease_owner") or "",
                "lease_expiry": d.get("lease_expiry") or "",
            })
        snap["jobs"] = rows
    # ---- node stall detection: last event time per running job ----
    now = time.time()
    for row in snap["jobs"]:
        if row["status"] not in ("running", "waiting"):
            continue
        jid = row["job_id"]
        run_dir = ws / "state/run_logs" / str(jid or "")
        last_event = None
        if (run_dir / "events.jsonl").exists():
            last_line = None
            try:
                with (run_dir / "events.jsonl").open("rb") as fh:
                    fh.seek(0, os.SEEK_END)
                    size = fh.tell()
                    fh.seek(max(0, size - 4000))
                    tail = fh.read().decode("utf-8", "ignore").strip().splitlines()
                if tail:
                    last_line = tail[-1]
            except Exception:
                last_line = None
            if last_line:
                try:
                    ev = json.loads(last_line)
                    ts = ev.get("at") or ev.get("ts") or ev.get("timestamp")
                    if ts and isinstance(ts, (int, float)):
                        last_event = now - float(ts)
                    elif isinstance(ts, str):
                        try:
                            last_event = now - datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
                        except Exception:
                            last_event = None
                except Exception:
                    last_event = None
        row["node_idle_s"] = round(last_event, 1) if last_event is not None else None
        row["node_stalled"] = last_event is not None and last_event > NODE_STALL_SECONDS
    # ---- round plans (expectations) vs actual traces ----
    plans_root = ws / SUPERVISION_DIR / "round_plans"
    if plans_root.is_dir():
        for engine_dir in sorted(plans_root.iterdir()):
            if not engine_dir.is_dir():
                continue
            for pf in sorted(engine_dir.glob("round_*.json")):
                try:
                    plan = json.loads(pf.read_text(encoding="utf-8"))
                except Exception:
                    continue
                snap["round_plans"].append({
                    "engine": engine_dir.name, "file": str(pf),
                    "round": plan.get("round"), "mode": plan.get("mode"),
                    "goal": str(plan.get("goal") or "")[:300],
                    "flows": (plan.get("flows") or [])[:5],
                    "acceptance_criteria": (plan.get("acceptance_criteria") or [])[:5],
                    "expected_outputs": (plan.get("expected_outputs") or [])[:5],
                })
    # ---- outputs: outbound messages / pdf ----
    out_root = ws / "state/application/outbound"
    if out_root.is_dir():
        for inst_dir in sorted(out_root.iterdir()):
            files = list((inst_dir).glob("*.json")) if inst_dir.is_dir() else []
            if not files:
                continue
            latest = max(files, key=lambda p: p.stat().st_mtime)
            try:
                payload = json.loads(latest.read_text(encoding="utf-8"))
            except Exception:
                payload = {}
            snap["outputs"].setdefault(inst_dir.name, {
                "message_count": len(files),
                "latest_delivery_state": payload.get("delivery_state"),
                "latest_text_delivered": payload.get("text_delivered"),
                "latest_content": str(payload.get("content") or "")[:200],
                "latest_ts": payload.get("created_at"),
            })
    return snap


def _make_ctx(ws: Path, args) -> Any:
    """Supervisor ctx adapter follows the workspace agent config (backend /
    model / provider) exactly like the runtime, so the outer monitor uses the
    same backend as the inner worker (e.g. ollama_lite) instead of always
    DirectAdapter. Falls back to DirectAdapter only when no agent config
    exists."""
    from types import SimpleNamespace
    import json as _json
    from partner.adapters.adapter import create_adapter

    def _agent_cfg():
        p = Path(str(ws)).expanduser().resolve()
        if p.name == "instances":
            p = p.parent.parent
        for rel in ("config/partner_config.json", "partner_config.json",
                    "00_config/partner_config.json"):
            try:
                data = _json.loads((p / rel).read_text(encoding="utf-8"))
                if isinstance(data.get("agent"), dict):
                    return dict(data["agent"])
            except (OSError, TypeError, ValueError):
                continue
        return {}

    agent = _agent_cfg()
    backend = str(agent.get("backend") or "direct")
    # (2026-10-19) 监督判断（judge/compose）输入大、要求快：27B 实测 475s+
    # 超时导致 monitor_judge failed、环不产出。独立监督模型优先取
    # PARTNER_OLLAMA_SUPERVISOR_MODEL（qwen3:8b + think:false），未设时回退
    # agent.model。worker 认知仍用 config 的 27B，互不影响。
    model = os.environ.get("PARTNER_OLLAMA_SUPERVISOR_MODEL") or agent.get("model")
    provider = agent.get("provider")
    try:
        adapter = create_adapter(backend, str(ws), model=model, provider=provider)
    except TypeError:
        adapter = create_adapter(backend, str(ws))

    ctx = SimpleNamespace()
    ctx.workspace = str(ws)
    ctx.workspace_root = str(ws)
    ctx.project_id = "supervision"
    ctx.instance_id = "supervisor"
    ctx.job_id = ""
    ctx.channel = "qq"
    ctx.sender_id = str(args.recipient or "")
    ctx.intake_instance_id = "supervisor"
    ctx.adapter = adapter
    ctx.event_deadline = time.monotonic() + 540
    ctx.request = "supervisor periodic live scan"
    return ctx


def _dispatch(ws: Path, value: dict[str, Any], args) -> dict[str, Any]:
    """Dispatch fixes: auto_fix -> repair job; else -> notes pending. No LLM here.
    (2026-10-25, 问题79) improvements（软改进建议）一律记 pending note，不派发
    repair job——供下一轮 round_plan 消费，避免监督抢内层执行资源。
    """
    from partner.mind_lab.notes import NoteStore
    store = NoteStore(ws)
    problems = value.get("problems") or []
    improvements = value.get("improvements") or []
    dispatched: dict[str, Any] = {"repair_jobs": [], "pending_notes": []}
    control = {}
    try:
        control = json.loads((ws / SUPERVISION_DIR / "supervisor_control.json").read_text(encoding="utf-8"))
    except Exception:
        control = {}
    if control.get("action") == "stop":
        return {**dispatched, "suppressed": "supervisor_control stop"}
    # (2026-10-19) dispatch-side dedup: a problem target handled (repair
    # submitted / pending noted) within REPORT_WINDOW must not be handled
    # again — the same failure must not spawn a repair-job or pending-note
    # every scan.  Only mark after a successful dispatch so a failed attempt
    # is retried next scan.
    reported = _load_reported(ws)
    now = time.time()
    for p in problems:
        severity = str(p.get("severity") or "minor")
        auto = bool(p.get("auto_fix"))
        target = str(p.get("target") or "unknown")
        sig = target[:24]
        first = reported.get(sig)
        if sig and first and (now - first) < REPORT_WINDOW:
            continue  # already handled within the window
        # recursion guard: never repair a job that is itself a supervisor repair
        if target.startswith("job_") and auto:
            hit = next((j for j in (value.get("_jobs") or []) if j.get("job_id") == target), None)
            if hit and hit.get("supervisor_scan"):
                continue
        if auto:
            try:
                from partner.application.submit_client import SubmitPayload, submit
                instance = str(args.instance or "01")
                rid = "sup" + str(int(time.time() * 1000))
                payload = SubmitPayload(
                    instance=instance,
                    sender_id="system_supervisor",
                    sender_name="system_supervisor",
                    message=(
                        "【监督发现并自动派发修复】\n"
                        f"问题（{severity}）：{target}\n{p.get('diagnosis', '')}\n"
                        f"建议修复：{p.get('fix', '')}\n"
                        f"证据：{p.get('evidence', '')[:400]}\n"
                        "请按自进化流程：定位根因 → 修复 → 测试 → 验证后晋升，完成后用户可读总结。"),
                    project_id=None,
                    mode="self_improvement",
                    reply_to="qq",
                    conversation_id=None,
                    scope=None,
                    request_id=rid,
                    recipient_ref=f"inst{instance}_{args.recipient or ''}" if args.recipient else f"inst{instance}",
                    constraints_file=None,
                    execution_constraints={
                        "evolution_apply": True, "supervisor_scan": True,
                        "notification_mode": "standard",
                    },
                    subject_allowed_instances=[instance],
                    direct_answer=False,
                )
                res = submit(payload, str(ws))
                if res.get("job_id"):
                    reported[sig] = now
                    _save_reported(ws, reported)
                dispatched["repair_jobs"].append({
                    "problem": target, "severity": severity, "job_id": res.get("job_id"),
                })
            except Exception as exc:  # noqa: BLE001
                dispatched["repair_jobs"].append({
                    "problem": target, "severity": severity,
                    "error": f"submit failed: {str(exc)[:200]}",
                })
        else:
            try:
                # (2026-10-19) pending notes require gap + trigger_signal by
                # notes schema; fill them from the problem so the outer loop
                # can later re-trigger when the gap closes.
                note = store.append("pending", {
                    "content": f"[supervisor:{severity}:{target}] {p.get('diagnosis', '')} — 建议：{p.get('fix', '')}（证据：{p.get('evidence', '')[:300]}）",
                    "source": f"supervisor_scan@{time.strftime('%Y-%m-%dT%H:%M:%S')}",
                    "gap": str(p.get("diagnosis") or p.get("fix") or "待补充资料/方案")[:240],
                    "trigger_signal": f"用户确认或相关证据出现后：{str(p.get('fix') or '重新评估该问题')[:160]}",
                    "confidence": 0.7,
                })
                if note.get("id"):
                    reported[sig] = now
                    _save_reported(ws, reported)
                dispatched["pending_notes"].append({"problem": target, "note_id": note.get("id")})
            except Exception as exc:  # noqa: BLE001
                dispatched["pending_notes"].append({"problem": target, "error": str(exc)[:200]})
    # (2026-10-25, 问题79) improvements 软改进通道：不派发 repair job，记 pending
    # note（gap=改进点、trigger_signal=下一轮规划时消费），供 round_plan 读取。
    for imp in improvements:
        if not isinstance(imp, dict):
            continue
        target = str(imp.get("target") or "unknown")
        what = str(imp.get("what") or "")
        if not what:
            continue
        sig = ("improve:" + target)[:24]
        first = reported.get(sig)
        if sig and first and (now - first) < REPORT_WINDOW:
            continue
        try:
            note = store.append("pending", {
                "content": f"[supervisor-improvement:{target}] {what} — {str(imp.get('suggestion') or '')}",
                "source": f"supervisor_scan@{time.strftime('%Y-%m-%dT%H:%M:%S')}",
                "gap": f"改进点（软）：{what}（{str(imp.get('why') or '')[:160]}）",
                "trigger_signal": "下一轮 round_plan 规划时消费该改进建议并决定是否纳入本轮",
                "confidence": 0.6,
            })
            if note.get("id"):
                reported[sig] = now
                _save_reported(ws, reported)
            dispatched["pending_notes"].append({"problem": f"improve:{target}", "note_id": note.get("id")})
        except Exception as exc:  # noqa: BLE001
            dispatched["pending_notes"].append({"problem": f"improve:{target}", "error": str(exc)[:200]})
    return dispatched


def _write_report(ws: Path, value: dict[str, Any], dispatched: dict[str, Any], args) -> Path:
    report_dir = ws / SUPERVISION_DIR / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / f"scan_{time.strftime('%Y%m%d%H%M%S')}.json"
    payload = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "problems": value.get("problems") or [],
        "summary": value.get("summary", ""),
        "dispatched": dispatched,
        "model_usage": value.get("model_usage") or {},
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _record_issues(ws: Path, value: dict[str, Any], dispatched: dict[str, Any],
                   args) -> Path:
    """Durable issue ledger at state/supervision/issues.md (temp.md style).

    Records every problem surfaced by this scan (quality gate + LLM judge),
    the dispatch outcome (repair job id / pending note id), and later scans
    annotate the ledger when a repair job reaches a terminal state.  This gives
    the outer loop the same "问题 → 预期 → 怎么改 → 修改状态 → 改后真实效果"
    paper trail that docs/temp.md provides for human-driven fixes.
    """
    path = ws / ISSUES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    problems = value.get("problems") or []
    if not problems and not dispatched.get("repair_jobs"):
        return path
    ts = time.strftime("%Y-%m-%d %H:%M")
    lines: list[str] = []
    for p in problems:
        sig = str(p.get("target") or "unknown")[:24]
        lines.append(f"## 监督问题{time.strftime('%m%d%H%M')}（{ts}）{sig}——待处理")
        lines.append(f"**严重级**：{p.get('severity')}；**自动修复**：{bool(p.get('auto_fix'))}")
        lines.append(f"**证据**：{p.get('evidence') or ''}")
        lines.append(f"**诊断**：{p.get('diagnosis') or ''}")
        lines.append(f"**建议修复**：{p.get('fix') or ''}")
        disp = next((d for d in (dispatched.get('repair_jobs') or [])
                     if d.get('problem') == p.get('target')), None)
        if disp:
            lines.append(f"**修改状态**：🔵 已派发修复 job={disp.get('job_id') or disp.get('error')}")
        else:
            pn = next((n for n in (dispatched.get('pending_notes') or [])
                       if n.get('problem') == p.get('target')), None)
            lines.append(f"**修改状态**：🟡 已记 pending note={pn.get('note_id') if pn else '未派发'}")
        lines.append("**改后真实效果**：待验证\n")
    if lines:
        try:
            with path.open("a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        except Exception as exc:  # noqa: BLE001
            print(f"[supervisor] issues ledger append failed: {exc}", file=sys.stderr)
    return path


def _annotate_repair_outcomes(ws: Path, snapshot: dict[str, Any]) -> None:
    """Annotate issues.md with terminal states of dispatched repair jobs."""
    path = ws / ISSUES_FILE
    if not path.exists():
        return
    jobs = snapshot.get("jobs") or []
    done = {str(j.get("job_id") or ""): j for j in jobs
            if j.get("status") in ("completed", "failed")}
    if not done:
        return
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return
    changed = False
    for jid, j in done.items():
        needle = f"job={jid}"
        if needle in text and f"✅ {jid}" not in text and f"❌ {jid}" not in text:
            mark = "✅ 修复验证完成" if j.get("status") == "completed" else "❌ 修复失败"
            err = str(j.get("error") or "")[:160]
            text = text.replace(
                f"**修改状态**：🔵 已派发修复 job={jid}",
                f"**修改状态**：{mark}（job={jid}{'：' + err if err else ''}）")
            # 标题状态同步：待处理 -> 已修复/已失败
            text = re.sub(
                r'^(## 监督问题\d+（.*?）.*?)——待处理$',
                lambda m: m.group(1) + ("——✅ 已修复" if j.get("status") == "completed" else "——❌ 修复失败"),
                text, count=1, flags=re.M)
            changed = True
    if changed:
        try:
            path.write_text(text, encoding="utf-8")
        except Exception:
            pass


def _dispatch_and_finish(ws: Path, value: dict[str, Any], args) -> None:
    """Dispatch + record + report for deterministic-only paths (no LLM judge)."""
    dispatched = _dispatch(ws, value, args)
    _record_issues(ws, value, dispatched, args)
    _write_report(ws, value, dispatched, args)


def _deliver_report(ws: Path, value: dict[str, Any], dispatched: dict[str, Any], args) -> None:
    """Deliver a user-readable report to QQ via the outbound queue."""
    problems = value.get("problems") or []
    if not problems:
        return
    instance = str(args.instance or "01")
    recipient = str(args.recipient or "")
    if not recipient:
        return
    lines = ["【Partner 监督简报】"]
    if value.get("summary"):
        lines.append(str(value["summary"])[:600])
    if dispatched.get("repair_jobs"):
        lines.append("已自动派发修复：" + "、".join(str(j.get("job_id") or j.get("problem")) for j in dispatched["repair_jobs"][:4]))
    if dispatched.get("pending_notes"):
        lines.append("已记录待确认问题 " + str(len(dispatched["pending_notes"])) + " 条（你确认后我再动）")
    if not (dispatched.get("repair_jobs") or dispatched.get("pending_notes")):
        lines.append("本轮无需派发修复。")
    content = "\n".join(lines)
    try:
        target_dir = ws / "state/application/outbound" / instance
        target_dir.mkdir(parents=True, exist_ok=True)
        job_id = f"supervisor_{time.strftime('%Y%m%d%H%M%S')}"
        target = target_dir / f"{job_id}.json"
        payload = {
            "schema_version": 2,
            "job_id": job_id,
            "to_user": recipient,
            "content": content,
            "image_artifacts": [],
            "pdf_artifacts": [],
            "text_delivered": False,
            "delivery_state": "queued",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, target)
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, help="global workspace root")
    parser.add_argument("--instance", default="01", help="QQ-bound instance used for reporting/dispatch")
    parser.add_argument("--recipient", default="", help="QQ openid to receive reports (empty = no report)")
    parser.add_argument("--expectations-hint", default="", help="optional short baseline summary")
    args = parser.parse_args()
    ws = _ws(args)
    from partner.events.supervision import monitor_judge, monitor_compose
    ctx = _make_ctx(ws, args)

    # (问题50/143) 外层动态资源治理：每轮 scan 开头识别本地资源（CPU/内存/
    # ollama 活跃度/jobs 深度），输出 recommended_workers 与 ollama 内存治理建议，
    # 供 worker_autoscaler 与 dashboard 消费。失败不影响监督主流程。
    # (问题53) 模型驻留治理执行：驻留超限时主动卸载多余模型（低风险可逆，
    # 文件保留、下次调用冷加载恢复；只卸载非最近活跃模型，防止多模型挤爆内存）。
    try:
        from partner.runtime.resource_governor import decide as resource_decide
        _gov = resource_decide()
        _unload = _gov.get("model_unload_candidates") or []
        if _unload:
            _unloaded = []
            for _m in _unload[:2]:
                try:
                    import urllib.request as _ur
                    _req = _ur.Request("http://<ip>:11434/api/stop",
                                       data=json.dumps({"model": _m}).encode("utf-8"),
                                       headers={"Content-Type": "application/json"},
                                       method="POST")
                    with _ur.urlopen(_req, timeout=15) as _resp:
                        _code = _resp.status
                    _unloaded.append(f"{_m}({_code})")
                    print(f"[supervisor] residency unload {_m}: {_code}", file=sys.stderr)
                except Exception as _exc:  # noqa: BLE001
                    print(f"[supervisor] residency unload {_m} failed: {_exc}", file=sys.stderr)
            if _unloaded:
                try:
                    _gpath = ws / "state/resource_governance.json"
                    _g = json.loads(_gpath.read_text(encoding="utf-8"))
                    _g["last_unload"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                         "models": _unloaded}
                    _gpath.write_text(json.dumps(_g, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        print(f"[supervisor] resource governor failed (non-fatal): {exc}", file=sys.stderr)

    cursors = _load_cursors(ws)
    incremental, cursors = _collect_incremental_events(ws, cursors, instance=str(args.instance or ""))
    snapshot = _collect_snapshot(ws, instance=str(args.instance or ""))
    # (2026-10-25, 问题77) 确定性质量门：受理回执重复/PDF 附件缺失/消息与
    # 产物矛盾——硬事实直接产出 problems（不依赖 LLM 发现），证据摘要同时
    # 喂给 monitor_judge 做细化与分级。修复派发复用既有 _dispatch(auto_fix)。
    quality = _quality_gate(ws, str(args.instance or "01"), incremental)
    _annotate_repair_outcomes(ws, snapshot)
    if quality.get("problems"):
        print(f"[supervisor] quality gate: {len(quality['problems'])} problems "
              f"({[str(p.get('target'))[:30] for p in quality['problems']]})", file=sys.stderr)
    # ---- realtime fast path: nothing new since last scan -> zero LLM ----
    # (2026-10-19) With a 60s loop, most scans see no new events.  Skipping
    # the LLM keeps ollama slots for the inner workers while the outer ring
    # still reacts to real changes within seconds.  We still judge when a
    # running job exists and no scan ran for 300s (stall detection).
    key_events = _has_terminal_events(incremental) or any(
        str(ev.get("status") or "") in ("completed", "failed") for ev in incremental)
    last_judge = _last_judge_ts(ws)
    # (问题49-4) running 判定与 worker lease 口径统一：job status running/waiting
    # 或 lease 未过期（worker 已认领、job status 尚未刷 new）都算在运行。
    _now_ts = time.time()
    running_jobs = []
    for j in (snapshot.get("jobs") or []):
        if j.get("status") in ("running", "waiting"):
            running_jobs.append(j)
            continue
        try:
            exp = j.get("lease_expiry") or ""
            if exp and datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp() > _now_ts:
                running_jobs.append(j)
        except Exception:  # noqa: BLE001
            pass
    # (2026-10-20) 执行让路（ollama lane）：本地单 27b 串行推理，job 运行期间
    # 监督 judge 与 worker 执行调用争抢同一模型，实测同窗口
    # supervise_monitor_judge 与 round_plan/project_plan_propose 双双
    # 120-491s 硬超时。running 期间只消费增量游标、不调 LLM；job 终态
    # （key_events）与空闲期照常 judge——stall 检测由 worker 节点看门狗兜底。
    running_silence_too_long = bool(incremental) and (
        time.time() - _last_report_ts(ws)) > RUNNING_SILENCE_AFTER_S
    if running_jobs and not key_events and not running_silence_too_long:
        # (2026-10-25, 问题83m) 轮开始信号（确定性、零 LLM）：job 运行期间
        # judge 让路会导致用户看不到"第N轮何时开始"。此处直接读最新轮计划，
        # 未发过该轮开始消息时立即投递一条简短的轮开始汇报（复用 monitor 通道），
        # 让消息有"第1轮受理→第2轮开始→…→最终总结"的完整叙事线。
        try:
            _rs = _round_start_detect(ws, snapshot)
            if _rs:
                _rs_msgs, _rs_key = _rs
                _deliver_monitor_messages(ws, _rs_msgs, args, force=True)
                _mark_round_start(ws, _rs_key)
                print(f"[supervisor] round-start message queued: {_rs_msgs[0][:60]}", file=sys.stderr)
        except Exception as _exc:  # noqa: BLE001
            print(f"[supervisor] round-start detect failed: {_exc}", file=sys.stderr)
        # (2026-10-25, 问题77) 质量门发现问题时不因执行让路而跳过 judge 派发：
        # 确定性硬事实（双回执/PDF 缺失）不需要 LLM 判断，直接走派发链路。
        if quality.get("problems"):
            print("[supervisor] quality gate problems present, bypass ollama-lane skip "
                  "(deterministic facts, no LLM needed)", file=sys.stderr)
            value = {"updates": [], "problems": list(quality["problems"]),
                     "summary": f"质量门发现 {len(quality['problems'])} 个投递/产物问题，直接派发修复",
                     "message_plan": {"should_send": True,
                                      "reason": "质量门发现确定性质量问题",
                                      "urgency": "high",
                                      "points": [f"发现：{p['target']}" for p in quality["problems"]]},
                     "_jobs": snapshot.get("jobs") or []}
            _save_cursors(ws, cursors)
            _dispatch_and_finish(ws, value, args)
            return 0
        _save_cursors(ws, cursors)
        print("[supervisor] job running, routine judge deferred (ollama lane)", file=sys.stderr)
        return 0
    if not incremental and not running_jobs:
        if quality.get("problems"):
            print("[supervisor] quality gate problems present, bypass no-activity skip "
                  "(deterministic facts, no LLM needed)", file=sys.stderr)
            value = {"updates": [], "problems": list(quality["problems"]),
                     "summary": f"质量门发现 {len(quality['problems'])} 个投递/产物问题，直接派发修复",
                     "message_plan": {"should_send": True,
                                      "reason": "质量门发现确定性质量问题",
                                      "urgency": "high",
                                      "points": [f"发现：{p['target']}" for p in quality["problems"]]},
                     "_jobs": snapshot.get("jobs") or []}
            _save_cursors(ws, cursors)
            _dispatch_and_finish(ws, value, args)
            return 0
        _save_cursors(ws, cursors)
        print("[supervisor] no new events and no running jobs, skip judge", file=sys.stderr)
        return 0
    if not key_events and (time.time() - last_judge) < 120.0:
        _save_cursors(ws, cursors)
        print("[supervisor] routine events only, judge throttled", file=sys.stderr)
        return 0
    try:
        judge = monitor_judge(ctx, {
            "incremental_events": incremental,
            "snapshot": snapshot,
            "instance": args.instance,
            "round_plans": snapshot.get("round_plans") or [],
            "quality_gate": quality,
        })
    except Exception as exc:  # noqa: BLE001
        print(f"[supervisor] monitor_judge failed: {exc}", file=sys.stderr)
        if quality.get("problems"):
            # 质量门硬事实不需要 LLM judge：直接走确定性派发
            _save_cursors(ws, cursors)
            value = {"updates": [], "problems": list(quality["problems"]),
                     "summary": f"质量门发现 {len(quality['problems'])} 个投递/产物问题（judge 失败，走确定性派发）",
                     "message_plan": {"should_send": True,
                                      "reason": "质量门发现确定性质量问题",
                                      "urgency": "high",
                                      "points": [f"发现：{p['target']}" for p in quality["problems"]]},
                     "_jobs": snapshot.get("jobs") or []}
            _dispatch_and_finish(ws, value, args)
            return 0
        _save_cursors(ws, cursors)
        return 2
    value = judge.get("semantic_output") or {"updates": [], "problems": [], "summary": ""}
    value.setdefault("updates", [])
    value.setdefault("problems", [])
    value.setdefault("summary", "")
    value["_jobs"] = snapshot.get("jobs") or []
    # (2026-10-25) 确定性质量门问题直接并入 problems（即使 judge 没报），
    # 保证硬事实一定进入派发与记录链路。
    for p in quality.get("problems") or []:
        if not any(str(p.get("target")) == str(x.get("target")) for x in value["problems"]):
            value["problems"].append(p)
    # (2026-10-19) deterministic truth gate: strip completion/PDF/filler claims
    # the incremental window does not support (judge LLM hallucinated "任务已
    # 完成…PDF已生成" while the job was still running).  Must run before
    # compose so the composed message only sees surviving facts.
    pdfs = _collect_pdf_artifacts(incremental)
    value = _evidence_gate(value, incremental, pdfs)

    # ---- compose user-facing report messages ----
    plan = value.get("message_plan") or {}
    # (2026-10-19) Trust the judge's explicit verdict; never default to
    # "send because there were events" — that was the zombie-message path
    # when judge emitted a null plan.  Terminal events are covered by force.
    msg_plan_send = plan.get("should_send")
    should_send = bool(msg_plan_send) if msg_plan_send is not None else False
    # (2026-10-19) deterministic anti-spam: drop problems/updates already told
    # to the user in recent monitor messages; only new info reaches compose.
    msg_value = _dedup_for_message(value, ws)
    messages: list[str] = []
    if should_send:
        try:
            composed = monitor_compose(ctx, {"judge": msg_value, "recent_messages": _recent_messages_text(ws)})
            messages = (composed.get("semantic_output") or {}).get("messages") or []
        except Exception as exc:  # noqa: BLE001
            print(f"[supervisor] monitor_compose failed: {exc}", file=sys.stderr)
            messages = []
    # (2026-10-19) post-compose safety net: without a real PDF artifact no
    # composed message may claim a PDF was generated / attached.
    if messages and not pdfs:
        messages = [m for m in (_strip_pdf_claims(m) for m in messages)
                    if len(m.strip()) >= 8]
    # Hard guarantee: a real terminal event (job finished / final send) or a
    # long silence with activity forces a report.  Routine activity alone no
    # longer forces one — that was the every-scan spam source.
    force = _has_terminal_events(incremental) or (
        bool(incremental) and (time.time() - _last_report_ts(ws)) > FORCE_REPORT_AFTER_S)
    if not messages and force:
        # (2026-10-19) Never fall back to the canned template: a monitor that
        # has nothing concrete to say (judge returned empty/LLM failed) must
        # stay silent instead of sending "仍在推进" noise.  Only a real judge
        # summary is worth forcing out, and it must not duplicate what was
        # already told nor contain meta-statements ("本次不发送消息").
        _s = str(value.get("summary") or "").strip()
        _recent_text = _recent_messages_text(ws)
        _meta = ("不发送", "无需汇报", "无新进展", "没有新进展", "不发消息", "无需立即", "无需处理",
                 "正在整理", "待观察", "通道确认正常", "已确认通道")
        if (_s and _s[:40] not in _recent_text
                and not any(k in _s for k in _meta)
                and _s not in ("当前无运行活动", "监控响应不可解析", "暂无新的可汇报结果")):
            messages = [_s[:220]]
    queued = _deliver_monitor_messages(ws, messages, args, force=force,
                                       pdf_artifacts=pdfs)
    if pdfs:
        print(f"[supervisor] attach pdfs: {[str(p)[-60:] for p in pdfs]}", file=sys.stderr)

    # ---- self-evolution dispatch (auto_fix -> repair job; else -> notes pending) ----
    dispatched = _dispatch(ws, value, args)
    _record_issues(ws, value, dispatched, args)   # durable issues.md ledger
    path = _write_report(ws, value, dispatched, args)
    _save_cursors(ws, cursors)
    print(f"[supervisor] monitor done: {len(incremental)} new events, "
          f"{len(value['updates'])} updates, {len(value['problems'])} problems, "
          f"queued={len(queued)}, report={path}")
    for p in value.get("problems") or []:
        print(f"  - [{p.get('severity')}] {p.get('target')}: {str(p.get('diagnosis'))[:100]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
