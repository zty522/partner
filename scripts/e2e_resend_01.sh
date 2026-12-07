#!/bin/bash
cd ~/partner
/home/os/miniconda3/bin/python - <<'PYEOF'
import sys
sys.path.insert(0, '~/partner')
from partner.application.service import PartnerApplicationService

SENDER = '676D0B2809EDED9F5EC34912E2E38FD1'
svc = PartnerApplicationService('~/partner_workspace')
text = '调研 qwen3 系列模型本地部署时如何控制思考模式（thinking on/off）与提升推理速度（含 num_ctx、量化、预填等）的最佳实践，整理成一份正式 PDF 报告，用清晰中文讲清楚。'
sub = svc.submit(
    text=text,
    channel='web',
    sender_id=SENDER,
    persona_hint='01',
    intent_contract={
        'route': 'project_iteration',
        'dispatch_target': '01',
        'workstream_type': 'project_research',
        'goal': [text],
        'warm_reply': '收到，开始调研 qwen3 本地推理最佳实践，完成后给你 PDF 报告。',
    },
    execution_constraints={
        'max_rounds': 3,
        'action_seconds': 600,
        'evolution_apply': True,
        'evolution_cycle': True,
    },
)
print(f"accepted={sub.accepted} job_id={sub.job_id} status={sub.status} route={sub.route} detail={str(sub.message)[:120]}")
PYEOF
