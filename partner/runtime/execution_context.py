"""Recover actual recent action receipts without rerunning their commands."""
import json
import hashlib
from pathlib import Path


def _file_sha256(handle) -> str:
    """SHA-256 of an open binary stream; hashlib.file_digest is 3.11+."""
    if hasattr(hashlib, "file_digest"):
        return hashlib.file_digest(handle, "sha256").hexdigest()
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(65536), b""):
        digest.update(chunk)
    return digest.hexdigest()


def recent_execution_context(workspace, project_id, current_job_id):
    root=Path(workspace)
    rows=[]
    from partner.kernel import storage as _storage
    catalog = _storage.resource_catalog(root)
    indexed = catalog.query('background',limit=100)
    if not indexed:
        background = root / 'state/event_runtime/background'
        for task_path in sorted(background.glob('*/task.json'))[:100] if background.is_dir() else []:
            try:
                task_value = json.loads(task_path.read_text())
                catalog.register(task_path, 'background', str(task_value.get('job_id') or ''), task_value)
            except (OSError, ValueError, TypeError):
                continue
        indexed = catalog.query('background', limit=100)
    for item in indexed:
        path=Path(item['path'])
        try:
            task=json.loads(path.read_text())
            # 只跳过非终态任务；**不再跳过当前 job**（否则 recent_execution 全是别的
            # job 的历史记录，LLM 会把它误当成自己任务的执行证据）。
            if task['status'] not in ('completed','failed','cancelled','timed_out'):
                continue
            from partner.kernel import storage as _storage
            job=_storage.job_repository(root).get_record(task['job_id']) or {}
            if not job:
                job=json.loads((root/'state/application/jobs'/f"{task['job_id']}.json").read_text())
            if job['project_id']!=project_id:continue
            is_current = task['job_id']==current_job_id
            rows.append((task['created_at'], is_current, path.parent, task))
        except (OSError,ValueError,KeyError):continue
    result=[]
    # 排序：当前 job 的执行记录优先，其次按时间取最近 —— 且每条明确标注来源，
    # 让 LLM 能区分"本次任务已做的"与"历史任务做过的"。
    for _,is_current,folder,task in sorted(rows, key=lambda r:(r[1], r[0]), reverse=True)[:4]:
        work=Path(task['work'])
        checkpoint=work/'.execution/checkpoint.json'
        try: saved=json.loads(checkpoint.read_text())
        except (OSError,ValueError):saved={}
        try: terminal=json.loads((folder/'result.json').read_text())
        except (OSError,ValueError):terminal={}
        commands=saved.get('commands') or []
        result.append({'task_id':task['task_id'],'job_id':task['job_id'],
            'is_current_job':is_current,
            'provenance':('当前任务自身最近执行记录' if is_current
                          else f'历史任务 {task["job_id"]} 的执行记录（仅供参考，不代表当前任务已完成，也不等同于当前任务的结果）'),
            'status':task['status'],
            'terminal_success':terminal.get('ok'),
            'terminal_outcome':str(terminal.get('outcome') or terminal.get('error') or '')[:1600],
            'result_receipt':str(folder/'result.json'),
            'work':str(work),'checkpoint':str(checkpoint),'receipt':str(folder/'task.json'),
            'error':task.get('error',''), 'command_count':len(commands),
            'artifacts':[r['path'] for r in _storage.resource_catalog(root).query('artifact',scope=task['job_id'],limit=15)],
            'command_results':[{'index':c.get('index',i),'exit_code':c.get('exit_code'),
                'command':c.get('command','')[:130], 'output_tail':c.get('output','')[-160:]}
                for i,c in enumerate(commands[-12:])],
            'rule':'Terminal result is authoritative for final status; command errors may be repaired intermediate attempts. Use checkpoint receipts to recover partial work, not to overwrite the terminal result with an earlier failure. 只把 is_current_job=true 的记录当作本次任务已完成的证据，其余是历史参考。'})
    return result


def verified_project_artifacts(workspace, project_id, current_job_id, input_paths=()):
    """Index actual verified files across runs, including nested experiment data.

    Recency is a ranking hint, never proof that an unrelated same-name file
    belongs to the requested experiment. Preserve the full index on disk.
    """
    root=Path(workspace);rows=[];seen=set()
    from partner.kernel import storage as _storage
    for job in _storage.job_records(root,limit=200):
        try:
            request=str((job.get('intent_contract') or {}).get('original_request') or job.get('request') or '')
            same_input=any(str(p) in request for p in input_paths)
            if (job.get('project_id')!=project_id and not same_input) or job.get('job_id')==current_job_id or not job.get('flow_id'):continue
            flow=json.loads((root/'state/event_flows'/f"{job['flow_id']}.json").read_text())
            evidence=(flow.get('node_outputs',{}).get('verify',{}).get('semantic_output') or {}).get('evidence') or []
            for record in evidence:
                if not isinstance(record,dict) or not record.get('valid') or not record.get('sha256'):continue
                source=Path(record['path'])
                if str(source) in seen or not source.is_file():continue
                with source.open('rb') as stream:digest=_file_sha256(stream)
                if digest!=record['sha256']:continue
                seen.add(str(source));rows.append({'path':str(source),'sha256':digest,'bytes':source.stat().st_size,
                    'job_id':job['job_id'],'flow_id':job['flow_id'],'project_id':job['project_id'],
                    'relation':'same_project' if job['project_id']==project_id else 'same_explicit_input', 'created_at':job.get('created_at',''),
                    'role':'verified historical artifact; inspect experiment inputs before reuse'})
        except (OSError,ValueError,KeyError):continue
    return sorted(rows,key=lambda r:r['created_at'],reverse=True)
