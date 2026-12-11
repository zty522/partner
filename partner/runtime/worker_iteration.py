"""EventWorker mixin: worker_iteration (split 2026-12-10).

Methods moved verbatim out of ``partner/runtime/event_worker.py``; the
assembled class is unchanged.
"""
from __future__ import annotations
import asyncio
import fcntl
import hashlib
import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from partner.event_fabric import EventFlowController, EventFlowStore, EventLedger, EventSummary, EventRunResult, build_catalog
from partner.event_fabric.runner import EventFlowRunner
from partner.kernel.jobs import JobRecord

from partner.runtime.candidate_rounds import (candidate_request, planned_flows,
                                              selector_request)
from partner.runtime.worker_support import (
    EventContext, _SCHEDULER_DISABLE_VALUES, _agent_config,
    _file_sha256, _has_live_other_lease, _is_placeholder_job, _root,
    _scheduler_mode_enabled,
)


def _attachment_excerpt(path: Any, max_chars: int = 3000) -> str:
    """Best-effort text excerpt for an uploaded attachment (docx/txt/md)."""

    import re
    import zipfile

    try:
        target = Path(str(path)).expanduser()
        if not target.is_file() or target.stat().st_size > 20_000_000:
            return ""
        suffix = target.suffix.lower()
        if suffix == ".docx":
            with zipfile.ZipFile(target) as archive:
                xml = archive.read("word/document.xml").decode("utf-8", "replace")
            text = re.sub(r"<[^>]+>", " ", xml)
            text = re.sub(r"\s+", " ", text)
        elif suffix in {".txt", ".md", ".markdown", ".csv", ".json"}:
            text = target.read_text(encoding="utf-8", errors="replace")
        else:
            return ""
        return text.strip()[:max_chars]
    except Exception:  # noqa: BLE001 - attachment excerpt is optional context
        return ""


def _root_attachments(workspace: Any, root_event_id: str,
                      existing: Any = None) -> list:
    """Attachments from any job in the same root chain (the user uploads once)."""

    import glob
    import json as _json

    rows = []
    seen = set()
    for item in list(existing or []):
        key = str(item.get("path") if isinstance(item, dict) else item or "")
        if key and key not in seen:
            seen.add(key)
            rows.append(item)
    if not root_event_id:
        return rows
    root = Path(str(workspace)) / "state/application/jobs"
    for path in glob.glob(str(root / "job_*.json")):
        try:
            record = _json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(record.get("root_event_id") or "") != str(root_event_id):
            continue
        for item in record.get("attachments") or []:
            key = str(item.get("path") if isinstance(item, dict) else item or "")
            if key and key not in seen:
                seen.add(key)
                rows.append(item)
    return rows[:10]


logger = logging.getLogger("partner.runtime.event_worker")


class IterationMixin:
    """EventWorker methods for worker_iteration."""

    def _maybe_start_report(self, job: JobRecord, *, supersedes_report: str = '',
                            revision_source: str = '', review_feedback: str = '',
                            reissue_source: str = '') -> str | None:
        """仅在显式要求 PDF 时调用：enqueue 一个 PDF_REPORT job
        （report_decide → draft → pdf_render）。

        单入口设计中 complete 只收尾、不自动出 PDF；调用方
        ``_maybe_continue_iteration`` 已用 ``_explicit_pdf_requested`` 把关
        （intent_contract.execution_constraints.report_pdf is True 或
        mode == "report"）。"""
        import uuid
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        try:
            flow = self.store.load(job.flow_id)
        except Exception:
            return
        # (2026-10-25, 问题83m) 幂等：同一 root_event 下已有 active pdf_report
        # job（queued/running/dispatched/pending）时不再重复创建——保证最终轮
        # 只产出一份 PDF，杜绝"PDF 乱序/重复投递"（手动重放曾创建两个同型 job）。
        try:
            from partner.kernel import storage as _storage
            for prev in _storage.related_jobs(self.root, job.root_event_id):
                if prev.get('flow_type') == 'pdf_report' and prev.get('status') in (
                        'queued', 'running', 'dispatched', 'pending'):
                    return None
        except Exception:
            pass
        # 显式要求 PDF 是硬条件：用户/调用方明确要报告时不被内部
        # report_decision / report_policy 否决；只有在非显式调用（历史
        # 路径）时才退回 report_decision / report_policy 兜底。
        explicit_pdf = self._explicit_pdf_requested(job)
        try:
            rd = (flow.node_outputs or {}).get('report_decision') or {}
            rd_sem = rd.get('semantic_output') if isinstance(rd.get('semantic_output'), dict) else None
        except Exception:
            rd_sem = None
        if not explicit_pdf:
            if rd_sem is not None:
                if rd_sem.get('report_requested') is not True:
                    return None
            elif job.report_policy == 'none':
                return None
        # 从已完成的 project_iteration flow 收集证据文件
        evidence = [str(a.get("path") if isinstance(a, dict) else a) for a in job.attachments]
        inherited_evidence = []
        evidence_ids = {}
        figure_manifest = ""
        if supersedes_report:
            prior_report = self._load_job(self.jobs_dir / f'{supersedes_report}.json')
            if prior_report:
                # Revision feedback is additional evidence, not a replacement
                # for sources supporting the already verified original text.
                prior_contract = prior_report.intent_contract or {}
                inherited_evidence = list(prior_contract.get('evidence_refs') or [])
                evidence.extend(inherited_evidence)
                try:
                    previous_outputs = self.store.load(prior_report.flow_id).node_outputs
                    previous_sources = previous_outputs.get('sources', {})
                    figure_manifest = previous_outputs.get('visuals',{}).get('manifest_path','')
                    if figure_manifest and Path(figure_manifest).is_file():
                        for asset in json.loads(Path(figure_manifest).read_text()).get('images',[]):
                            evidence.extend(r['path'] for r in asset['sources'])
                    evidence_ids = {row['path']:row['evidence_id'] for row in
                        previous_sources.get('semantic_output', {}).get('sources', [])}
                except (OSError, ValueError, KeyError):
                    pass
        try:
            for value in flow.node_outputs.values():
                if not isinstance(value, dict):
                    continue
                sem = value.get("semantic_output") if isinstance(value.get("semantic_output"), dict) else {}
                evidence.extend(str(x) for x in (
                    value.get("evidence_refs") or value.get("files")
                    or sem.get("evidence_refs") or sem.get("files") or []))
        except Exception:
            pass
        # 若该 job 下挂了子 flow（cycle / improvement 子任务），PDF 证据必须
        # 包含子 flow 的产物，否则报告只反映主 flow 的检索结果，与消息内容
        # （子 flow 的学习/改进结论）不一致。
        try:
            child_ids = [str(s.get('child_flow_id')) for s in (job.suspended_flows or [])
                         if s.get('child_flow_id')]
            for cid in child_ids:
                if not cid:
                    continue
                cf = self.store.load(cid)
                for value in (cf.node_outputs or {}).values():
                    if not isinstance(value, dict):
                        continue
                    sem = value.get("semantic_output") if isinstance(value.get("semantic_output"), dict) else {}
                    evidence.extend(str(x) for x in (
                        value.get("evidence_refs") or value.get("files")
                        or sem.get("evidence_refs") or sem.get("files") or []))
        except Exception:
            pass
        # The latest verified result is the report's primary evidence. Historical
        # experiments remain indexed, but must not crowd or silently redefine it.
        primary_paths = set(evidence)
        prior_verified = []
        from partner.kernel import storage as _storage
        for previous_record in _storage.related_jobs(self.root,job.root_event_id):
            previous_job = _storage.build_jobrecord(previous_record)
            if (previous_job and previous_job.root_event_id == job.root_event_id
                    and previous_job.flow_type == 'project_iteration' and previous_job.flow_id
                    and previous_job.updated_at and job.updated_at
                    and previous_job.updated_at <= job.updated_at):
                try:
                    previous_flow = self.store.load(previous_job.flow_id)
                    verification = previous_flow.node_outputs.get('verify', {})
                    if verification.get('business_delta'):
                        refs = verification.get('evidence_refs') or []
                        evidence.extend(refs)
                        prior_verified.append((previous_job.updated_at, refs))
                except (OSError, ValueError):
                    pass
        # (2026-10-25) 修复跨 job 证据污染：prior_verified 只能补充、不能替换
        # 当前 flow 自己产出的来源证据。此前 st75 的 PDF 因主 flow verify 无
        # business_delta 而把 primary 换成旧 job（st74）的 verify 证据，导致
        # 报告引用 4 篇旧来源、与 st75 子 flow 新检索的 3 篇 2025 论文矛盾。
        if (not flow.node_outputs.get('verify', {}).get('business_delta') and prior_verified
                and not any(str(x).endswith(('source.txt', 'source.bin')) for x in primary_paths)):
            primary_paths = set(str(a.get('path') if isinstance(a, dict) else a)
                                for a in job.attachments)
            primary_paths.update(max(prior_verified, key=lambda item:item[0])[1])
        primary_paths.update(inherited_evidence)
        # 去重 + 排除 "执行结果.md" / .tmp / 不存在的路径
        seen = set()
        filtered = []
        for x in dict.fromkeys(evidence):
            if not x or x in seen:
                continue
            seen.add(x)
            if x.endswith("执行结果.md") or x.endswith(".tmp"):
                continue
            if not os.path.isfile(x):
                continue
            try:
                if os.path.getsize(x) == 0:
                    continue
            except OSError:
                continue
            filtered.append(x)
        indexed = []
        seen_hashes = set()
        for raw in filtered:
            with open(raw, 'rb') as handle:
                digest = _file_sha256(handle)
            indexed.append({'path':raw, 'sha256':digest,
                            'role':'primary' if raw in primary_paths else 'historical'})
        priorities={'.json':0,'.csv':1,'.py':2,'.md':3,'.txt':3,'.smi':4,'.sdf':4,'.png':5,'.jpg':5}
        evidence=[]
        for row in sorted(indexed, key=lambda r:priorities.get(Path(r['path']).suffix.lower(),6)):
            if row['role'] != 'primary':continue
            if row['sha256'] in seen_hashes:continue
            seen_hashes.add(row['sha256'])
            evidence.append(row['path'])
            if len(evidence)>=40:break
        context_refs = [doc['path'] for item in (flow.node_outputs.get('inspect', {}).get('semantic_output', {}).get('local_input_context') or [])
                        for doc in item.get('documents', []) if doc.get('path')]
        if supersedes_report and prior_report:
            context_refs.extend(prior_contract.get('context_refs') or [])
        report_job = JobRecord(
            job_id=f"job_{uuid.uuid4().hex[:16]}",
            project_id=job.project_id, title=job.title,
            request=(f"【生成报告】项目「{job.project_id}」本次有界运行已结束。"
                     f"由 Event 分别生成结果总结和运行总结，整理真实结论与证据形成中文 PDF，"
                     f"并在交付消息中明确包含结果总结和运行总结。"),
            route="enqueue_work", channel=job.channel, sender_id=job.sender_id,
            persona_hint=job.persona_hint, origin_instance=job.origin_instance,
            assigned_instance=job.assigned_instance,
            intake_instance_id=job.intake_instance_id or job.assigned_instance,
            status="queued", created_at=now, updated_at=now,
            report_policy=job.report_policy,
            attachments=job.attachments,
            root_event_id=job.root_event_id,
            intent_contract={"notification_kind": "final", "force": True,
                             "source_job_id": job.job_id,
                             "execution_constraints": dict(
                                 (job.intent_contract or {}).get("execution_constraints") or {}),
                             "supersedes_report": supersedes_report,
                             "revision_source": revision_source, "review_feedback": review_feedback,
                             "reissue_source": reissue_source,
                             "evidence_ids": evidence_ids, "figure_manifest": figure_manifest,
                             "evidence_refs": evidence, "context_refs": context_refs,
                             "original_request": job.intent_contract.get("original_request") or job.request},
        )
        from partner.runtime.action_execution import write_json
        manifest = self.root/'state/application/report_evidence'/f"{report_job.job_id}.json"
        write_json(manifest, {'role':'evidence index, not a new experiment', 'files':indexed})
        report_job.intent_contract['context_refs'].append(str(manifest))
        definition = self.flows.get("pdf_report_reissue" if reissue_source else
                                    "pdf_report_revision" if revision_source else "pdf_report")
        if definition is None:
            return
        flow_state = self.controller.start(
            definition, catalog_version=self.catalog.version,
            task_id=report_job.job_id, project_id=report_job.project_id,
            instance_id=report_job.intake_instance_id,
            builtin_catalog_version=self.catalog.builtin_version,
        )
        flow_state.root_event_id = job.root_event_id
        self.store.save(flow_state)
        report_job.flow_id = flow_state.flow_id
        report_job.flow_type = flow_state.flow_type
        report_job.ready_event_ids = list(flow_state.ready_node_ids)
        self._enqueue_followup(report_job)
        return report_job.job_id

    def _enqueue_followup(self, job):
        # New work has no lease; it must be claimed independently by a worker.
        from partner.kernel import storage as _storage
        repo=_storage.job_repository(self.root)
        if repo.get_record(job.job_id):raise RuntimeError('followup already exists')
        # (2026-10-26 问题83p) 风暴熔断：同一根请求（root_event_id）下已有
        # >=2 个 failed flow 时，禁止继续排队续轮/跟进 job——failed→新job→
        # 再 failed 的无限循环会打爆 worker（实测 10-30 秒一个 project_iteration
        # 全部 failed，全因 execute 无输入）。失败 root 转为等待人工/下轮修复，
        # 而不是自动重试。
        if job.root_event_id and job.flow_type != 'pdf_report':
            # (2026-10-26 问题84c-3) pdf_report 是终态收尾 job（用户要的最终
            # PDF），不是续轮/跟进业务 job——风暴 guard 不得拦截它，否则
            # root 一旦累计 2 个 failed flow（含被幽灵回收标 failed 的空转
            # flow），用户明确要的最终 PDF 将永远无法入队（84h/84i/84j 实证
            # 丢报告的最后一块硬闸）。
            _flows_dir = self.root / 'state/event_flows'
            _failed = 0
            try:
                if _flows_dir.is_dir():
                    for _ff in _flows_dir.glob('flow_*.json'):
                        try:
                            _fs = json.loads(_ff.read_text(encoding='utf-8'))
                            if (str(_fs.get('root_event_id') or '') == job.root_event_id
                                    and _fs.get('status') == 'failed'
                                    # 幽灵 flow（无任何节点输出/无失败节点）是
                                    # 回收标记，不是真实业务失败，不计入风暴计数
                                    and (_fs.get('failed_node_ids') or [])):
                                _failed += 1
                        except (OSError, ValueError, TypeError):
                            continue
            except Exception:
                _failed = 0
            if _failed >= 2:
                logger.warning(
                    "storm guard: root %s already has %d failed flows; refuse enqueue %s",
                    job.root_event_id, _failed, job.job_id)
                return
        repo.upsert_from_record(job.to_dict(),actor='enqueue_followup',
            projection_path=self.jobs_dir/f'{job.job_id}.json')
        for item in repo.outbox_pending():
            if item['job_id']==job.job_id:repo.outbox_emit_legacy_json(item['seq'])

    def _explicit_pdf_requested(self, job: JobRecord) -> bool:
        """Whether the request explicitly asked for a PDF report.

        单入口设计（2026-12-08）：``complete`` 不再自动生成 PDF。只有调用方
        显式要求时才启动独立 pdf_report flow：
        ``execution_constraints.report_pdf is True`` 或 ``mode == "report"``。
        """
        contract = job.intent_contract or {}
        constraints = contract.get("execution_constraints")
        if isinstance(constraints, dict) and constraints.get("report_pdf") is True:
            return True
        return str(contract.get("mode") or "") == "report"

    def _enqueue_candidate_round(self, job: JobRecord, flows: list[dict],
                                 round_number: int, max_rounds: int, followup: str,
                                 prev_evidence: list[str], attachment_block: str) -> bool:
        """Fan round_plan flows out as candidate Jobs (generic, registry-validated)."""

        import uuid
        from datetime import datetime, timezone

        definitions = []
        for planned in flows:
            definition = self.flows.get(str(planned.get("flow") or ""))
            if definition is not None:
                definitions.append((planned, definition))
        if len(definitions) < 2:
            return False
        group = "candgrp_" + uuid.uuid4().hex[:12]
        original = str(job.intent_contract.get("original_request") or job.request)
        now = datetime.now(timezone.utc).isoformat()
        count = len(definitions[:3])
        for index, (planned, definition) in enumerate(definitions[:3]):
            candidate_id = f"job_{uuid.uuid4().hex[:16]}"
            request = candidate_request(
                original, round_number, index, count, planned, followup=followup,
                prev_evidence=prev_evidence, attachment_block=attachment_block)
            candidate = JobRecord(
                job_id=candidate_id, project_id=job.project_id,
                title=f"{job.title} · 候选{index + 1}", request=request,
                route="enqueue_work", channel=job.channel, sender_id=job.sender_id,
                persona_hint=job.persona_hint, origin_instance=job.origin_instance,
                assigned_instance=job.assigned_instance,
                intake_instance_id=job.intake_instance_id or job.assigned_instance,
                status="queued", created_at=now, updated_at=now,
                report_policy="none", attachments=list(job.attachments or []),
                root_event_id=job.root_event_id,
                intent_contract={
                    "original_request": original, "round": round_number,
                    "candidate_group": group, "candidate_index": index,
                    "candidate_count": count, "candidate_flow": str(planned.get("flow")),
                    "mode": "project_iteration",
                    "web_conversation_id": job.intent_contract.get("web_conversation_id") or "",
                    "web_message_id": job.intent_contract.get("web_message_id") or "",
                    "execution_constraints": dict(job.intent_contract.get("execution_constraints") or {}),
                },
            )
            flow_state = self.controller.start(
                definition, catalog_version=self.catalog.version,
                task_id=candidate.job_id, project_id=candidate.project_id,
                instance_id=candidate.intake_instance_id,
                builtin_catalog_version=self.catalog.builtin_version,
            )
            flow_state.root_event_id = job.root_event_id
            self.store.save(flow_state)
            candidate.flow_id = flow_state.flow_id
            candidate.flow_type = flow_state.flow_type
            candidate.ready_event_ids = list(flow_state.ready_node_ids)
            self._enqueue_followup(candidate)
        logger.info("candidate-round %s: fanout %s candidates group=%s",
                    job.job_id, count, group)
        return True

    def _finish_candidate_group(self, job: JobRecord) -> None:
        """When all candidates are terminal, enqueue one deterministic selector Job."""

        import hashlib
        from datetime import datetime, timezone

        from partner.kernel import storage as _storage

        contract = job.intent_contract or {}
        group = str(contract.get("candidate_group") or "")
        if not group:
            return
        rows = _storage.related_jobs(self.root, str(job.root_event_id or ""),
                                     flow_type=None) or []
        candidates = []
        selector_exists = False
        for row in rows:
            row_contract = row.get("intent_contract") if isinstance(row, dict) else {}
            row_contract = row_contract if isinstance(row_contract, dict) else {}
            if str(row_contract.get("candidate_selector_for") or "") == group:
                selector_exists = True
            if str(row_contract.get("candidate_group") or "") == group:
                candidates.append(row)
        if selector_exists or not candidates:
            return
        if any(str(row.get("status") or "") not in {"completed", "failed", "cancelled"}
               for row in candidates):
            return
        summaries = []
        for row in candidates:
            verify = {}
            summary = ""
            message = ""
            files = []
            flow_id = str(row.get("flow_id") or "")
            if flow_id:
                try:
                    child = self.store.load(flow_id)
                    outputs = child.node_outputs or {}
                    verify = dict((outputs.get("verify") or {}).get("semantic_output") or {})
                    # Candidate flows differ (active_learning has no execute/verify);
                    # collect the real report message and evidence from any node.
                    for node_id in ("send", "report", "synthesize", "handoff", "execute"):
                        node = outputs.get(node_id) or {}
                        sem = node.get("semantic_output") if isinstance(node.get("semantic_output"), dict) else {}
                        candidate_message = str(node.get("message") or sem.get("message") or "")
                        if candidate_message and not message:
                            message = candidate_message
                        candidate_summary = str(node.get("summary") or sem.get("summary") or "")
                        if candidate_summary and not summary:
                            summary = candidate_summary
                        for value in (node.get("evidence_refs") or node.get("files")
                                      or sem.get("evidence_refs") or sem.get("files") or []):
                            if str(value) not in files:
                                files.append(str(value))
                except Exception:  # noqa: BLE001 - selector can use job-level status only
                    pass
            summaries.append({"job_id": str(row.get("job_id") or ""),
                              "flow_type": str(row.get("flow_type") or ""),
                              "status": str(row.get("status") or ""),
                              "summary": summary, "message": message[:2000],
                              "files": files[:8], "verify": verify})
        original = str(contract.get("original_request") or job.request)
        round_number = int(contract.get("round") or 0)
        selector_id = "job_sel_" + hashlib.sha256(group.encode("utf-8")).hexdigest()[:16]
        repository = _storage.job_repository(self.root)
        if repository.get_record(selector_id):
            return
        now = datetime.now(timezone.utc).isoformat()
        selector = JobRecord(
            job_id=selector_id, project_id=job.project_id,
            title=f"{job.title} · 候选选择", request=selector_request(
                original, round_number, summaries),
            route="enqueue_work", channel=job.channel, sender_id=job.sender_id,
            persona_hint=job.persona_hint, origin_instance=job.origin_instance,
            assigned_instance=job.assigned_instance,
            intake_instance_id=job.intake_instance_id or job.assigned_instance,
            status="queued", created_at=now, updated_at=now,
            report_policy="none", attachments=list(job.attachments or []),
            root_event_id=job.root_event_id,
            intent_contract={
                "original_request": original, "round": round_number,
                "candidate_selector_for": group, "continuation_round": round_number,
                "web_conversation_id": contract.get("web_conversation_id") or "",
                "web_message_id": contract.get("web_message_id") or "",
                "mode": "project_iteration",
                "execution_constraints": {"max_rounds": 1},
            },
        )
        definition = self.flows.get("project_iteration")
        if definition is None:
            return
        flow_state = self.controller.start(
            definition, catalog_version=self.catalog.version,
            task_id=selector.job_id, project_id=selector.project_id,
            instance_id=selector.intake_instance_id,
            builtin_catalog_version=self.catalog.builtin_version,
        )
        flow_state.root_event_id = job.root_event_id
        self.store.save(flow_state)
        selector.flow_id = flow_state.flow_id
        selector.flow_type = flow_state.flow_type
        selector.ready_event_ids = list(flow_state.ready_node_ids)
        self._enqueue_followup(selector)
        logger.info("candidate-round %s: selector enqueued %s", group, selector_id)

    def _maybe_continue_iteration(self, job: JobRecord) -> None:
        """Cycle exit: ``continue`` enqueues one bounded round, ``complete`` wraps up.

        单入口设计（2026-12-08）：route 只保留 continue / complete 两个语义值
        （旧枚举 continue_project 等在 worker 边界归一）；所有 flow 不设
        continuation 节点，轮次是否继续统一由本出口判定。complete 只收尾出
        结果，**不再自动 enqueue pdf_report / enqueue_work 报告 job**；PDF 只在
        请求显式要求时由 ``_maybe_start_report`` 启动。
        """
        _contract = job.intent_contract if isinstance(job.intent_contract, dict) else {}
        if _contract.get("candidate_selector_for"):
            return
        if _contract.get("candidate_group"):
            if job.status in {"completed", "failed", "cancelled"}:
                self._finish_candidate_group(job)
            return
        if job.status=='failed' and job.flow_type.startswith('pdf_report'):
            from partner.runtime.wait_notifications import enqueue_report_failure
            enqueue_report_failure(self,job)
            return
        if job.status != "completed" or not self.shared_mode or job.flow_type not in {"project_iteration", "new_project", "active_learning"}:
            if job.status == "failed" and self.shared_mode and job.flow_type in {"project_iteration", "new_project", "active_learning"}:
                logger.info("cont-decision %s failed job passes gate to wrap-up", job.job_id)
            else:
                logger.warning("cont-decision early-return gate for %s: status=%s shared=%s ftype=%s",
                               job.job_id, job.status, self.shared_mode, job.flow_type)
                return
        try:
            flow = self.store.load(job.flow_id)
        except Exception as exc:
            logger.warning("cont-decision load flow %s failed: %s", job.flow_id, exc)
            return
        explicit_pdf = self._explicit_pdf_requested(job)
        if job.status == 'failed':
            # 失败也要诚实收尾：explicit PDF 才补报告，否则结束。
            if explicit_pdf:
                logger.info("cont-decision %s job-failed explicit-pdf -> start report", job.job_id)
                self._maybe_start_report(job)
            else:
                logger.info("cont-decision %s job-failed -> wrap-up (no auto report)", job.job_id)
            return
        # 旧枚举归一：只有“继续”语义才创建下一轮。
        selected = str(flow.selected_route or "")
        if selected == "continue_project":
            selected = "continue"
        if selected != "continue":
            logger.info("cont-decision %s route=%s -> complete (wrap-up, no auto report)",
                        job.job_id, flow.selected_route)
            if explicit_pdf:
                logger.info("cont-decision %s explicit-pdf -> start report", job.job_id)
                self._maybe_start_report(job)
            return
        # 证据驱动收敛兜底：route 说 continue、但 flow 没给出任何具体可执行的
        # 下一步时，不空转一轮，直接判 complete。
        next_question = ""
        next_candidates: list = []
        try:
            reflect = flow.node_outputs.get("reflect", {})
            route_out = flow.node_outputs.get("route", {})
            refl_sem = reflect.get("semantic_output", {}) if isinstance(reflect, dict) else {}
            route_sem = route_out.get("semantic_output", {}) if isinstance(route_out, dict) else {}
            next_question = str(refl_sem.get("next_question") or "")
            next_candidates = list(route_sem.get("next_event_candidates") or [])
        except Exception:
            pass
        followup = (next_candidates[0] if next_candidates else "") or next_question
        if not followup:
            logger.info("cont-decision %s route=continue but no concrete next step -> complete",
                        job.job_id)
            if explicit_pdf:
                self._maybe_start_report(job)
            return
        from partner.kernel import storage as _storage
        count = len(_storage.related_jobs(self.root, job.root_event_id))
        # Bounded iteration: default 3 rounds (tightened), config may raise it for
        # long research projects; the request budget can lower it further.
        try:
            runtime = json.loads((self.root/'config/partner_config.json').read_text()).get('runtime') or {}
            max_rounds = max(1, min(50, int(runtime.get('project_iteration_max_rounds', 3))))
        except (OSError, ValueError, TypeError):
            max_rounds = 3
        from partner.runtime.request_budget import round_limit, expired
        max_rounds = round_limit(job.intent_contract, max_rounds)
        if count >= max_rounds or expired(job.intent_contract):
            logger.info("cont-decision %s rounds=%s/%s budget_expired=%s -> complete",
                        job.job_id, count, max_rounds, expired(job.intent_contract))
            if explicit_pdf:
                self._maybe_start_report(job)
            return
        import uuid
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        # halt marker：已取消的根任务链不得再续出新 flow。
        _halt_marker = self.root / 'state/event_flows/.halted_roots' / str(job.root_event_id or '')
        try:
            if _halt_marker.exists():
                logger.info("cont-decision %s root halted -> no resurrection", job.job_id)
                return
        except Exception:
            pass
        # cancel 断链：同 root 下已有 cancelled job 时不再续轮（避免幽灵复活）。
        try:
            from partner.kernel import storage as _storage
            _jrepo = _storage.connect_existing_jobs(self.root)
            _cancelled = int(_jrepo.db_path and 0) or 0
            _conn = _jrepo.db_path and __import__('sqlite3').connect(str(_jrepo.db_path))
            if _conn is not None:
                _cancelled = _conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE root_event_id=? AND status='cancelled'",
                    (job.root_event_id,)).fetchone()[0]
                _conn.close()
        except Exception:
            _cancelled = 0
        if _cancelled:
            logger.info("cont-decision %s chain cancelled (root=%s) -> stop followup", job.job_id, job.root_event_id)
            return
        round_number = count + 1
        root_attachments = _root_attachments(self.root, str(job.root_event_id or ""),
                                             job.attachments)
        # 收集上一轮产物路径（真实证据），下一轮 request 直接列在 prompt 里。
        prev_evidence = []
        try:
            for nid in ("init", "execute", "verify", "reflect"):
                v = flow.node_outputs.get(nid, {})
                if isinstance(v, dict):
                    sem = v.get("semantic_output", {}) if isinstance(v.get("semantic_output"), dict) else {}
                    prev_evidence.extend(str(x) for x in (v.get("evidence_refs") or v.get("files")
                                                          or sem.get("evidence_refs") or sem.get("files") or []))
        except Exception:
            pass
        prev_evidence = [x for x in dict.fromkeys(prev_evidence) if x][:5]
        prev_block = ("\n上一轮已留证据（先核验再复用，失败或不适用的结果不能当成有效输入）：\n  - " +
                      "\n  - ".join(prev_evidence)) if prev_evidence else ""
        followup_block = (f"\n仲裁器提出的下一步建议（不是用户约束，可根据原始目标和实际预算修正）：{followup}" if followup else "")
        attachment_excerpt = ""
        attachment_block = ""
        if root_attachments:
            attachment_block = "\n项目附件（必须先用工具读取内容，不得忽略）：\n" + "\n".join(
                "  - " + str((row.get("path") if isinstance(row, dict) else row))
                for row in root_attachments[:5])
            excerpts = []
            for row in root_attachments[:2]:
                excerpt = _attachment_excerpt(row.get("path") if isinstance(row, dict) else row)
                if excerpt:
                    excerpts.append(excerpt)
            if excerpts:
                attachment_excerpt = "\n\n".join(excerpts)
                attachment_block += "\n\n附件内容摘要（用于确定项目主题与检索方向，仍须回读原文件核验）：\n" + attachment_excerpt
        request = (
            f"【继续迭代 · 第 {round_number}/{max_rounds} 轮 · 必须产生新证据】"
            f"原始目标：{job.intent_contract.get('original_request') or job.request}\n"
            f"项目「{job.project_id}」上一轮流程已结束，业务成败以验证回执为准。{followup_block}"
            f"{prev_block}"
            "\n【硬约束】本轮 execute 必须产生可核验的新实验数据或具体问题的解决证据，并保存到 work_dir。"
            "文件数量或改名复制不算进展；请保存可解析的数据以及可复现脚本、命令和真实指标。"
            "如果无法产出真文件（如输入不可用、缺工具），必须在 reflect 中说明失败原因，"
            "并由下一轮真正推进，禁止用 'ls / find / 探索环境' 作为有效动作。"
            + attachment_block
        )
        planned = planned_flows((flow.node_outputs or {}).get("round_plan"))
        if len(planned) >= 2 and self._enqueue_candidate_round(
                job, planned, round_number, max_rounds, followup, prev_evidence,
                attachment_block):
            return
        next_job = JobRecord(
            job_id=f"job_{uuid.uuid4().hex[:16]}",
            project_id=job.project_id, title=job.title,
            request=request,
            route="enqueue_work", channel=job.channel, sender_id=job.sender_id,
            persona_hint=job.persona_hint, origin_instance=job.origin_instance,
            assigned_instance=job.assigned_instance,
            intake_instance_id=job.intake_instance_id or job.assigned_instance,
            status="queued", created_at=now, updated_at=now,
            report_policy=job.report_policy,
            attachments=root_attachments,
            root_event_id=job.root_event_id,
            intent_contract={"original_request":job.intent_contract.get("original_request") or job.request,
                "round": round_number,
                "continuation_round": round_number,
                "web_conversation_id": job.intent_contract.get("web_conversation_id") or "",
                "web_message_id": job.intent_contract.get("web_message_id") or "",
                "attachment_excerpt": attachment_excerpt,
                # mode 显式标注续轮类型，避免 /api/jobs 把续轮 job 误投影成
                # route=enqueue_work 的报告 job。
                "mode":"project_iteration",
                "execution_constraints":dict(job.intent_contract.get('execution_constraints') or {}),
                "previous_artifact_hashes":list(set((job.intent_contract.get("previous_artifact_hashes") or []) +
                    [row.get("sha256", "") for row in (flow.node_outputs.get("verify", {}).get("semantic_output", {}).get("evidence") or [])]))},
        )
        definition = self.flows.get("project_iteration")
        flow_state = self.controller.start(
            definition, catalog_version=self.catalog.version,
            task_id=next_job.job_id, project_id=next_job.project_id,
            instance_id=next_job.intake_instance_id,
            builtin_catalog_version=self.catalog.builtin_version,
        )
        flow_state.root_event_id = job.root_event_id
        self.store.save(flow_state)
        next_job.flow_id = flow_state.flow_id
        next_job.flow_type = flow_state.flow_type
        next_job.ready_event_ids = list(flow_state.ready_node_ids)
        self._enqueue_followup(next_job)

