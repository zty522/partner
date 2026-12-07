#!/bin/bash
# (2026-10-23, 问题53) 统一模型配置来源：deploy.sh 生成 llm_env.sh，消灭各处硬编码 env。
source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true

cd ~/partner
PY=/home/os/miniconda3/bin/python
WS=~/partner_workspace
# 启动 worker slot0（带 ollama env）
# (2026-10-19) 幂等入口：start_worker_slot.sh 检查 slot 是否已在跑，避免双拉
bash /home/os/partner_scripts/start_worker_slot.sh 0 >> "$WS/shared-0/worker.out.log" 2>&1 &
echo "worker slot0 start requested (idempotent)"
sleep 4
echo "=== submit 任务（01 承载 arXiv 调研） ==="
"$PY" - <<'PYEOF'
import sys, json
sys.path.insert(0, '~/partner')
from partner.application import PartnerApplicationService
svc = PartnerApplicationService('~/partner_workspace')
request = '调研 Agent 长期记忆与笔记管理的 arXiv 最新论文（找 2-3 篇真实的、近期的），精读并提炼其中可以借鉴到 Partner 的设计想法（比如记忆分层、笔记触发、上下文注入），给出可证伪的改进想法并落地到代码，最后总结成用户可读的 PDF 报告。'
res = svc.submit(
    text=request,
    channel='web',
    sender_id='676D0B2809EDED9F5EC34912E2E38FD1',
    persona_hint='01',
    intent_contract={
        'route': 'project_iteration',
        'dispatch_target': '01',
        'workstream_type': 'project_research',
        'goal': [request],
        'warm_reply': '收到，我先去 arXiv 找最近关于 Agent 记忆与笔记管理的论文，读完提炼可借鉴的想法再汇报。',
    },
    execution_constraints={
        'max_rounds': 3,
        'action_seconds': 600,
        'evolution_apply': True,
        'evolution_cycle': True,
    },
)
print('submit:', json.dumps(res, ensure_ascii=False, default=str)[:400])
PYEOF
