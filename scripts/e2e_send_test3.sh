#!/bin/bash
cd ~/partner
/home/os/miniconda3/bin/python - <<'PYEOF'
import sys
sys.path.insert(0, '~/partner')
from partner.application.service import PartnerApplicationService

SENDER = '676D0B2809EDED9F5EC34912E2E38FD1'
svc = PartnerApplicationService('~/partner_workspace')

tasks = [
    dict(persona='01', text='调研 qwen3 系列模型本地部署时如何控制思考模式（thinking on/off）与提升推理速度（含 num_ctx、量化、预填等）的最佳实践，整理成一份正式 PDF 报告，用清晰中文讲清楚。'),
    dict(persona='02', text='阅读今天（2026-10-19）各实例与 worker 的运行日志，总结这一天的运行情况、出现的问题和修复效果，用清晰自然的中文总结发给用户，附上关键日志证据。'),
    dict(persona='03', text='调研递归自我改进（RSI / recursive self-improvement）领域的最新论文与工程实践，结合本项目（partner）现状，输出一份可落地的改进建议清单（每条建议说明动机、做法、预期效果）。'),
]

for t in tasks:
    sub = svc.submit(
        text=t['text'],
        channel='web',
        sender_id=SENDER,
        persona_hint=t['persona'],
        intent_contract={
            'route': 'project_iteration',
            'dispatch_target': t['persona'],
            'workstream_type': 'project_research',
            'goal': [t['text']],
            'warm_reply': '收到，开始处理这个任务，完成后会把结果整理给你。',
        },
        execution_constraints={
            'max_rounds': 3,
            'action_seconds': 600,
            'evolution_apply': True,
            'evolution_cycle': True,
        },
    )
    print(f"[{t['persona']}] accepted={sub.accepted} job_id={sub.job_id} status={sub.status} route={sub.route} detail={str(sub.message)[:100]}")
PYEOF
