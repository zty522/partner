#!/bin/bash
cd ~/partner
export PYTHONPATH=~/partner
/home/os/miniconda3/bin/python - <<'PYEOF'
import json, uuid, time, shutil, os
from datetime import datetime, timezone

ROOT = '~/partner_workspace'
JOBS = f'{ROOT}/state/application/jobs'
OLD = f'{JOBS}/job_fb244357f28b43c8.json'

# 1. 停旧 job（cancelled + JSON + SQLite）
j_old = json.load(open(OLD))
j_old['status'] = 'cancelled'
j_old['cancel_requested'] = 1
j_old['updated_at'] = datetime.now(timezone.utc).isoformat()
json.dump(j_old, open(OLD, 'w'), ensure_ascii=False, indent=1)
print('old job -> cancelled')

# 2. 创建新 job（复制模板，重置运行字段）
new_id = 'job_e2e_' + uuid.uuid4().hex[:12]
j = json.load(open(OLD))
j['job_id'] = new_id
j['title'] = j['request']
j['status'] = 'queued'
j['cancel_requested'] = 0
j['lease_owner'] = ''
j['lease_expiry'] = None
j['fencing_token'] = 0
j['revision'] = 0
j['flow_id'] = ''
j['flow_type'] = ''
j['root_event_id'] = ''
j['current_event_id'] = ''
j['message_id'] = ''
j['ready_event_ids'] = []
j['completed_event_ids'] = []
j['suspended_flows'] = []
j['error'] = ''
j['next_run_at'] = 0.0
j['started_at'] = None
j['finished_at'] = None
now = datetime.now(timezone.utc).isoformat()
j['created_at'] = now
j['updated_at'] = now
ic = j.get('intent_contract') or {}
ic['original_request'] = j['request']
ic['goal'] = [j['request']]
ic['execution_constraints'] = {'action_seconds': 600, 'evolution_apply': True,
                                'evolution_cycle': True, 'max_rounds': 3}
j['intent_contract'] = ic
new_path = f'{JOBS}/{new_id}.json'
json.dump(j, open(new_path, 'w'), ensure_ascii=False, indent=1)
print('new job:', new_id, 'status=queued')

# 3. SQLite 同步（必须，否则 worker 不拾取）
from partner.index.job_repository import init as repo_init
repo = repo_init(ROOT)
repo.upsert_from_record(j_old, actor='MainAgent.e2e_cancel', owner=None,
                        projection_path=OLD)
print('sqlite: old upserted')
repo.upsert_from_record(j, actor='MainAgent.e2e_resubmit', owner=None,
                        projection_path=new_path)
print('sqlite: new upserted')
print('DONE', new_id)
PYEOF
