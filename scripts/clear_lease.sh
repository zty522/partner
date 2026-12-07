#!/bin/bash
cd ~/partner
/home/os/miniconda3/bin/python - <<'PYEOF'
import sys, json
sys.path.insert(0, '~/partner')
from partner.index.job_repository import init
repo = init('~/partner_workspace')
jid = 'job_d38e80edd9434018'
p = f'~/partner_workspace/state/application/jobs/{jid}.json'
j = json.load(open(p))
j['lease_owner'] = ''
j['lease_expiry'] = None
j['fencing_token'] = 0
j['status'] = 'running'
json.dump(j, open(p, 'w'), ensure_ascii=False, indent=1)
repo.upsert_from_record(j, actor='MainAgent.clear_lease', owner=None, projection_path=p)
print('lease cleared:', jid)
print('status:', j.get('status'), '| current:', j.get('current_event_id') or '')
PYEOF
