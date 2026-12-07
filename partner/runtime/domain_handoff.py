"""Validated read-only child-flow requests; only the worker executes flows."""
import json
from pathlib import Path

_REMOVED = (
    "browser_video_learning capability was removed with the web-only entry "
    "collapse: the web workbench is the only user entry and no child video "
    "flow can be started"
)


def read_request(work):
    work = Path(work).resolve()
    requests=[p for p in work.rglob('next_flow_request.json')
              if '.execution' not in p.relative_to(work).parts and p.resolve().is_relative_to(work)]
    if not requests:return None
    if len(requests)!=1:raise ValueError('ambiguous child flow requests in current work directory')
    value=json.loads(requests[0].read_text())
    if value.get('flow')=='browser_video_learning':raise RuntimeError(_REMOVED)
    raise ValueError('unsupported child flow')


def insert_video(worker, job, parent, request):
    """Video child flows were removed together with the web-only entry collapse."""
    raise RuntimeError(_REMOVED)


def merge_video_result(parent,child):
    from partner.runtime.artifact_checks import check_file
    files=[]
    for value in child.node_outputs.values():
        files.extend(value.get('files') or value.get('evidence_refs') or [])
    checks=[check_file(Path(p)) for p in dict.fromkeys(files) if Path(p).is_file()]
    success=child.status=='completed' and not child.failed_node_ids
    output=parent.node_outputs['execute'];semantic=output.setdefault('semantic_output',{})
    semantic.update(child_flow_id=child.flow_id,child_status=child.status,artifact_checks=checks,
        child_lineage={'parent_flow_id':parent.flow_id if hasattr(parent,'flow_id') else '',
            'job_id':getattr(child,'task_id',''), 'root_event_id':getattr(child,'root_event_id',''),
            'completed_nodes':getattr(child,'completed_node_ids',[])},
        business_delta=success and any(r['valid'] for r in checks),
        result='视频子流程已完成并保留实际转录及画面证据' if success else '视频子流程未完成，请根据子流程失败记录修正；不能声称看完')
    output.update(files=files,evidence_refs=files,business_delta=semantic['business_delta'],summary=semantic['result'])
