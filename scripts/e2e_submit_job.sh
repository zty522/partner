#!/bin/bash
cd ~/partner
/home/os/miniconda3/bin/python - <<'PYEOF'
import sys, json
sys.path.insert(0, '~/partner')
from partner.index.job_repository import init
repo = init('~/partner_workspace')
# 取消 02 实例的 job（recipient 错）
for jid in ['job_8db0c29051914b51']:
    p = f'~/partner_workspace/state/application/jobs/{jid}.json'
    j = json.load(open(p))
    j['status'] = 'cancelled'; j['cancel_requested'] = 1
    json.dump(j, open(p, 'w'), ensure_ascii=False, indent=1)
    repo.upsert_from_record(j, actor='MainAgent.wrong_recipient', owner=None, projection_path=p)
    print('cancelled:', jid)

# 用 01 实例重新提交（用户 openid 在 01 allow-list）
from partner.application.service import PartnerApplicationService
svc = PartnerApplicationService('~/partner_workspace')
request = '去 arXiv 上找 2-3 篇关于 agent 长期记忆和笔记管理的论文，认真读，看看有哪些方法可以借鉴来改进我们的笔记系统，提炼出可证伪的改进想法并落地执行，最后给出总结和 PDF 报告。'
sub = svc.submit(
    text=request,
    channel='web',
    sender_id='676D0B2809EDED9F5EC34912E2E38FD1',
    persona_hint='01',
    intent_contract={
        'route': 'project_iteration',
        'dispatch_target': '01',
        'workstream_type': 'project_research',
        'goal': [request],
        'warm_reply': '收到，正在整理笔记管理论文并提炼可落地改进。',
    },
    execution_constraints={
        'max_rounds': 3,
        'action_seconds': 600,
        'evolution_apply': True,
        'evolution_cycle': True,
    },
)
print('SUBMISSION ok:', sub.ok)
print('job_id:', sub.job_id)
print('status:', sub.status)
print('detail:', str(sub.detail)[:80])
PYEOF
