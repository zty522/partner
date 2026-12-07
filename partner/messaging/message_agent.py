"""MessageAgent: the instance's asynchronous inbound message thread.

Consumes the inbox, classifies each message (``chat`` / ``control`` /
``task``) with one flash model call grounded in a rich chat context, then:

- ``chat``    -> replies directly with a truthful, user-readable answer
- ``control`` -> writes a control signal for the running engine + replies
- ``task``    -> submits a job via the fast-path intent contract + replies

The thread never blocks the QQ event loop; it runs inside the instance
process alongside the bridge.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from pathlib import Path

from .inbox import read_pending, mark_done, bump_retry
from .control import write_control
from .chat_context import chat_context
from .attachments import materialise_attachments

logger = logging.getLogger(__name__)

CLASSIFY_SYSTEM = (
    "你是 Partner 的消息分拣员。用户正在与一个连续运行的自主代理对话：代理既在执行长任务，"
    "也能与你交流。请对用户消息分类（只输出 JSON）：\n"
    "字段：intent（chat|control|task）、reply（给用户的回复，普通中文，见各分支要求）、"
    "reason（一句话理由）、task_payload（仅 intent=task 时，见下）。\n"
    "分类规则：\n"
    "- chat：闲聊、问候、感谢、问进展/问状态/问最近做了什么、无明确新任务指令的普通交流。"
    "reply 直接给出完整自然的回答（3-8 句），要真实：根据下方运行记录回答，计划不等于完成，未知不猜；优先说具体内容与意义。\n"
    "- control：明确要求停止、暂停、继续、切换方向、调整当前运行、要求只回复不执行等控制指令。"
    "kind 取 stop|pause|resume|direct 之一，value 写用户具体要求。\n"
    "- task：明确的执行请求——读取/分析某个链接、图片、文档，推进项目，跑自进化/主动学习等。\n"
    "  task 必须额外输出 complexity：simple|complex。\n"
    "  * complexity=simple：知识型请求，凭模型自身知识即可一次性直接回答完成——介绍/解释/概念对比/"
    "总结已有知识/简单问答，不需要检索最新外部资料、不需要执行落盘、不需要多步迭代。"
    "此时 reply 必须直接给出完整答案正文（3-10 句，像正常对话一样把问题答清楚），不要写"
    "『收到，正在处理』这类占位。\n"
    "  * complexity=complex：需要检索最新文献/需要真实执行落盘/需要多轮验证/需要操作外部资源/"
    "用户明确要『最新进展、某年论文、PDF 报告、真实检索』或消息含链接需读取——一律 complex，"
    "reply 写 1-2 句 warm_reply 告诉用户接下来做什么。\n"
    "  task_payload 字段：dispatch_target（project_iteration 或已有项目名或 content_read_reply 目标）、"
    "goal（≤4 项，每项一句话）、constraints（仅原文明示约束）、success_criteria（≤4 项）、"
    "workstream_type（project_research|active_learning|self_improvement|mixed）、"
    "warm_reply（1-2 句告诉用户接下来做什么，不承诺未确定结果，不报内部ID/文件名/哈希）、"
    "report_policy（none|milestone|final，默认 milestone）。\n"
    "回复真实性铁律：不得声称已完成新实验/已读取内容，除非运行记录证明；不得编造事实。"
    "用户可读性：不要用『结算/判断/边界/event/flow/job_id』等机器词；直接说人话。"
)


def _as_attachment_list(raw) -> list:
    """Inbox files may carry attachments as a JSON string or a list."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
            return value if isinstance(value, list) else []
        except (TypeError, ValueError):
            return []
    return []


class MessageAgent:
    """One asynchronous consumer of the instance inbox."""

    # (2026-10-19) 消息处理失败保留重试，连续失败超过该次数才放弃并标记 done
    MAX_INBOX_RETRY = 3

    def __init__(
        self,
        root: str,
        *,
        instance_id: str = "01",
        workspace: str | None = None,
        adapter=None,
        reply_sender=None,
        poll_seconds: float = 2.0,
        enabled: bool = True,
    ):
        self.root = Path(root).resolve()
        # Instance workspace is where chat history lives (instances/01/state);
        # root is the global partner workspace (jobs/inbox/control/service).
        self.workspace = Path(workspace).resolve() if workspace else self.root
        self.instance_id = str(instance_id)
        self.adapter = adapter
        self.reply_sender = reply_sender  # callable(sender_id, content) -> bool
        self.poll_seconds = float(poll_seconds)
        self.enabled = enabled
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stats = {"processed": 0, "chat": 0, "control": 0, "task": 0,
                       "quick_task": 0, "errors": 0}

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> threading.Thread:
        if self._thread and self._thread.is_alive():
            return self._thread
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name=f"message-agent-{self.instance_id}"
        )
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_seconds):
            if not self.enabled:
                continue
            try:
                self.run_once()
            except Exception:  # noqa: BLE001
                self._stats["errors"] += 1
                time.sleep(1.0)

    # ---------------------------------------------------------------- processing
    def run_once(self) -> int:
        """Process all pending inbox messages; return processed count."""
        messages = read_pending(self.root, persona_hint=self.instance_id)
        if not messages:
            return 0
        for msg in messages:
            try:
                self._process(msg)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[msg-process] EXC=%s at msg=%s", exc, str(msg.get("msg_id") or "")[:40])
                self._stats["errors"] += 1
                # (2026-10-19) 失败消息不再直接标记完成：bump_retry 保留消息，
                # 下次扫描重试；连续 MAX_INBOX_RETRY 次仍失败才放弃并记录，
                # 避免瞬时故障（LLM 超时/网关抖动）把用户消息悄悄吃掉。
                retry = bump_retry(self.root, str(msg.get("msg_id") or ""))
                if retry >= MAX_INBOX_RETRY:
                    mark_done(self.root, str(msg.get("msg_id") or ""),
                              outcome="error", detail=f"{type(exc).__name__}: {exc}")
                else:
                    time.sleep(2.0)
        return len(messages)

    def _process(self, msg: dict) -> None:
        sender_id = str(msg.get("sender_id") or "")
        # (2026-10-22) 投递目标优先真实 openid：自写 inbox 测试消息的 sender_id
        # 可能是人名（"ZLL"），QQ bot 的 reply_sender 只认 openid；用错目标
        # 会静默丢回执。聊天历史归属仍用 sender_id，两者分离。
        recipient_id = str(msg.get("sender_openid") or msg.get("sender_id") or "")
        # (2026-10-22) 兼容 text/content 两种字段：真实 QQ 桥接写 text，
        # 注入测试可能只写 content；缺任一都补全，避免分类时 text 为空
        # 导致 LLM 忙时的 marker 兜底失效（任务被误判闲聊）。
        text = str(msg.get("text") or msg.get("content") or "")
        attachments = _as_attachment_list(msg.get("attachments"))
        msg_id = str(msg.get("msg_id") or "")
        self._stats["processed"] += 1
        logger.info("[msg] start msg=%s text=%s", msg_id[:24], text[:40])

        # Materialise attachments (download docs/images; keep URLs for retrieve).
        work_dir = self.root / "state/application/inbound_work" / msg_id
        materialised = materialise_attachments(self.root, attachments, work_dir=work_dir)
        logger.info("[msg] materialise_ok n=%d", len(materialised))
        for entry in materialised:
            if entry.get("material") == "text" and entry.get("text"):
                text = (text + "\n\n[附件内容]\n" + entry["text"]).strip()
            elif entry.get("material") == "image":
                text = (text + f"\n\n[附件图片：{entry.get('name')}]").strip()

        context = chat_context(
            self.root, chat_workspace=self.workspace,
            persona_hint=self.instance_id, sender_id=sender_id,
            request=text, attachments=materialised,
        )
        logger.info("[msg] context_ok chars=%d", len(str(context)))
        classification = self._classify(text, context, attachments=materialised)
        intent = str(classification.get("intent") or "chat")
        reply = str(classification.get("reply") or "").strip()
        logger.info("[msg] classify_ok intent=%s reason=%s", intent, str(classification.get("reason") or "")[:60])

        if intent == "control":
            payload = classification.get("payload") or {}
            write_control(self.root, kind=str(payload.get("kind") or "pause"),
                value=str(payload.get("value") or text)[:2000],
                reason=str(classification.get("reason") or "")[:1000],
                user=sender_id, persona_hint=self.instance_id,
            )
            self._stats["control"] += 1
            self._send(recipient_id, reply or "好的，已按你的要求调整。")
            mark_done(self.root, msg_id, outcome="control", detail=reply)
            return

        if intent == "task":
            payload = classification.get("payload") or {}
            complexity = str(payload.get("complexity") or classification.get("complexity") or "complex").lower()
            # (2026-10-25) 简单任务快路径：分类 LLM 已直接在 reply 给出完整答案，
            # 不建 job、不走 flow，像网页版 LLM 一样即时回复（低开销、高成功率）。
            # 复杂任务（检索/执行/落盘/多轮）才走 project_iteration flow。
            if complexity == "simple":
                self._stats["quick_task"] += 1
                answer = reply or "这个问题我可以直接回答：目前没有额外信息比模型已有知识更可靠，先按现有理解给你。"
                logger.info("[msg] quick_task complexity=simple")
                self._send(recipient_id, answer)
                mark_done(self.root, msg_id, outcome="quick_task", detail=answer[:300])
                return
            submitted = self._submit_task(text, classification, sender_id=sender_id, msg=msg)
            self._stats["task"] += 1
            logger.info("[msg] submit_ok submitted=%s", str(submitted)[:80])
            # (2026-10-22) 受理回执必须即时可见：submit 成功也立即发一条
            # "已收到"到 QQ（recipient=openid）。Double-receipt fix 只防
            # "同一 acceptance 重复发"；这里与 flow 后期 compose 的总结消息
            # 内容不同，不会重复——用户期望"发消息→QQ 立即可见确认"。
            # reply_sender 失败时 _send 会降级入 outbound，由 bridge 重试投递。
            self._send(recipient_id, submitted or reply or "已收到，正在处理。")
            mark_done(self.root, msg_id, outcome="task", detail=str(submitted or reply or "task"))
            return

        # chat
        self._stats["chat"] += 1
        if not reply or "PARTNER_AGENT_STILL_RUNNING_OR_UNAVAILABLE" in reply:
            reply = "收到。"
        self._send(recipient_id, reply or "收到。")
        mark_done(self.root, msg_id, outcome="chat", detail=reply)

    def _classify(self, text: str, context: dict, *, attachments: list[dict]) -> dict:
        """One flash model call; deterministic JSON contract."""
        if self.adapter is None:
            return {"intent": "task", "reply": "", "reason": "no_adapter",
                    "payload": {"dispatch_target": "project_iteration",
                                "goal": [text[:500]], "workstream_type": "project_research",
                                "warm_reply": "收到，正在处理。"}}
        prompt = (
            CLASSIFY_SYSTEM
            + "\n\n当前实例正在运行的上下文（真实只读记录）：\n"
            + json.dumps(context, ensure_ascii=False)[:16000]
            + "\n\n用户消息原文=" + json.dumps(text, ensure_ascii=False)[:4000]
            + "\n附件=" + json.dumps(
                [{"kind": a.get("kind"), "name": a.get("name"), "material": a.get("material")}
                 for a in attachments], ensure_ascii=False)[:2000]
            + "\n只输出 JSON。"
        )
        try:
            raw = self.adapter.chat(prompt, purpose="message_classify")
            logger.info("[classify] adapter=%s raw_head=%s", type(self.adapter).__name__, str(raw)[:80])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[classify] adapter=%s EXC=%s", type(self.adapter).__name__, exc)
            return {"intent": "task", "reply": "", "reason": f"classify_error:{exc}",
                    "payload": {"dispatch_target": "project_iteration",
                                "goal": [text[:500]], "workstream_type": "project_research",
                                "warm_reply": "收到，正在处理。"}}
        # (2026-10-19) classify 原始响应落盘，便于诊断本地模型分类不稳定
        try:
            _log_path = Path(self.root) / "state/logs/message_classify.jsonl"
            _log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(_log_path, "a", encoding="utf-8") as _f:
                _f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
                                     "msg_id": str(msg_id) if False else "",
                                     "text": text[:200], "raw": raw[:2000]},
                                    ensure_ascii=False) + "\n")
        except Exception:
            pass
        return self._parse_classification(raw, text)

    @staticmethod
    def _parse_classification(raw: str, text: str) -> dict:
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            # strip code fences then retry once
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("```", 2)[1] if "```" in cleaned[3:] else cleaned
            try:
                value = json.loads(cleaned)
            except (TypeError, ValueError):
                value = {}
        intent = str(value.get("intent") or "")
        # (2026-10-22) qwen 本地分类偶尔把明确任务误判 chat；当原文含强任务词时
        # 即使 LLM 返回合法 chat 也强制升级 task，防止"调研/论文/PDF"石沉大海。
        if intent not in {"chat", "control", "task"}:
            intent = "task" if any(
                marker in text for marker in (
                    "http://", "https://", "读取", "分析", "看看", "跑", "自进化", "学习",
                    # (2026-10-19) 科研任务高频词：qwen 本地模型分类输出不稳定时，
                    # 这些词直接判定 task，避免"调研/整理报告"被误判为 chat。
                    "调研", "研究", "整理", "报告", "论文", "pdf", "PDF", "arXiv",
                    "最新进展", "总结", "归纳", "对比", "搜集", "检索", "找",
                )
            ) else "chat"
        elif intent == "chat" and any(
            marker in text for marker in (
                "调研", "论文", "PDF", "pdf", "报告", "最新进展", "检索", "搜集",
                "arXiv", "整理", "分析", "总结", "对比", "研究",
            )
        ):
            intent = "task"
        try:
            import logging as _log
            _log.getLogger("partner.messaging").warning(
                "[classify-parse] intent=%s has_marker=%s text=%s raw=%s",
                intent,
                any(m in text for m in ("调研", "论文", "PDF", "报告", "总结")),
                str(text)[:60].replace("\n", "\\n"),
                str(raw)[:200].replace("\n", "\\n"),
            )
        except Exception:
            pass
        payload = value.get("task_payload")
        if not isinstance(payload, dict):
            payload = {}
        # (2026-10-25) 简单任务快路径：complexity 可在顶层或 task_payload 内输出；
        # 默认 complex（走 flow），只有 LLM 明确判 simple 才快答，避免误伤复杂任务。
        complexity = str(payload.get("complexity") or value.get("complexity") or "complex").lower()
        if complexity not in {"simple", "complex"}:
            complexity = "complex"
        if isinstance(payload, dict):
            payload["complexity"] = complexity
        return {
            "intent": intent,
            "reply": str(value.get("reply") or "").strip(),
            "reason": str(value.get("reason") or "").strip(),
            "complexity": complexity,
            "payload": payload,
        }

    # ---------------------------------------------------------------- actions
    def _submit_task(self, text: str, classification: dict, *, sender_id: str, msg: dict) -> str:
        """Fast-path submission with the classification contract; the
        intent tri-passes are skipped inside submit() when intent_contract
        is provided."""
        payload = dict(classification.get("payload") or {})
        # Heuristic: an explicit http(s) link with a "read / look at" intent
        # routes to content_read_reply via workstream_type=active_learning
        # (service.py selects that flow when user_urls present).
        if ("http://" in text or "https://" in text) and not payload.get("dispatch_target"):
            payload["workstream_type"] = str(payload.get("workstream_type") or "active_learning")
        contract = {
            "route": "project_iteration",
            "dispatch_target": str(payload.get("dispatch_target") or "project_iteration"),
            "goal": list(payload.get("goal") or [text[:500]]),
            "constraints": list(payload.get("constraints") or []),
            "success_criteria": list(payload.get("success_criteria") or []),
            "workstream_type": str(payload.get("workstream_type") or "project_research"),
            "warm_reply": str(payload.get("warm_reply") or "收到，正在处理。"),
            "report_policy": str(payload.get("report_policy") or "milestone"),
            "original_request": text,
        }
        try:
            from partner.application.service import PartnerApplicationService
            service = PartnerApplicationService(self.root)
            submission = service.submit(
                text=text,
                channel="qq",
                sender_id=sender_id,
                sender_name=str(msg.get("sender_name") or "用户"),
                persona_hint=self.instance_id,
                attachments=[a.get("path") or a.get("url")
                             for a in _as_attachment_list(msg.get("attachments"))
                             if (a.get("path") or a.get("url"))],
                intent_contract=contract,
            )
            if getattr(submission, "accepted", False):
                return str(submission.message or contract["warm_reply"])
            return str(getattr(submission, "message", "") or contract["warm_reply"])
        except Exception as exc:  # noqa: BLE001
            return f"收到，但任务提交失败：{type(exc).__name__}: {exc}"[:300]

    def _send(self, sender_id: str, content: str) -> bool:
        if not content:
            return False
        # (2026-10-25, st82 实证) 受理回执单例闸：与 delivery.send_text 用
        # 同一把**实例级** .ack_recent_<inst>.lock（60s 过期，与消息文本无关）。
        # message_agent 直发"已收到"回执与 flow/lifecycle 受理通知并发时只
        # 有一方通过（此前文本指纹锁因两路文本不同失配而双发）。
        if re.search(r'已收到(?:你的|您的)?(?:任务|指令|消息)', content):
            try:
                _ob_dir = Path(self.root) / 'state/application/outbound' / self.instance_id
                _ob_dir.mkdir(parents=True, exist_ok=True)
                _lock = _ob_dir / f".ack_recent_{self.instance_id}.lock"
                try:
                    _fd = os.open(_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    # (2026-10-28 根因修复) 旧锁长期占用会静默吞掉所有后续
                    # "已收到"回执（实测 .ack_recent_01.lock 卡 2 天，回执全部
                    # 丢失且不入 outbound）。O_EXCL 失败时若旧锁已超 60s 则
                    # 替换重试一次，绝不静默丢弃。
                    try:
                        if time.time() - _lock.stat().st_mtime > 60:
                            _lock.unlink()
                            _fd = os.open(_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                        else:
                            return False
                    except (OSError, ValueError):
                        return False
                os.close(_fd)
                try:
                    for _lk in _ob_dir.glob('.ack_recent_*.lock'):
                        if time.time() - _lk.stat().st_mtime > 60:
                            _lk.unlink()
                except Exception:
                    pass
            except Exception:
                pass
        if self.reply_sender is not None:
            try:
                ok = bool(self.reply_sender(sender_id, content))
            except Exception:  # noqa: BLE001
                ok = False
            # (2026-10-22) 回执不再静默丢失：reply_sender 失败（token 失效/
            # 目标 openid 无效/网络断）时降级入 outbound 队列，由 bridge
            # poller 重试投递，保证用户 QQ 至少能等到一条可见消息。
            if ok:
                return True
        # Fallback: enqueue outbound text so the bridge poller delivers it.
        try:
            from partner.application.service import PartnerApplicationService
            service = PartnerApplicationService(self.root)
            service._enqueue_outbound_text(
                job_id=f"msg-{int(time.time() * 1000)}",
                sender_id=sender_id, content=content,
                persona_hint=self.instance_id, project_id="",
            )
            return True
        except Exception:  # noqa: BLE001
            return False


__all__ = ["MessageAgent", "CLASSIFY_SYSTEM"]
