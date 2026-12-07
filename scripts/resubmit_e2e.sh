#!/bin/bash
# (2026-10-23, 问题53) 统一模型配置来源：deploy.sh 生成 llm_env.sh，消灭各处硬编码 env。
source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true

# (2026-10-19) 全量 ollama：短调用 7b、execute 14b（qwen3 思考无法关闭，仅监督可选）
cd ~/partner
/home/os/miniconda3/bin/python - <<'PYEOF'
import sys
sys.path.insert(0, '~/partner')
from partner.application.service import PartnerApplicationService
root = '~/partner_workspace'
service = PartnerApplicationService(root)
text = "请精读这篇论文：arXiv 2303.11366（Reflexion: Language Agents with Verbal Reinforcement Learning），提炼核心思想、方法与可借鉴的自我改进机制，形成一份正式的 PDF 报告。"
result = service.submit(
    text,
    channel="web",
    sender_id="676D0B2809EDED9F5EC34912E2E38FD1",
    sender_name="ZLL",
    persona_hint="01",
    project_id="01",
)
print("submit result:", {k: getattr(result, k) for k in
      ("job_id", "flow_id", "status", "receipt", "ok") if hasattr(result, k)})
PYEOF
