#!/bin/bash
# cleanup_restart.sh — 停旧 worker + 取消 running job + 清 pyc
# (2026-10-21) 顺序修正：必须先杀 worker 再改 job 状态——worker 运行中会回写
# job status，先取消后杀会导致 cancel 被回写覆盖 + job 文件锁住 cleanup 挂死。
PY=~/miniconda3/envs/partner/bin/python
cd ~/partner
echo "=== 1. 杀 worker ==="
pkill -9 -f "partner.runtime.shared_worker" 2>/dev/null
sleep 2
echo "=== 2. 取消所有 running job ==="
$PY - <<'PYEOF'
import sys, json, glob, os
sys.path.insert(0, '~/partner')
try:
    from partner.index.job_repository import init
    repo = init('~/partner_workspace')
except Exception:
    repo = None
# (2026-10-24 问题62) 除 job 文件 status 外，还要清 event_flows 活跃 flow 状态：
# worker 从 flow state（ready_node_ids）恢复 job，job 标 cancelled 但 flow 仍
# running+ready 时，新 worker 可能继续拉事件（旧 job 反复复活根因）。
cancelled_jobs = []
for p in glob.glob('~/partner_workspace/state/application/jobs/*.json'):
    try:
        j = json.load(open(p))
    except Exception:
        continue
    if j.get('status') in ('queued', 'dispatched', 'running'):
        j['status'] = 'cancelled'
        j['error'] = (j.get('error') or '') + ' | cancelled by cleanup_restart'
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(j, f, ensure_ascii=False, indent=1)
        if repo is not None:
            try:
                repo.upsert_from_record(j, actor='MainAgent.cancel', owner=None, projection_path=p)
            except Exception:
                pass
        cancelled_jobs.append(j.get('job_id') or p)
        print('cancelled:', j.get('job_id') or p)
# (2026-10-30 第14/15轮实证) PDF flow 复活根因：pdf_report 挂的 job 可能不在
# jobs 目录（或已完成），cancelled_ids 匹配不到 → running flow 不被取消 →
# 新 worker 从 flow state 恢复旧 PDF flow → 多轮 PDF flow 并发占满槽位、
# 新一轮 PDF 排队迟迟不跑（第15轮 flow_24eefaca 卡 visual_plan 10min+）。
# 机制修复：deploy = 会话重置。所有非终态 flow 一律取消（无论 job 状态），
# 任务由用户/新消息重提；旧伴生 flow（pdf_report/self_evolution）绝不复活。
n = 0
for fp in glob.glob('~/partner_workspace/state/event_flows/*.json'):
    try:
        d = json.load(open(fp, encoding='utf-8'))
    except Exception:
        continue
    if d.get('status') in ('completed', 'failed', 'cancelled', 'cancelled_by_cleanup'):
        continue
    d['status'] = 'cancelled_by_cleanup'
    d['cancel_requested'] = 1
    with open(fp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False)
    n += 1
print('flows cancelled (all non-terminal):', n, '| jobs:', len(cancelled_jobs))
# 清 controls 残留（避免旧 job 的 cancel 控制文件复活时误作用）
import glob as _g
_removed = 0
for c in _g.glob('~/partner_workspace/state/application/controls/*.json'):
    try:
        os.remove(c)
        _removed += 1
    except OSError:
        pass
print('controls cleaned:', _removed)
PYEOF
echo "=== 3. 清 pyc ==="
rm -rf /tmp/partner_pyc
# /mnt/e 上 __pycache__ 删除在 drvfs 下极慢（Defender 扫描，可达数分钟）；
# 运行时统一 PYTHONPYCACHEPREFIX=/tmp/partner_pyc 已隔离，这里后台清理不阻塞部署。
find ~/partner -name "__pycache__" -type d -prune -exec rm -rf {} + > /dev/null 2>&1 &
find ~/partner_workspace -name "__pycache__" -type d -prune -exec rm -rf {} + > /dev/null 2>&1 &
echo "pyc cleared (async)"
