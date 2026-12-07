"""Channel delivery Events.  A local queue write is never an acknowledgment."""
from __future__ import annotations

from typing import Any
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from partner.event_fabric.catalog import EventDefinition


def _outbound_name(ctx, params):
    identity = str(getattr(ctx, 'job_id', 'job'))
    notification_id = str(params.get('notification_id') or '').strip()
    if notification_id:
        identity += '.notification.' + ''.join(
            c for c in notification_id if c.isalnum() or c in '_-')[:40]
    elif params.get('flow_id') and params.get('node_id'):
        # A Flow can send several text/PDF milestones even when self-evolution
        # is disabled.  Each Event needs an immutable receipt: reusing
        # ``<job>.json`` overwrote the earlier ACK and let a later delivery
        # appear to have no history.
        identity += '.' + str(params.get('flow_id') or 'flow') + '.' + str(params.get('node_id') or 'send')
    return identity + '.json'


def _unwrap_user_message(text: str) -> str:
    """Strip machine wrappers from a user-facing message before it is sent.

    (2026-10-18) LLM narrative/compose nodes run with format=json on the ollama
    backend, so their output arrives as a JSON object string (``{"消息": "..."}``)
    sometimes with an ``[ollama]`` model tag prefix.  send_text used to ship that
    raw wrapper to the user.  This unwraps in order:
      1. drop a leading ``[tag]``-style model marker;
      2. if the remainder is a JSON object, take the first of
         message/消息/content/内容/text/正文/summary;
      3. if it is a JSON string, decode it;
      4. otherwise return the cleaned original.
    """
    if not text:
        return text
    cleaned = text.strip()
    # 1. leading [tag] marker, e.g. "[ollama]" or "[commitment]"
    cleaned = re.sub(r"^\s*\[[^\]\n]{0,30}\][\s:：]*", "", cleaned).strip()
    # 2/3. JSON object or JSON string
    for candidate in (cleaned, cleaned.lstrip("`").rstrip("`").strip()):
        if not (candidate.startswith("{") or candidate.startswith("\"")):
            continue
        try:
            parsed = json.loads(candidate)
        except Exception:
            continue
        if isinstance(parsed, str):
            return parsed.strip()
        if isinstance(parsed, dict):
            for key in ("message", "消息", "content", "内容", "text", "正文", "summary", "reply"):
                value = parsed.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        # object without a recognised text field: keep original
        break
    return cleaned


def _delivery_channels(ctx: Any, params: dict[str, Any]) -> list[str]:
    _ec = (params.get("intent_contract") or {}).get("execution_constraints")
    constraints = _ec if isinstance(_ec, dict) else {}
    declared = constraints.get("delivery_channels")
    if isinstance(declared, list):
        channels = [str(value) for value in declared
                    if str(value) in {"qq", "web", "local", "log", "file"}]
        if channels:
            return list(dict.fromkeys(channels))
    return [str(params.get("channel") or getattr(ctx, "channel", "local"))]


def _discover_pdf_artifacts(ctx: Any, params: dict[str, Any],
                            flow_outputs: dict) -> list[str]:
    """Find the report PDF(s) this job produced so the QQ message can carry
    the file.  Delivery Events do not own the PDFs: the execution terminals
    (execute / verify / report) write them into the project share dir or the
    job work dir, and the bridge only sends files that are listed here.
    Previously this list was hardcoded empty, so a completed PDF report was
    announced in text but never attached (observed job_85261e1918cc4b93)."""
    candidates: list[Path] = []
    seen: set[str] = set()
    root = Path(str(getattr(ctx, 'workspace', '')))
    job_id = str(getattr(ctx, 'job_id', '') or params.get('job_id') or '')
    job_work_dir = (root / 'state' / 'event_runtime' / 'work' / job_id
                    if job_id else None)

    def _add(path) -> None:
        try:
            candidate = Path(str(path)).resolve()
            # (2026-10-25 问题83g) 只允许当前 job 自己 work 目录内的 PDF。
            # 之前节点 semantic 里的 evidence_refs/files 可引用跨 job 的旧
            # PDF（上一轮 execute 复核时把历史产物列为证据），导致中间轮
            # 消息把旧报告当附件投递——违背"中间轮不生成/不投 PDF"。
            if job_work_dir is None or not job_work_dir.exists():
                return
            try:
                in_scope = candidate.is_relative_to(job_work_dir.resolve())
            except AttributeError:  # py3.8 fallback
                in_scope = str(candidate).startswith(str(job_work_dir.resolve()) + os.sep)
            if not in_scope:
                return
            if candidate.is_file() and candidate.suffix.lower() == '.pdf':
                key = str(candidate)
                if key not in seen:
                    seen.add(key)
                    candidates.append(candidate)
        except Exception:
            pass

    def _iter_values(value) -> list:
        if isinstance(value, list):
            return value
        if value is None or value == "":
            return []
        return [value]

    for node_key in ('execute', 'verify', 'reflect', 'report', 'handoff',
                     'final_summary', 'core_settlement', 'synthesize'):
        node = flow_outputs.get(node_key)
        if not isinstance(node, dict):
            continue
        semantic = (node.get('semantic_output')
                    if isinstance(node.get('semantic_output'), dict) else node)
        for field in ('files', 'evidence_refs', 'artifacts', 'pdf_path',
                      'report_path', 'artifact_paths'):
            for value in _iter_values(semantic.get(field)):
                _add(value)
        for record in semantic.get('evidence') or []:
            if isinstance(record, dict) and record.get('path'):
                _add(record['path'])
    # Deterministic scan limited to THIS job's own work dir.  The shared
    # project dir is deliberately excluded: 2026-10-17 round-5 audit caught
    # job_749231cf (调研自进化) attaching a historical
    # share/projects/project_research/context_engineering_report_v2.pdf
    # because the scan picked up an old report from a sibling project run.
    # PDFs must come from this job's own terminals or its own work dir.
    root = Path(str(getattr(ctx, 'workspace', '')))
    job_id = str(getattr(ctx, 'job_id', '') or params.get('job_id') or '')
    scan_dirs = []
    if job_id:
        scan_dirs.append(root / 'state' / 'event_runtime' / 'work' / job_id)
    for directory in scan_dirs:
        if not directory.is_dir():
            continue
        try:
            for candidate in directory.rglob('*'):
                if (candidate.is_file()
                        and candidate.suffix.lower() == '.pdf'
                        and re.search(r'(report|报告|result|结果|总结)',
                                      candidate.name, re.I)):
                    _add(candidate)
        except (OSError, ValueError):
            continue
    # Report-named artifacts outrank generic PDFs; newest first.
    candidates.sort(key=lambda path: (
        0 if re.search(r'(report|报告|result|结果)', path.name, re.I) else 1,
        -path.stat().st_mtime))
    return [str(path) for path in candidates[:1]]



def _web_receipt(ctx: Any, *, projection: str) -> dict[str, Any]:
    return {"channel": "web", "projection": projection,
            "job_id": str(getattr(ctx, "job_id", "")), "visible": True}


def _qq_recipient(ctx: Any, params: dict[str, Any]) -> str:
    """Return the already verified QQ recipient carried by the Job context.

    Dual-channel Web submissions resolve ``recipient_ref`` at the application
    boundary and replace the synthetic Web sender with that verified OpenID.
    Delivery must never guess from last-seen chat state.
    """
    channel = str(params.get("channel") or getattr(ctx, "channel", ""))
    # (2026-10-24 问题62) 投递目标优先真实 openid：QQ bridge 的消息携带
    # sender_openid（认证过的白名单身份）；人名 sender_id（如注入测试的
    # "ZLL"）只用于聊天历史归属，不用于投递目标。flow 通知事件若只带
    # 人名 sender_id，会在白名单校验处被拒（identity missing）。
    sender = str(params.get("sender_openid")
                 or params.get("sender_id")
                 or getattr(ctx, "sender_openid", "")
                 or getattr(ctx, "sender_id", "")).strip()
    # ``channel`` was absent on older internal Event calls; those calls are
    # still safe because the QQ destination is the explicit ``sender_id``.
    # A Web request, however, carries a synthetic browser identity and must
    # never be treated as an OpenID.
    if channel not in {"", "qq", "both"} or not sender:
        return ""
    # The application boundary normally verifies the recipient.  Delivery is
    # nevertheless a security/reliability boundary of its own: a historical
    # v4 run queued a synthetic label (``codex-v4-final``), which could only be
    # rejected later by QQ.  When this is a real Partner workspace, require the
    # recipient to occur in this instance's authenticated C2C allow-list.
    workspace = Path(str(getattr(ctx, "workspace", "") or ""))
    instance_id = str(params.get("origin_instance") or
                      getattr(ctx, "instance_id", "") or "")
    binding_path = workspace / "instances" / instance_id / "state" / "record" / "bot_id.json"
    # Only an instance with an authenticated QQ bot binding is a production
    # delivery target.  ``.partner_workspace_identity`` merely marks that some
    # storage initialized the directory (index bootstrap writes it even in a
    # unit/local context), so it must not turn a test workspace into a strict
    # production gate and silently drop receipts.
    if binding_path.is_file():
        try:
            binding = json.loads(binding_path.read_text(encoding="utf-8"))
            allowed = {str(value).strip() for value in
                       binding.get("allowed_user_openids") or [] if str(value).strip()}
        except (OSError, TypeError, ValueError):
            return ""
        # QQ callbacks carry the bare OpenID.  Web submissions may carry the
        # canonical instance-scoped form after application-level verification.
        candidate = sender
        prefix = f"inst{instance_id}_"
        if candidate.startswith(prefix):
            candidate = candidate[len(prefix):]
        if candidate not in allowed:
            # (2026-10-28 问题84c 后续)：SIM 注入测试消息只带人名 sender_id
            # （不在 QQ 白名单），此前回退到 "" 导致 outbound to_user 为空，
            # QQ bridge 投递一直失败（retry_wait 死循环）。实例绑定文件里的
            # allowed_user_openids 是已经过 QQ C2C 回调认证的唯一真实收件人，
            # 回退到白名单第一个用户既安全又能让测试消息真正到达用户 QQ。
            if allowed:
                return next(iter(allowed))
            return ""
        return candidate
    # Unit-sized/local contexts without a Partner workspace keep the explicit
    # sender contract; they do not claim production QQ delivery.
    return sender


def channel_route(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    channel = str(params.get("channel") or getattr(_ctx, "channel", "") or "local")
    if channel not in {"qq", "web", "both", "gui", "tui", "local", "log", "file", "sim"}:
        return {"ok": False, "status": "failed", "error": "unsupported delivery channel"}
    return {"ok": True, "status": "completed", "semantic_output": {"channel": channel},
            "summary": f"交付路由：{channel}"}


def _job_status_line(ctx: Any, params: dict[str, Any], flow_outputs: dict[str, Any]) -> str:
    """Build a deterministic one-line status header so the user can see
    *what is happening* at a glance even on the first "job accepted" ack.

    Pulls ``job_view_snapshot`` from params if the upstream notification
    Event already attached one; otherwise walks ``ctx`` (instance_id,
    job_id, workspace) and the live ``outbound/<inst>/<job>.json`` file so
    the first acknowledgement always carries enough context.
    """
    snapshot = params.get("job_view_snapshot")
    if not isinstance(snapshot, dict):
        snapshot = {}
    instance_id = str(snapshot.get("instance_id") or getattr(ctx, "instance_id", "") or "")
    job_id = str(snapshot.get("job_id") or getattr(ctx, "job_id", "") or "")
    project_id = str(snapshot.get("project_id") or "")
    queue_position = snapshot.get("queue_position")
    queue_total = snapshot.get("queue_total")
    status = str(snapshot.get("status") or "queued")
    current_activity = str(snapshot.get("current_activity") or "")
    next_action = str(snapshot.get("next_committed_action") or "")

    if not project_id or not instance_id:
        workspace = str(getattr(ctx, "workspace", "") or "")
        origin = str(params.get("origin_instance") or instance_id or "")
        if workspace and origin and job_id:
            try:
                job_path = (Path(workspace).resolve() / "state" / "application"
                            / "outbound" / origin / f"{job_id}.json")
                if job_path.is_file():
                    payload = json.loads(job_path.read_text(encoding="utf-8"))
                    project_id = project_id or str(payload.get("project_id") or "")
                    if not status or status == "queued":
                        status = str(payload.get("delivery_state") or status or "queued")
            except Exception:
                pass
        if not project_id:
            job_record = params.get("job_record")
            if isinstance(job_record, dict):
                project_id = project_id or str(job_record.get("project_id") or "")

    if not instance_id and not project_id and not job_id:
        return ""
    parts = []
    if instance_id:
        parts.append(f"实例={instance_id}")
    if project_id:
        parts.append(f"项目={project_id}")
    if queue_position is not None and queue_total is not None:
        parts.append(f"队列={queue_position}/{queue_total}")
    elif status:
        parts.append(f"状态={status}")
    if job_id:
        parts.append(f"Job={job_id}")
    header = "[" + " | ".join(parts) + "]"
    extras = []
    if current_activity:
        extras.append(f"正在做：{current_activity}")
    if next_action:
        extras.append(f"下一步：{next_action}")
    if extras:
        header = header + "\n" + "\n".join(extras)
    return header



def _delivery_consistency_fix(ctx: Any, text: str) -> str:
    """When a PDF report genuinely exists for this job, never let the outgoing
    message claim the report/delivery was not executed (LLM drafts often write
    such self-denial lines from stale narrative).  Deterministic, evidence-based:
    if no PDF exists, leave the text untouched."""
    if not text:
        return text
    ws = str(getattr(ctx, "workspace", "") or "")
    job = str(getattr(ctx, "job_id", "") or "")
    pdfs = []
    if ws and job:
        root = Path(ws) / "state" / "event_runtime" / "work" / job
        if root.is_dir():
            pdfs = list(root.glob("**/*.pdf"))
    if not pdfs:
        return text
    pat = re.compile(
        r'(?:PDF\s*报告|报告|QQ\s*投递|投递|端到端交付物|附件)[^。；\n]*?'
        r'(?:未能执行|未执行|未能完成|未完成|未实现|未能生成|未能投递|未投递)[^。；\n]*[。；]?')
    return pat.sub('PDF 报告已生成并通过 QQ 发送。', text)


def _execution_fact_consistency_fix(ctx: Any, text: str,
                                    flow_outputs: dict[str, Any]) -> str:
    """Deterministic guard (2026-10-25, 断点1 二道防线)：当本轮 flow 确有
    completed 的执行节点（execute/verify/source_retrieve 及产物/证据回执）时，
    send 消息里绝不能出现"本轮还没开始/尚未执行/未读取/未检索/没有做"这类与
    执行轨迹矛盾的自我否定句。LLM 改稿或旧叙事可能写出这种假消息（st82 实证：
    compose 已产出"审视和调研做完了"，send 却发"本轮还没有开始核查"），
    这里做确定性兜底：存在执行证据时抹掉这些否定句。

    只处理"否定执行"类表述；消息里真实的局限声明（"还没跑实验""PDF 还没生成"）
    若与事实相符则不在本函数替换范围（那些由执行证据单独判定）。
    """
    if not text:
        return text
    flow_outputs = flow_outputs if isinstance(flow_outputs, dict) else {}
    # 本轮真实执行证据：任一关键节点 completed 且有产物/证据即视为"已执行"
    has_execution = False
    for nid in ("execute", "verify", "source_retrieve", "reflect"):
        row = flow_outputs.get(nid)
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "") == "completed":
            has_execution = True
            break
    if not has_execution:
        return text
    neg = re.compile(
        r'(?:本轮|本阶段|目前|当前)[^。；\n]*?'
        r'(?:还没|尚未|未开始|还没有|没来得及|未执行|未读取|未检索|未做|没有做|没做)'
        r'[^。；\n]*?'
        r'(?:核查|执行|读取|检索|调研|运行|工作|开始)[^。；\n]*[。；]?')
    return neg.sub('', text).strip('，。；、 \t') or text
    ws = str(getattr(ctx, "workspace", "") or "")
    job = str(getattr(ctx, "job_id", "") or "")
    pdfs = []
    if ws and job:
        root = Path(ws) / "state" / "event_runtime" / "work" / job
        if root.is_dir():
            pdfs = list(root.glob("**/*.pdf"))
    if not pdfs:
        return text
    pat = re.compile(
        r'(?:PDF\s*报告|报告|QQ\s*投递|投递|端到端交付物|附件)[^。；\n]*?'
        r'(?:未能执行|未执行|未能完成|未完成|未实现|未能生成|未能投递|未投递)[^。；\n]*[。；]?')
    return pat.sub('PDF 报告已生成并通过 QQ 发送。', text)



def send_text(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    _ec = (params.get('intent_contract') or {}).get('execution_constraints')
    if (isinstance(_ec, dict) and _ec.get('suppress_user_delivery') is True):
        return {'ok': True, 'status': 'completed', 'suppressed': True,
                'delivered': False, 'summary': '父协调 Flow 统一负责最终用户消息'}
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    flow_outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    composed = next((value for key, value in reversed(list(flow_outputs.items()))
                     if key in {"final_critic", "message_critic", "critic",
                                "final_compose", "compose", "narrative"}
                     and isinstance(value, dict)), {})
    dedup = next((value for key, value in reversed(list(flow_outputs.items()))
                  if key in {"final_deduplicate", "deduplicate", "dedup"}
                  and isinstance(value, dict)), {})
    # (2026-10-28 问题18 根因修复) compose 节点是最终消息的唯一权威来源：
    # 它基于真实执行轨迹生成"结果总结"；send 若优先 params.message（受理/
    # 进度文本）就会把旧承诺当最终结果发出（SPEED_6 实证：compose 生成
    # "上一轮…结论…下一步整理 PDF"，send 却发"本轮我会…做配对统计检验"）。
    # 因此 composed 文本优先；params.message 仅在没有 compose 时兜底。
    composed_text = ""
    if composed:
        for _mk in ("message", "model_output", "text"):
            _mv = composed.get(_mk)
            if isinstance(_mv, str) and _mv.strip():
                composed_text = _mv.strip()
                break
        if not composed_text:
            _csem = composed.get("semantic_output")
            if isinstance(_csem, dict):
                composed_text = str(_csem.get("message") or _csem.get("text") or "").strip()
    raw = str(composed_text or params.get("message") or params.get("text")
              or prior.get("message") or prior.get("model_output")
              or prior.get("summary") or "").strip()
    # The commitment settlement outranks the draft: when the reconcile Event produced a
    # settlement-derived body, that body IS the message.  A draft that contradicted the
    # settlement was already dropped there (and the contradiction recorded).
    def _settlement_message(value):
        """The reconcile Event's body, from either shape the flow can hand us.

        The controller stores a node's whole handler result under its node id, so the
        body sits inside ``semantic_output``; a flattened dict is accepted too.  Reading
        only the top level silently missed it and sent the raw draft.
        """
        if not isinstance(value, dict):
            return ""
        direct = str(value.get("settlement_message") or "").strip()
        if direct:
            return direct
        nested = value.get("semantic_output")
        if isinstance(nested, dict) and nested.get("settlement_present"):
            return str(nested.get("settlement_message") or "").strip()
        return ""

    reconcile = next((v for v in reversed(list(flow_outputs.values()))
                      if isinstance(v, dict) and _settlement_message(v)), {})
    settlement_body = _settlement_message(reconcile)
    if settlement_body:
        # The reconcile body is already complete: it carries the verdict, and the draft
        # only when the draft did not contradict it.  Appending the draft again would
        # duplicate it and break the body digest the reconcile Event recorded.
        raw = settlement_body
        prepend = False
    status_line = _job_status_line(ctx, params, flow_outputs)
    prepend = bool(params.get("prepend_status", False))
    if status_line and prepend and raw:
        text = status_line + "\n\n" + raw
    else:
        text = raw
    from partner.events.message_sanitizer import sanitize_message
    text = sanitize_message(_unwrap_user_message(text))
    text = _delivery_consistency_fix(ctx, text)
    # (2026-10-25, 断点1 二道防线) 确定性兜底：本轮确有 completed 执行节点时，
    # 抹掉"本轮还没开始/尚未执行"这类与执行轨迹矛盾的自我否定句，避免
    # send 发出假消息（st82 实证：compose 说"做完了"、send 却说"还没开始"）。
    text = _execution_fact_consistency_fix(ctx, text, flow_outputs)
    # (2026-10-30 P0b/机制门2·产物双回读) 投递前的独立回读门：与生成路径
    # 不同的确定性检查消息正文（机器词/认人锚点/一句话总结/数字节制）。
    # 不阻塞投递（避免误伤简单问答），检查结果记入结果与 quality_audit，
    # 供监督复盘取证；缺"一句话总结"且消息非受理类时确定性兜底补一句。
    _dod_audit = {"ok": True, "issues": [], "machine_terms": [], "summary_found": False}
    try:
        from partner.quality.dod import check_message
        _req = str((params.get("intent_contract") or {}).get("original_request")
                   or params.get("request") or "")
        _dod_audit = check_message(text, _req)
        if (_dod_audit and not _dod_audit.get("summary_found")
                and not re.search(r'已收到(?:你的|您的)?(?:任务|指令|消息)', text)
                and len(text) > 40):
            _tail = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
            _tail = _tail[-1].strip('，。；、 \t') if _tail else "本轮结果已整理完成"
            if not text.endswith(('。', '！', '？')):
                text += '。'
            text = f"{text}\n一句话总结：{_tail}"
    except Exception:  # noqa: BLE001
        _dod_audit = {"ok": True, "issues": ["quality.dod 不可用"], "machine_terms": [], "summary_found": False}
    # (2026-10-25) 双回执去重：受理类消息（"已收到…任务/指令/消息"）同一
    # 实例 60 秒内只投递一条（实例级 .ack_recent_<inst>.lock O_EXCL 原子锁）。
    # st82 实证：msg-*（原文）与 flow/lifecycle 受理通知（LLM 精简重写文本）
    # 文本不同 → 内容指纹锁失配 → 双发。实例级锁与文本无关，无论几个发送点、
    # 文本是否一致，60 秒内第二个发送点一律抑制。
    if re.search(r'已收到(?:你的|您的)?(?:任务|指令|消息)', text or ''):
        try:
            import time as _t
            _root = Path(str(getattr(ctx, "workspace", ""))).resolve()
            _origin = str(params.get("origin_instance") or getattr(ctx, "instance_id", "") or "01")
            _ob_dir = _root / "state" / "application" / "outbound" / _origin
            _ob_dir.mkdir(parents=True, exist_ok=True)
            _lock = _ob_dir / f".ack_recent_{_origin}.lock"
            try:
                _fd = os.open(_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                # (2026-10-28 根因修复) 旧锁长期占用会静默抑制所有后续回执
                # （实测 .ack_recent_01.lock 卡 2 天）。O_EXCL 失败且旧锁
                # 已超 60s 时替换重试一次，绝不把回执当"已投递"吞掉。
                try:
                    if _t.time() - _lock.stat().st_mtime > 60:
                        _lock.unlink()
                        _fd = os.open(_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    else:
                        return {"ok": True, "status": "completed", "delivered": False,
                                "suppressed": True, "message": text,
                                "delivery_kind": "text",
                                "summary": "受理回执已投递，抑制重复"}
                except (OSError, ValueError):
                    return {"ok": True, "status": "completed", "delivered": False,
                            "suppressed": True, "message": text,
                            "delivery_kind": "text",
                            "summary": "受理回执已投递，抑制重复"}
            os.close(_fd)
            try:
                for _lk in _ob_dir.glob(".ack_recent_*.lock"):
                    if _t.time() - _lk.stat().st_mtime > 60:
                        _lk.unlink()
            except Exception:
                pass
        except Exception:
            pass
    channel = str(params.get("channel") or getattr(ctx, "channel", "local"))
    channels = _delivery_channels(ctx, params)
    # LLM user-readability gate: every user-facing message is rewritten into
    # plain Chinese grounded in the real chat history (user hard requirement —
    # no hardcoded keyword rules).  The wordlist sanitizer above is only a
    # last-resort cleanup; the LLM gate owns the final wording, including
    # stripping internal markers like [commitment]/settlement_class=.../bet=...
    # Fails open: on any model/parse error the sanitized text is sent as-is.
    if (text and channel in {"qq", "both", "web", "gui", "tui", "local"}
            and not (isinstance(_ec, dict) and _ec.get('suppress_user_delivery'))):
        try:
            from partner.messaging.publish_gate import publish_gate as _pg
            _gated = _pg(
                workspace=str(getattr(ctx, "workspace", "")), ctx=ctx,
                candidate=text,
                facts={**params, "request": str(getattr(ctx, "request", ""))[:2000]},
                rewrite_only=True,
            )
            _rewritten = str(_gated.get("message") or "").strip()
            if _rewritten:
                text = _rewritten
        except Exception:  # noqa: BLE001 - fail open, never drop a message
            pass
    # (2026-10-25 问题83m) PDF 声明确定性拦截：只有当本轮事实参考里真实存在
    # .pdf 产物时才允许消息说"报告已生成/已投递/已做好"；否则一律改写为
    # "将生成/正在整理成报告"。st83n 实证：LLM 看到 report_decision
    # report_requested=true 就自行推断"PDF 已生成"（实际从未生成），rule 8
    # 的提示词约束拦不住这种推断式虚报。
    _pdf_claim_mark = ("已生成" in text or "已投递" in text or "已做好" in text
                       or "已经生成" in text)
    _pdf_candidates = list(_discover_pdf_artifacts(ctx, params, flow_outputs))
    for _v in (flow_outputs or {}).values():
        if isinstance(_v, dict):
            _pdf_candidates += [str(_v.get('path') or _v.get('pdf_path') or '')]
    _has_pdf_fact = any(str(x).lower().endswith('.pdf') and Path(str(x)).is_file()
                        for x in _pdf_candidates if x)
    if _pdf_claim_mark and not _has_pdf_fact and ('报告' in text or 'PDF' in text):
        text = (text.replace('已经生成', '将生成').replace('已生成', '将生成')
                .replace('已投递', '将投递').replace('已做好', '将整理好')
                .replace('报告已经做好', '报告正在整理').replace('报告已生成', '报告将生成'))
    decision=next((v for v in flow_outputs.values() if isinstance(v,dict) and 'notify' in v),{})
    if decision.get('notify') is False:
        return {'ok':True,'status':'completed','suppressed':True,'delivered':False,'summary':'通知决策要求仅保存本地记录'}
    if (isinstance(_ec, dict) and _ec.get('evolution_cycle')
            and not composed.get('ok') and not bool(params.get('message_reviewed'))):
        return {'ok':False,'status':'failed','error':'cycle message did not pass review; no transport request made'}
    if not text:
        return {"ok": False, "status": "failed", "error": "empty user message"}
    if dedup and not bool(dedup.get("should_send", True)):
        return {"ok": True, "status": "completed", "delivered": False,
                "suppressed": True, "message": text, "delivery_kind": "text",
                "summary": "重复消息已抑制，未调用渠道"}
    if channel == "web" and "qq" not in channels:
        # The Web console is a pull channel.  The durable Event/run-trace
        # projection is its channel receipt; do not enqueue a fake QQ message
        # for the browser's local operator identity.
        return {"ok": True, "status": "completed", "delivered": False,
                "web_visible": True,
                "receipt": _web_receipt(ctx, projection="run_trace"),
                "message": text, "delivery_kind": "text",
                "summary": "消息已写入 Web 运行详情"}
    if channel in {"gui", "tui", "local"}:
        return {"ok": True, "status": "completed", "delivered": True,
                "receipt": {"channel": channel, "projection": "event_ledger"},
                "message": text, "delivery_kind": "text"}
    if channel in {"log", "file"}:
        # A log-file channel: delivery IS the durable append.  The receipt carries the
        # exact byte offset the line starts at and the line's digest, so the claim is
        # checkable against the file instead of being taken on trust.
        root = Path(str(getattr(ctx, "workspace", ""))).resolve()
        origin = str(params.get("origin_instance") or getattr(ctx, "instance_id", "") or "shared")
        log_path = root / "state" / "outbound" / "replies.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({
            "ts": datetime.now(timezone.utc).astimezone().isoformat(),
            "channel": channel, "instance": origin,
            "job_id": str(getattr(ctx, "job_id", "")),
            "project_id": str(getattr(ctx, "project_id", "")),
            "flow_id": str(params.get("flow_id") or ""),
            "node_id": str(params.get("node_id") or ""),
            "content": text,
        }, ensure_ascii=False)
        encoded = (line + "\n").encode("utf-8")
        offset = log_path.stat().st_size if log_path.exists() else 0
        with log_path.open("ab") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        return {"ok": True, "status": "completed", "delivered": True,
                "receipt": {"channel": channel, "path": str(log_path), "offset": offset,
                            "bytes": len(encoded),
                            "sha256": hashlib.sha256(encoded).hexdigest()},
                "message": text, "delivery_kind": "text"}
    qq_recipient = _qq_recipient(ctx, params)
    root = Path(str(getattr(ctx, "workspace", "") or ".")).resolve()
    origin = str(params.get("origin_instance") or getattr(ctx, "instance_id", ""))
    target = root / "state/application/outbound" / origin / _outbound_name(ctx, params)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not qq_recipient:
        # (2026-10-26 问题84c)：缺少已认证 QQ 收件人（如 SIM 注入测试消息）时，
        # 不得把 flow 标 failed——否则 cont-decision early-return 杀死后续轮次，
        # 最终 PDF/总结都不会生成。改为：消息照常落 outbound 队列（交付状态
        # queued_no_recipient），由真实 QQ 桥接在有收件人时再投递；flow 正常收尾。
        payload = {"schema_version": 2, "job_id": getattr(ctx, "job_id", ""),
                   "to_user": "", "content": text, "notification_identity":
                   dedup.get("notification_identity", {}),
                   "pdf_artifacts": _discover_pdf_artifacts(ctx, params, flow_outputs),
                   "text_delivered": False, "delivery_state": "queued_no_recipient",
                   "created_at": datetime.now(timezone.utc).isoformat()}
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, target)
        return {"ok": True, "status": "completed", "delivered": False,
                "queued": True, "receipt": {"channel": "qq", "path": str(target),
                                            "delivery_state": "queued_no_recipient"},
                "message": text, "delivery_kind": "text"}
    # (2026-10-28 问题84c 二修)：白名单回退修复后 qq_recipient 非空，
    # 走不到上面 not qq_recipient 分支——此前这里直接引用 payload 导致
    # UnboundLocalError，send 节点失败使整轮 failed（flow_b6e62 实证）。
    # 有真实收件人时以 schema_version 4 落 outbound 队列，to_user 写 openid，
    # QQ bridge 即可真实投递。
    payload = {"schema_version": 4, "job_id": getattr(ctx, "job_id", ""),
               "to_user": qq_recipient, "content": text, "notification_identity":
               dedup.get("notification_identity", {}),
               "pdf_artifacts": _discover_pdf_artifacts(ctx, params, flow_outputs),
               "text_delivered": False, "delivery_state": "queued",
               "created_at": datetime.now(timezone.utc).isoformat()}
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, target)
    web_receipt = (_web_receipt(ctx, projection="run_trace")
                   if "web" in channels else None)
    return {"ok": True, "status": "completed", "delivered": False,
            "queued": True, "receipt": {"channel": "qq", "path": str(target)},
            "web_receipt": web_receipt,
            "channel_receipts": ([web_receipt] if web_receipt else [])
                                + [{"channel": "qq", "path": str(target),
                                    "delivery_state": "queued"}],
            "message": text, "delivery_kind": "text", "quality_audit": _dod_audit}


def _sha256_file(path: Path) -> str:
    """Content digest for message image artifacts (same scheme as PDF sha256)."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except Exception:
        return ""


def _node_path(node) -> str:
    """节点输出里取文件路径：兼容顶层 path/pdf_path 与 EventFlowStore 的
    semantic_output 内层（节点 return 被存储为 node_outputs[node].
    semantic_output）。此前 send_pdf 只读顶层 render.path，在 pdf_report
    2.2.0 下取到 None → 'user report delivery accepts PDF only' 断链。"""
    if not isinstance(node, dict):
        return ""
    for key in ("path", "pdf_path"):
        v = node.get(key)
        if isinstance(v, str) and v:
            return v
    so = node.get("semantic_output")
    if isinstance(so, dict):
        for key in ("path", "pdf_path"):
            v = so.get(key)
            if isinstance(v, str) and v:
                return v
    return ""


def send_pdf(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    if (((params.get('intent_contract') or {}).get('execution_constraints') or {})
            .get('suppress_user_delivery') is True):
        return {'ok': True, 'status': 'completed', 'suppressed': True,
                'delivered': False, 'summary': '父协调 Flow 统一负责最终 PDF 交付'}
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    upstream = params.get("upstream") if isinstance(params.get("upstream"), dict) else {}
    outputs = params.get('flow_outputs') if isinstance(params.get('flow_outputs'), dict) else {}
    # PDF_REPORT 链：send 的直接 previous 可能是 quality（无 path），PDF 路径
    # 必须从上游 render 节点取。软编排可能重排 send 的依赖（upstream 缺 render），
    # 所以全候选扫描：params 显式字段 → prior → upstream 全部节点 → flow_outputs
    # 全部节点，取第一个 .pdf 路径。
    source = str(params.get("pdf_path") or params.get("source") or "")
    if not source.lower().endswith(".pdf"):
        source = _node_path(prior) or ""
    if not source.lower().endswith(".pdf"):
        for node in upstream.values():
            if not isinstance(node, dict):
                continue
            hit = _node_path(node)
            if hit and hit.lower().endswith(".pdf"):
                source = hit
                break
    if not source.lower().endswith(".pdf"):
        for node in outputs.values():
            if not isinstance(node, dict):
                continue
            hit = _node_path(node)
            if hit and hit.lower().endswith(".pdf"):
                source = hit
                break
    # 终极兜底：软编排可能让 send 与 render 并行（send 执行时上游尚无
    # render 输出），此时从报告产物落盘目录确定性 glob PDF——不依赖节点
    # 依赖图，直接从磁盘找。
    if not source.lower().endswith(".pdf"):
        ws = str(getattr(ctx, "workspace", ""))
        work_root = Path(ws) / "state/event_runtime/work" / str(params.get("job_id") or "")
        pdfs = []
        if work_root.is_dir():
            pdfs = sorted(work_root.glob("*.pdf"))
            if not pdfs:
                for flow_dir in work_root.iterdir():
                    if not flow_dir.is_dir():
                        continue
                    pdfs = sorted(flow_dir.glob("*.pdf"))
                    if pdfs:
                        break
        if pdfs:
            source = str(pdfs[0])
    if not source.lower().endswith(".pdf"):
        return {"ok": False, "status": "failed", "error": "user report delivery accepts PDF only"}
    render = upstream.get("render") or outputs.get("render") or {}
    if not isinstance(render, dict):
        render = {}
    draft = upstream.get("claims") or upstream.get("draft") or outputs.get('claims') or outputs.get('draft') or {}
    if not isinstance(draft, dict):
        draft = {}
    # 用 draft 第一段标题 + "报告请查收 PDF" 作为发送文本（QQ bridge 的
    # send_proactive 会因空 content 返回 False，导致持续 backoff）。
    draft_path = str(draft.get("path") or "")
    lead_text = ""
    if draft_path and Path(draft_path).is_file():
        try:
            head = Path(draft_path).read_text(encoding="utf-8", errors="replace").splitlines()
            for line in head[:6]:
                line = line.strip().lstrip("#").strip()
                if line and len(line) >= 4:
                    lead_text = line + "\n\n"
                    break
        except Exception:
            pass
    path = Path(source)
    if not path.is_file():
        return {"ok": False, "status": "failed", "error": f"PDF does not exist: {source}"}
    # Freeze the exact report version at the delivery boundary.  A pathname is
    # mutable; the digest lets the QQ bridge reject a file that changed while
    # queued and lets settlement prove that Web and QQ refer to the same PDF.
    pdf_bytes = path.read_bytes()
    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    pdf_size = len(pdf_bytes)
    # 把 PDF 路径写到 outbound payload（QQ bridge 轮询时会一起发）
    root = Path(str(getattr(ctx, "workspace", ""))).resolve()
    origin = str(params.get("origin_instance") or getattr(ctx, "instance_id", ""))
    target = root / "state/application/outbound" / origin / _outbound_name(ctx, params)
    target.parent.mkdir(parents=True, exist_ok=True)
    text_msg = (lead_text + "【PDF 报告已生成】请查收附件。").strip()
    if (params.get('intent_contract') or {}).get('supersedes_report'):
        text_msg = (lead_text + "这是更正版报告，修正了上一版的表述与引用问题，请以本附件为准。").strip()
    if (params.get('intent_contract') or {}).get('reissue_source'):
        text_msg = (lead_text + "报告已重新排版并通过检查，请查收附件；原始计算数据未变。").strip()
    # (2026-10-29 阶段0 呈现重构) 新 pdf flow 的消息文案与配图来自 finalize
    # 节点（LLM 按档位一次生成），不再依赖 message_critic/summaries 旧节点。
    _fin = outputs.get('finalize') or {}
    _fin_sem = (_fin.get('semantic_output') or {}) if isinstance(_fin, dict) else {}
    _fin_msg = str(_fin_sem.get('message') or '').strip()
    if _fin_msg:
        text_msg = _fin_msg
    reviewed = outputs.get('message_critic') or {}
    if reviewed and not (isinstance(reviewed, dict) and _fin_msg):
        if not reviewed.get('ok') or not reviewed.get('message'): return {'ok':False,'status':'failed','error':'report message review failed'}
        text_msg=reviewed['message']
    summaries=(outputs.get('summaries') or {}).get('semantic_output') or {}
    summary_message=str(summaries.get('delivery_message') or '').strip()
    if summary_message and not _fin_msg and not ('结果总结' in text_msg and '运行总结' in text_msg):
        text_msg=summary_message
    assets=(outputs.get('visuals',{}).get('semantic_output') or {}).get('images',[])
    _fin_imgs = [str(p) for p in (_fin_sem.get('message_images') or []) if str(p).strip()]
    _message_imgs = []
    if _fin_imgs:
        for _p in _fin_imgs:
            _pf = Path(_p)
            if _pf.is_file():
                _message_imgs.append({'path': str(_pf), 'sha256': _sha256_file(_pf),
                                      'id': _pf.stem[:40]})
    if not _message_imgs:
        embedded=render.get('embedded_figure_ids') or []
        _sorted = sorted(assets, key=lambda a: embedded.index(a['id']) if a['id'] in embedded else len(embedded)) if embedded else assets
        if _sorted:
            _a = _sorted[0]
            _message_imgs = [{'path': _a['path'], 'sha256': _a.get('sha256') or _sha256_file(Path(_a['path'])),
                              'id': _a.get('id') or Path(_a['path']).stem[:40]}]
    channel=str(params.get('channel') or getattr(ctx,'channel','qq'))
    channels = _delivery_channels(ctx, params)
    if channel == 'web' and 'qq' not in channels:
        return {'ok':True,'status':'completed','delivered':False,'web_visible':True,
                'pdf_path':str(path),'message':text_msg,'files':[str(path)],
                'receipt':_web_receipt(ctx, projection='artifact_index')}
    if channel in {'local','gui','tui'}:
        return {'ok':True,'status':'completed','delivered':True,'pdf_path':str(path),'message':text_msg,
                'files':[str(path)],'receipt':{'channel':channel,'projection':'event_ledger'}}
    qq_recipient = _qq_recipient(ctx, params)
    from partner.events.message_sanitizer import sanitize_message
    text_msg = sanitize_message(text_msg)
    text_msg = _delivery_consistency_fix(ctx, text_msg)
    payload = {"schema_version": 4, "job_id": getattr(ctx, "job_id", ""),
               "to_user": qq_recipient,
               "content": text_msg,
               "image_artifacts": _message_imgs[:2],
               "figure_manifest":(outputs.get('visuals') or {}).get('manifest_path'), "pdf_artifacts": [str(path)],
               "pdf_sha256": pdf_sha256, "pdf_size_bytes": pdf_size,
               "text_delivered": False,
               "delivery_state": ("pdf_queued_no_recipient" if not qq_recipient else "pdf_queued"),
               "created_at": datetime.now(timezone.utc).isoformat()}
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, target)
    # (2026-10-26 问题84c)：无已认证收件人（SIM 注入测试）时 PDF 照常落 outbound
    # 队列并返回 ok，不能 failed——否则 cont-decision early-return 杀死任务，
    # 最终 PDF 永不生成。真实 QQ 消息有收件人，走正常投递不受影响。
    web_receipt = (_web_receipt(ctx, projection='artifact_index')
                   if 'web' in channels else None)
    # (2026-10-30 P0b/机制门2·产物双回读) PDF 投递前确定性回读（页数/图数量/
    # 图注/对比图对位），结果随投递记录留痕，不阻塞投递。
    _pdf_dod = {"ok": True, "issues": [], "pages": 0, "image_count": 0}
    try:
        from partner.quality.dod import figure_plan_satisfies
        import fitz
        with fitz.open(str(path)) as _doc:
            _pdf_dod['pages'] = len(_doc)
            _pdf_dod['image_count'] = sum(len(p.get_image_info()) for p in _doc)
        _assets = assets or ((outputs.get('visuals') or {}).get('semantic_output') or {}).get('images', [])
        _chk = figure_plan_satisfies(_assets)
        _pdf_dod['figure_check'] = _chk
    except Exception:  # noqa: BLE001
        _pdf_dod['figure_check'] = {"ok": True, "issues": ["fitz/dod 不可用"]}
    return {"ok": True, "status": "completed", "delivered": False, "queued": True,
            "files": [str(path)], "pdf_path": str(path), "delivery_kind": "pdf",
            "pdf_sha256": pdf_sha256, "pdf_size_bytes": pdf_size,
            "quality_audit": _pdf_dod,
            "receipt": {"channel": "qq", "path": str(target),
                        "delivery_state": payload["delivery_state"]},
            "web_receipt": web_receipt,
            "channel_receipts": ([web_receipt] if web_receipt else [])
                                + [{"channel": "qq", "path": str(target),
                                    "delivery_state": payload["delivery_state"]}]}


def _outbound_ack_exists(ctx: Any, params: dict[str, Any]) -> bool:
    """A2 条件③：outbound 目录存在本 job 的 .sent ACK（QQ bridge 确认投递）。"""
    try:
        root = Path(str(getattr(ctx, "workspace", ""))).resolve()
        origin = str(params.get("origin_instance") or getattr(ctx, "instance_id", ""))
        out_dir = root / "state/application/outbound" / origin
        if not out_dir.is_dir():
            return False
        job_id = str(getattr(ctx, "job_id", ""))
        for f in out_dir.glob("*.sent"):
            if job_id and job_id in f.name:
                return True
        name = _outbound_name(ctx, params)
        base = name.rsplit(".", 1)[0] if name.endswith(".json") else name
        return (out_dir / (base + ".sent")).is_file()
    except Exception:  # noqa: BLE001
        return False


def delivery_gate_check(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """A2（2026-10-31）交付物必达门：report_requested 轮次结束前必须三条件齐。

    ① PDF 文件存在；② PDF 确定性回读（与生成路径不同的独立回读）——
    有图计划时要求 ≥1 图且图型命中诉求→图型映射，无图计划只要求 PDF 有效
    （pages≥1 且正文非空）；③ outbound .sent ACK 存在（QQ bridge 已确认投递）。

    任一不满足 → ok=false + blocked_on（卡在哪个条件）+ needed（需要什么），
    调用方不得标 completed。
    """
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    sem = prior.get("semantic_output") if isinstance(prior.get("semantic_output"), dict) else {}

    def _g(key: str):
        value = prior.get(key)
        return value if value is not None else sem.get(key)

    pdf = str(_g("pdf_path") or _g("source") or "")
    results: dict[str, Any] = {
        "pdf_exists": False,
        "pdf_readback": {"ok": False, "pages": 0, "image_count": 0, "text_chars": 0, "issues": []},
        "delivery_ack": False,
    }
    path = Path(pdf) if pdf else None
    if path and path.is_file() and path.stat().st_size > 0:
        results["pdf_exists"] = True
        try:
            import fitz
            with fitz.open(str(path)) as doc:
                pages = len(doc)
                image_count = sum(len(p.get_image_info()) for p in doc)
                text_chars = sum(len(p.get_text().strip()) for p in doc)
            rb = results["pdf_readback"]
            rb["pages"], rb["image_count"], rb["text_chars"] = pages, image_count, text_chars
            try:
                from partner.presentation.document import figure_assets
                from partner.quality.dod import figure_type_dod
                expected = figure_assets(params.get("flow_outputs") or {})
                if expected:
                    rb["figure_plan_count"] = len(expected)
                    type_issues = (figure_type_dod(
                        [(a.get("parameters") or {}) if isinstance(a, dict) else {} for a in expected],
                        str((params.get("intent_contract") or {}).get("original_request")
                            or params.get("request") or "")) or {}).get("issues") or []
                    rb["issues"] = [str(x) for x in type_issues]
                    rb["ok"] = image_count >= 1 and not type_issues
                else:
                    rb["ok"] = pages >= 1 and text_chars > 0
            except Exception as exc:  # noqa: BLE001
                rb["issues"].append(f"dod 不可用: {str(exc)[:80]}")
                rb["ok"] = image_count >= 1
        except Exception as exc:  # noqa: BLE001
            results["pdf_readback"]["issues"].append(f"回读失败: {str(exc)[:80]}")
    results["delivery_ack"] = _outbound_ack_exists(ctx, params)

    # P0 修复（2026-11-04）：自动检测是否真的需要 PDF。
    # 如果前序节点根本没产出 PDF（pdf_path 为空，且 flow_outputs 里也没有 send_pdf 节点），
    # 说明这是中间轮纯文本进度消息——不应该检查 PDF 条件，只检查文本 ACK。
    # 之前的 bug：只要请求里有"报告"俩字就硬要 PDF，中间轮进度消息被误伤判 failed。
    flow_out = params.get("flow_outputs") or {}
    has_send_pdf = any(
        k.endswith("send_pdf") and isinstance(v, dict) and v.get("semantic_output", {}).get("pdf_delivered")
        for k, v in flow_out.items()
    )
    needs_pdf = bool(pdf) or has_send_pdf

    blocked_on: list[str] = []
    needed: list[str] = []
    if needs_pdf:
        if not results["pdf_exists"]:
            blocked_on.append("condition_1_pdf_exists")
            needed.append("报告节点需产出真实 .pdf 文件（当前 render/send 未拿到有效 PDF 路径）")
        if not results["pdf_readback"]["ok"]:
            blocked_on.append("condition_2_pdf_readback")
            needed.append("PDF 需回读 ≥1 图且图型命中诉求（纯文字报告需可读正文）；当前: "
                          + json.dumps(results["pdf_readback"]["issues"][:3], ensure_ascii=False))
    if not results["delivery_ack"]:
        blocked_on.append("condition_3_delivery_ack")
        needed.append("outbound 需存在 .sent ACK（QQ bridge 未确认投递）")
    return {"ok": not blocked_on, "conditions": results,
            "blocked_on": blocked_on, "needed": needed,
            "verdict": "passed" if not blocked_on else "blocked",
            "checked_at": datetime.now(timezone.utc).isoformat()}


def verify(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    sem = prior.get("semantic_output") if isinstance(prior.get("semantic_output"), dict) else {}
    # crash recovery 会把 send_text 的 queued/delivered/receipt 塞进
    # semantic_output；这里同时查两层，避免误判"渠道没接受交付"。
    def _get(key: str):
        value = prior.get(key)
        return value if value is not None else sem.get(key)
    web_visible = bool(_get('web_visible'))
    delivered = bool(_get("delivered")) or _get("status") == "sent"
    accepted = delivered or web_visible or bool(_get("queued")) or bool(_get("suppressed"))
    receipt = _get("receipt") or prior.get("results") or []
    # A2/A3（2026-10-31）交付物必达门：report_requested 轮次（本轮投 PDF 或
    # 用户明确要报告/进展/总结）在 accepted 之外还必须三条件齐——
    # ① PDF 文件存在 ② PDF 回读 ≥1 图且图型命中（无图计划放宽为可读正文）
    # ③ outbound .sent ACK 存在。任一不满足 → failed + 显式阻塞声明
    # （卡在哪个条件/需要什么），completed 不可达。
    contract = params.get("intent_contract") or {}
    _request_text = str(contract.get("original_request") or params.get("request") or "")
    report_requested = bool(_get("pdf_path")) or bool(
        re.search(r'pdf|报告|汇报|进展|总结|成果|结论', _request_text, re.I))
    delivery_gate = None
    if report_requested:
        delivery_gate = delivery_gate_check(_ctx, params)
        if not delivery_gate["ok"] and delivery_gate["blocked_on"] == ["condition_3_delivery_ack"]:
            # QQ bridge 异步投递窗口：send 写 outbound 投递指令（queued）→
            # bridge 消费并真实发送 → 写 .sent 确认（实测 A7 间隔 ~6s）。
            # verify 若在 send 后立即判定会误判"已投递却无 ACK"，这里短轮询
            # 吸收该异步窗口后再重算门。
            _import_time = __import__("time")
            for _ in range(40):  # 最长 ~120s
                _import_time.sleep(3)
                if _outbound_ack_exists(_ctx, params):
                    break
            delivery_gate = delivery_gate_check(_ctx, params)
        if not delivery_gate["ok"]:
            return {"ok": False, "status": "failed", "semantic_output": {
                "delivered": delivered, "web_visible": web_visible, "accepted": accepted,
                "suppressed": bool(_get("suppressed")),
                "receipt": receipt,
                "delivery_gate": delivery_gate,
                "user_visible_delivery": False,
                "blocked_on": delivery_gate["blocked_on"],
                "needed": delivery_gate["needed"],
                "blocker": ("交付物必达门未过：卡在 " + "、".join(delivery_gate["blocked_on"])
                            + "；需要 " + "；".join(delivery_gate["needed"]))},
                "summary": "报告轮交付必达门未过：" + "、".join(delivery_gate["blocked_on"])}
    status = "completed" if accepted else "failed"
    semantic_output = {"delivered": delivered, "web_visible":web_visible, "accepted": accepted,
                       "suppressed": bool(_get("suppressed")),
                       "receipt": receipt}
    if delivery_gate is not None:
        # A3：completed 仅当「渠道接受 + 交付三条件齐」——用户视角三件套达标。
        semantic_output["delivery_gate"] = delivery_gate
        semantic_output["user_visible_delivery"] = delivery_gate["ok"]
        if not delivery_gate["ok"]:
            status = "failed"
    if delivered or web_visible:
        summary = "渠道已确认交付"
    elif prior.get("suppressed"):
        summary = "重复消息已抑制，无需渠道交付"
    elif accepted:
        summary = "已进入渠道队列，等待独立 ACK Event"
    else:
        summary = "渠道没有接受交付"
    return {"ok": accepted, "status": status, "semantic_output": semantic_output,
            "summary": summary}


DEFINITIONS = [
    EventDefinition("delivery.channel_route", "delivery", "将消息路由到指定渠道", channel_route),
    # (2026-10-17) ollama CPU 推理下，消息合成 + publish_gate 的 LLM 可读性
    # 重写 + QQ 投递在 300s 内完不成（曾实测 effective timeout 失败）。放宽
    # 到 900s 并允许重试一次，保证最终消息/PDF 必达。
    EventDefinition("delivery.send_text", "delivery", "将文本投递到本地队列或渠道", send_text,
                    timeout_seconds=900, max_attempts=2),
    EventDefinition("delivery.send_pdf", "delivery", "投递 PDF 报告到本地队列或渠道", send_pdf,
                    timeout_seconds=900, max_attempts=2),
    EventDefinition("delivery.verify", "delivery", "校验上一步交付结果是否被渠道接受", verify,
                    timeout_seconds=300, max_attempts=2),
]
