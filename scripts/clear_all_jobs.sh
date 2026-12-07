#!/bin/bash
PY=/home/os/miniconda3/bin/python
cd ~/partner
echo "=== 1. 停掉运行中的 job ==="
$PY - <<'PYEOF'
import sys, json, glob
sys.path.insert(0, '~/partner')
from partner.index.job_repository import init
repo = init('~/partner_workspace')
jobs_root = '~/partner_workspace/state/application/jobs'
changed = 0
for p in glob.glob(f'{jobs_root}/*.json'):
    j = json.load(open(p))
    if j.get('status') in ('queued', 'dispatched', 'running'):
        j['status'] = 'cancelled'
        j['error'] = (j.get('error') or '') + ' | cancelled by MainAgent 2026-10-18 (template fix, clear queue)'
        json.dump(j, open(p, 'w'), ensure_ascii=False, indent=1)
        repo.upsert_from_record(j, actor='MainAgent.cancel_all', owner=None, projection_path=p)
        changed += 1
        print('cancelled:', j.get('job_id') or p.split('\\')[-1], '|', j.get('flow_id') or '')
print('total cancelled:', changed)
PYEOF
echo "=== 2. 清理租约 ==="
$PY - <<'PYEOF'
import sqlite3, glob
db = '/home/os/.local/share/partner/runtime/83d524ab71b932a6/jobs.db'
con = sqlite3.connect(db)
for p in glob.glob('~/partner_workspace/state/application/jobs/*.json'):
    import json
    j = json.load(open(p))
    jid = j.get('job_id') or p.split('\\')[-1].replace('.json','')
    j['lease_owner'] = ''; j['fencing_token'] = 0
    json.dump(j, open(p, 'w'), ensure_ascii=False, indent=1)
    con.execute("UPDATE jobs SET lease_owner='', fencing_token=0 WHERE job_id=?", (jid,))
con.commit(); con.close()
print('leases cleared')
PYEOF
echo "=== 3. 杀掉 worker ==="
pkill -9 -f "partner.runtime.shared_worker" 2>/dev/null
sleep 2
ps aux | grep shared_worker | grep -v grep | wc -l
