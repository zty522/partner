# M0—M3 runbook (2026-09-17 第五轮)

**状态：** 所有命令均 ``static_implemented``；本轮未运行任何代码。
下一轮按 A→K 顺序执行验证。

```bash
cd ~/partner

# A. 静态单元测试
PYTHONPATH=. pytest -q \
    benchmark/framework/test_round5_fixes.py \
    benchmark/evolution/test_audit_fixes_round_4.py \
    benchmark/evolution/test_audit_integration.py \
    benchmark/research/test_research_protocol_schema.py \
    benchmark/framework/test_benchmark_schemas.py \
    benchmark/interaction/test_partner_submit.py \
    benchmark/interaction/test_partner_submit_cli.py \
    benchmark/interaction/test_web_api_contract.py \
    benchmark/research/test_adapter_contracts.py \
    benchmark/interaction/test_identity_binding.py \
    benchmark/indexing/test_job_repository_idempotency.py \
    benchmark/research/test_gepa_optimizer.py \
    benchmark/framework/test_benchmark_run_resume.py

# B. AST 自检：ApplicationService.submit 仍在 class body 内
python3 -c "
import ast
tree = ast.parse(open('partner/application/service.py').read())
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name=='PartnerApplicationService')
print('submit is class method:', any(isinstance(m, ast.FunctionDef) and m.name=='submit' for m in cls.body))
top = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
print('top-level submit_with_idempotency exists:', 'submit_with_idempotency' in top)
"

# C. 幂等表 schema 自检：单 PRIMARY KEY + UNIQUE 复合键
python3 -c "
import sqlite3
import importlib.util
spec = importlib.util.spec_from_file_location('p', 'partner/application/idempotent_submit.py')
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
import tempfile, os
fd, p = tempfile.mkstemp(suffix='.db')
os.close(fd)
# Open via _connect
conn = mod._connect(p)
mod._ensure_reservations_table(conn)
for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE name='idem_reservations'"):
    print(r[0])
    print(r[1])
"

# D. CLI preview 路径（零副作用）
PYTHONPATH=. python scripts/messaging/partner_submit.py --instance 02 \
    --project-id molecular_generation --message-file /tmp/p.md \
    --workspace ~/partner_workspace \
    --reply-to web --request-id smoke-$(date +%s) \
    --recipient-ref inst02_smoke --preview

# E. CLI 真实 submit（仅在单元测试 + AST 自检通过之后）
PYTHONPATH=. python scripts/messaging/partner_submit.py --instance 02 \
    --project-id molecular_generation --message-file /tmp/p.md \
    --workspace ~/partner_workspace \
    --reply-to web --request-id smoke-$(date +%s) \
    --recipient-ref inst02_smoke --submit

# F. 同 request_id 同载荷 → 同 Job（幂等 hit）
# 同上 command 重跑一次；expect accepted=true, was_idempotent_hit=true

# G. 同 request_id 异载荷 → exit 1 idempotency_conflict
PYTHONPATH=. python scripts/messaging/partner_submit.py --instance 02 \
    --project-id molecular_generation --message-file /tmp/different.md \
    --workspace ~/partner_workspace \
    --reply-to web --request-id <上次的 request_id> \
    --recipient-ref inst02_smoke --submit
# expect: exit code 1, error mentions idempotency_conflict

# H. Web 起服务
PARTNER_WEB_AUTH_SECRET=$(openssl rand -hex 32) \
FLASK_SECRET_KEY=$(openssl rand -hex 32) \
PYTHONPATH=. python -m partner.web.app
# 后台起 server，curl /healthz, /api/projects, /api/learning/sources 等

# I. Frontend 构建（需 Node）
cd partner/web/frontend_src
npm install
npm run build       # 产物: ../static/
cd -

# J. Benchmark 端到端（fixture 4 阶段隔离）
PYTHONPATH=. python scripts/benchmark/prepare.py \
    --benchmark-workspace /tmp/pci-bench \
    --fixtures-dir partner/benchmark/fixtures
PYTHONPATH=. python scripts/benchmark/run.py --run-id pci_v1_seed0 \
    --protocol-id PCI-H1H4-v1 \
    --fixture partner.benchmark.fixtures.software_pipeline \
    --benchmark-workspace /tmp/pci-bench \
    --method-arm candidate --method-arm-label candidate \
    --wait-timeout-seconds 600

# K. Aggregate（按 method_arm / family / protocol 分组）
PYTHONPATH=. python scripts/benchmark/aggregate.py \
    --benchmark-workspace /tmp/pci-bench
# expect metrics.json + per_group.csv + paired_deltas.csv + no_data.csv

# L. Report（figure 1/2/3/4 数据）
PYTHONPATH=. python scripts/benchmark/report.py \
    --benchmark-workspace /tmp/pci-bench \
    --report-id pci_v1_first \
    --paper-figure-refs figure_1,figure_2,figure_3,figure_4

# M. Resume（仅当 run.json state != terminal）
PYTHONPATH=. python scripts/benchmark/resume.py --run-id pci_v1_seed0 \
    --benchmark-workspace /tmp/pci-bench
```
