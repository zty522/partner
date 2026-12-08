"""Typed projections of actual request-chain terminals; never schedules work."""
from pathlib import Path
import json
from partner.runtime.action_execution import write_json
from partner.event_fabric import EventLedger


def write_request_receipts(workspace, root_event_id):
    # Lazy import: governance is a product-layer provider; this runtime module
    # (kernel layer) must not import it at module load time.
    from partner.kernel import ports as _ports
    IterationReceipt, NextAction = _ports.iteration_receipt_models()

    if not root_event_id: return
    root=Path(workspace)
    try:
        acknowledgments={row.get("job_id"): row["event_id"] for row in
            EventLedger(root).recent_summaries(limit=5000, include_audit=True)
            if row.get("event_type")=="delivery.channel_ack" and row.get("status")=="completed"}
    except Exception:
        # 回执是 best-effort 投影（本模块"never schedules work"）；投影 sync
        # 的 streams.db 若被并发写锁长时间占用（2026-10-29 实证 recent_summaries
        # BEGIN IMMEDIATE 重试耗尽 → worker 崩溃），必须降级为空 ACK 集合，
        # 绝不能让回执写入把 worker 打死。delivery_ack 另有 channel_ack 事件
        # 权威记录，回执里 ACK 缺失不影响真实投递事实。
        acknowledgments={}
    jobs=[]
    for path in (root/'state/application/jobs').glob('*.json'):
        try:
            row=json.loads(path.read_text())
        except (OSError, ValueError, TypeError):
            # A concurrent writer may replace the file mid-read; skip the
            # transient half-written record instead of crashing the worker.
            continue
        if row.get('root_event_id')==root_event_id: jobs.append(row)
    try:
        jobs.sort(key=lambda j:j.get('created_at') or '')
    except Exception:
        pass
    rounds=[j for j in jobs if j.get('flow_type')=='project_iteration']
    for index,job in enumerate(rounds):
        # (2026-10-31 机制门升级 e2e) 回执投影是 best-effort；单条 job 缺字段
        # （request/status/flow_id/job_id 等）绝不允许把 worker 主循环打死
        # （实证：write_request_receipts KeyError → worker 崩溃 → 进行中
        # pdf_report flow 悬挂 → stale reaper 收割，e2e 全链被截断）。
        try:
            _write_one_receipt(root, acknowledgments, rounds, index, job)
        except Exception:
            continue


def _write_one_receipt(root, acknowledgments, rounds, index, job):
    try:
        status = job.get('status') or ''
        if status not in ('completed', 'failed', 'cancelled'):
            return
        flow_id = job.get('flow_id')
        if not flow_id:
            return
        flow = json.loads((root / 'state/event_flows' / f"{flow_id}.json").read_text())
    except (OSError, ValueError, TypeError):
        return  # flow state missing/corrupt; receipt projection is best-effort
    try:
        verify=flow['node_outputs'].get('verify',{})
        attempted=list(dict.fromkeys(flow['completed_node_ids'] + flow.get('failed_node_ids', [])))
        if not attempted:
            return  # No Event executed; do not invent an action for the typed receipt.
        following=rounds[index+1] if index+1<len(rounds) else None
        next_actions=[]
        if following:
            fstatus={'dispatched':'queued','failed':'blocked','paused':'blocked'}.get(following.get('status',''),following.get('status',''))
            f_req=following.get('request') or (following.get('intent_contract') or {}).get('original_request') or ''
            next_actions=[NextAction(title=f_req[:300],event_type='project.action_execute',
                task_id=following.get('job_id',''),status=fstatus,
                blocked_reason=(following.get('error') or fstatus) if fstatus=='blocked' else '')]
        job_id=job.get('job_id') or ''
        goal=job.get('intent_contract',{}).get('original_request') or job.get('request') or ''
        receipt=IterationReceipt(project_id=job.get('project_id',''),iteration=index+1,
            goal=goal,
            inputs=[str(a.get('path') if isinstance(a,dict) else a) for a in job.get('attachments') or []],
            actions_executed=attempted,
            artifacts=verify.get('evidence_refs') or [],
            findings=[flow['node_outputs'].get('execute',{}).get('outcome') or job.get('error') or 'No verified business result'],
            next_actions=next_actions,stop_reason='' if next_actions else ('bounded round terminal: '+flow.get('selected_route','')),
            # ACK is separately authoritative; queue acceptance is never true here.
            delivery_confirmed=job_id in acknowledgments,receipt_id='receipt_'+job_id)
        result=receipt.to_dict()
        result.update(job_id=job_id,flow_id=flow_id,root_event_id=root_event_id,
                      business_verified=bool(verify.get('business_delta')),
                      delivery_ack_event_id=acknowledgments.get(job_id, ""),
                      delivery_ack_ledger=str(root/'state/event_fabric/summaries.jsonl'))
        write_json(root/'state/application/iteration_receipts'/f"{job_id}.json",result)
    except Exception:
        return  # single-job receipt failure never crashes the worker
