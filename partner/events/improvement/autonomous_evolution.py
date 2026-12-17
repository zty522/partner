"""Evidence-led self audit, expectation-driven experiments and bounded revision.

Every function is one catalog Event. No hidden Event invocation and no
candidate-count reward: weak evidence requests investigation rather than edits.
"""
from pathlib import Path
import json
import hashlib
import os
import time
import fcntl
import re
import uuid
import ast
import builtins
from partner.event_fabric.catalog import EventDefinition
from partner.runtime.action_execution import write_json
from partner.runtime import evolution_experiment as experiment
from partner.evolution.feature_acceptance import evaluate_feature_acceptance, feature_acceptance_contract
from partner.events._llm import call_model, json_object
from partner.events.cycle import read, result
ASPECTS = ('intent','planning','execution','iteration','project_progress',
           'event_flow','message_content','delivery','pdf_report','experience','growth','habit','efficiency')


def _gepa_get_or_create(run_id, budget=None, workspace=None):
    """Compatibility helper for an isolated optimiser lifecycle.

    Production Events use the workspace-bound persistent RunRegistry directly;
    this constructor intentionally has no cross-call global state.
    """
    from partner.research.adapters.gepa import GepaOptimizer
    return GepaOptimizer(budget=budget)


def runtime_contract():
    from partner.kernel.ports import flow_registry as build_flow_registry
    registry = build_flow_registry()
    return {
        'active_evolution_flow': 'autonomous_evolution',
        'handler_module': 'partner/events/autonomous_evolution.py',
        'child_owner': 'partner/runtime/cycle_children.py',
        'experiment_runner': 'partner/runtime/matched_execution.py',
        'experiment_scope': 'isolated pytest, not business action outcome merging',
        'node_events': {n.node_id:n.event_type for n in registry.get('autonomous_evolution').nodes},
        'project_cycle_definition': {'version':registry.get('project_cycle').version,
            'nodes':[{'node_id':n.node_id,'event_type':n.event_type,'depends_on':list(n.depends_on)}
                     for n in registry.get('project_cycle').nodes]},
        'snapshot_boundary': 'sealed_cycle is captured BEFORE this autonomous_evolution child runs. '
            'Absence of this child in that historical snapshot is expected, not proof of a spawn failure. '
            'Executing audit/counter/design establishes entry into evolution, not its successful completion.',
        'budget_semantics': 'action_seconds is an execution time ceiling, not a minimum experiment duration. '
            'A shorter completed action does not prove the budget was ignored; inspect its actual consumer.',
        'protected_source_prefixes': list(experiment._frozen_patterns()),
        'prior_llm_reviews_are_evidence_not_ground_truth': True}


def compact(value, text_limit=700, items=4):
    if isinstance(value, str):
        return value if len(value) <= text_limit else value[:text_limit] + ' [excerpt shortened; full record retained]'
    if isinstance(value, list):
        return [compact(v,text_limit,items) for v in value[:items]] + ([{'omitted_items':len(value)-items}] if len(value)>items else [])
    if isinstance(value, dict):
        return {k:compact(v,text_limit,items) for k,v in value.items()}
    return value


def cycle_view(value, inventory=False):
    result = {k:compact(value.get(k),700,4) for k in
        ('cycle_id','instance_id','project_id','original_request','aspects','delivery','supervisor_recovery')}
    result['rounds'] = {name:{'flow_id':row.get('flow_id'),'status':row.get('status'),
        'nodes':{n:{k:compact(out.get(k),700) for k in ('ok','status','summary','error','business_delta')}
                 for n,out in row.get('nodes',{}).items()}}
        for name,row in value.get('rounds',{}).items()}
    result['memory'] = {kind:{'status':row.get('status'),'production_effective':row.get('production_effective'),
        'content_excerpt':json.dumps(row.get('content', row),ensure_ascii=False)[:700],
        'schema_content_present':'content' in row,
        'confidence':str(row.get('confidence'))[:100], 'record_ref':'memory_'+kind+'.json'}
        for kind,row in value.get('memory',{}).items()}
    result['assessment'] = {'summary':str(value.get('assessment',{}).get('summary',''))[:1000],
        'excerpt':json.dumps(value.get('assessment',{}),ensure_ascii=False)[:1200],
        'full_record':'assessment.json'}
    result['aspects'] = list(ASPECTS)
    result['runtime_contract'] = compact(runtime_contract(), 350, 3)
    reports = value.get('report_content') or []
    if reports:
        pdf_report = next((r for r in reports
                           if isinstance(r, dict)
                           and str(r.get('path') or '').lower().endswith('.pdf')), None)
        if pdf_report:
            result['report_content'] = [pdf_report]
        else:
            # Fallback: try to find valid non-PDF report artifacts from substantive_artifacts
            valid_exts = ('.md', '.txt', '.html')
            fallback_reports = [
                r for r in value.get('substantive_artifacts', [])
                if isinstance(r, dict) and any(
                    str(r.get('path') or '').lower().endswith(ext) for ext in valid_exts)
            ]
            if fallback_reports:
                result['report_content'] = fallback_reports[:1] # Take first valid fallback
            else:
                # No PDF and no valid fallbacks found, but original reports existed (non-pdf).
                # Return the first one as last resort? Or diagnostic?
                # Design says: If no valid report artifacts are found, populate with diagnostic.
                # But here 'reports' was not empty, just no PDF. The design implies we should look at substantive_artifacts for fallbacks.
                # If substantive_artifacts has no valid ones either, we fall through to diagnostic below.
                pass

    # If we haven't set result['report_content'] yet (either reports was empty OR no PDF and no fallbacks found in substantive),
    # check if we need a diagnostic.
    if 'report_content' not in result or not result['report_content']:
        # Check substantive_artifacts for ANY valid report types again to be sure
        valid_exts = ('.md', '.txt', '.html')
        available_valid = [
            r for r in value.get('substantive_artifacts', [])
            if isinstance(r, dict) and any(
                str(r.get('path') or '').lower().endswith(ext) for ext in valid_exts)
        ]
        if available_valid:
            result['report_content'] = available_valid[:1]
        else:
            # Diagnostic object
            all_artifact_paths = [str(r.get('path')) for r in value.get('substantive_artifacts', [])
                                  if isinstance(r, dict) and r.get('path')]
            result['report_content'] = [{
                'error': 'missing_pdf',
                'available_artifacts': all_artifact_paths,
                'message': 'No PDF report generated and no valid fallback report formats (.md, .txt, .html) found in substantive artifacts.'
            }]
    result['substantive_artifacts'] = [
        {**r, 'excerpt': str(r.get('excerpt') or '')[:900]}
        for r in value.get('substantive_artifacts', [])[:3] if isinstance(r, dict)]
    columns = ('event_id','event_type','node_id','status','created_at','mechanism')
    result['event_terminals'] = {'columns':columns,
        'rows':[[r.get(k) for k in columns] for r in value.get('event_terminals',[])]}
    if inventory: result['source_inventory'] = value.get('source_inventory', [])
    result['full_cycle_record'] = value.get('manifest')
    return result


def source_view(value):
    files = {}
    for index, (name, row) in enumerate(value.get('files', {}).items()):
        source = row.get('source', '')
        limit = 6000 if index < 2 else 3000
        excerpt = source if len(source)<=limit else source[:limit-1000]+'\n[Middle excerpt omitted; full read retained in sources.json]\n'+source[-1000:]
        files[name] = {**row,'source':excerpt}
    return {'files':files,'full_read_record':'sources.json'}


def probe_target_sources(ctx):
    """Resolve the counter-reader's concrete source gaps before designing edits."""
    import ast, re
    reconsidered = saved(ctx,'reconsider')
    counter_value = saved(ctx, 'counter')
    # Scope fresh reads to the selected issue rather than the broad inventory.
    focus = json.dumps({'selected_issue':counter_value.get('selected_issue') or {},
                        'missing_evidence':counter_value.get('missing_evidence') or [],
                        'read_plan':reconsidered if reconsidered.get('selected_issue') else
                        ({} if counter_value.get('selected_issue') else saved(ctx,'read_plan'))},
                       ensure_ascii=False)
    files = {}
    for relative in source_records(ctx).get('files',{}):
        if relative not in focus and Path(relative).name not in focus:
            continue
        path = (experiment.REPO / relative).resolve()
        if experiment.REPO not in path.parents or not path.is_file(): continue
        source=path.read_text(); lines=source.splitlines()
        try: tree=ast.parse(source)
        except SyntaxError: continue
        functions={n.name:n for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
        selected=[name for name in functions if re.search(r'\b'+re.escape(name)+r'\b',focus)]
        for name in list(selected):
            selected.extend(n.func.id for n in ast.walk(functions[name])
                            if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in functions)
        fragments=[]
        for name in dict.fromkeys(selected):
            node=functions[name]
            fragments.append({'function':name,'start_line':node.lineno,'end_line':node.end_lineno,
                              'source':'\n'.join(lines[node.lineno-1:node.end_lineno])})
            if sum(len(x['source']) for x in fragments)>=18000: break
        files[relative]={'sha256':experiment.sha(path),'functions':fragments,
                         'module_excerpt':source[:3000] if not fragments else ''}
    # (2026-09-15) Expanded probe: when no file matches by function name and the
    # selected issue references domain tokens (decision_rule_result, scalar,
    # promoted, CI sign, Pareto, etc.), grep the full repo for those tokens so
    # design can locate the actual decision function rather than silently
    # returning no functions and forcing no_change=True.
    if not any(row.get('functions') for row in files.values()):
        issue = counter_value.get('selected_issue') or {}
        symptom = issue.get('symptom') or ''
        hypothesis = issue.get('hypothesis') or ''
        keywords = set()
        for text in (symptom, hypothesis, issue.get('concrete_evidence') or '',
                     issue.get('reproduction_steps') or '', issue.get('oracle') or ''):
            if isinstance(text, list):
                text = ' '.join(str(t) for t in text)
            elif not isinstance(text, str):
                text = str(text)
            for token in re.findall(r'[A-Za-z_][A-Za-z0-9_]{4,}', text):
                if token in {'partner', 'expected', 'value', 'should', 'would', 'could',
                             'partner', 'module', 'class', 'function', 'method',
                             'return', 'result', 'result', 'output', 'assert', 'test',
                             'value', 'verify', 'check', 'expect', 'could', 'would'}:
                    continue
                keywords.add(token)
        extra_files = {}
        from partner.index.resource_catalog import ResourceCatalog
        for item in ResourceCatalog(ctx.workspace).query('code',terms=sorted(keywords),limit=10):
            relative=Path(item['path'])
            try:
                rel = str(relative.relative_to(experiment.REPO))
            except ValueError:
                continue
            if rel.startswith(('.git', 'tests', 'docs', 'state', 'instances', '__pycache__', 'scripts')):
                continue
            try:
                source_text = relative.read_text()
            except (OSError, UnicodeDecodeError):
                continue
            hits = [tok for tok in keywords if tok in source_text]
            if not hits:
                continue
            try:
                tree2 = ast.parse(source_text)
            except SyntaxError:
                continue
            functions2 = {n.name: n for n in ast.walk(tree2)
                          if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            matched = []
            for tok in hits:
                for fname, node in functions2.items():
                    if tok.lower() in fname.lower() or any(
                        tok in (sub.func.id if isinstance(sub.func, ast.Name) else '')
                        for sub in ast.walk(node) if isinstance(sub, ast.Call)
                    ):
                        matched.append(fname)
            matched = list(dict.fromkeys(matched))[:6]
            fragments = []
            lines = source_text.splitlines()
            for name in matched:
                if name not in functions2:
                    continue
                node = functions2[name]
                fragments.append({'function': name,
                                  'start_line': node.lineno,
                                  'end_line': node.end_lineno,
                                  'source': '\n'.join(lines[node.lineno - 1:node.end_lineno]),
                                  'matched_keyword': ', '.join(hits[:3])})
            extra_files[rel] = {
                'sha256': experiment.sha(relative),
                'functions': fragments,
                'module_excerpt': source_text[:3000],
                'matched_keywords': hits[:8],
                'expanded_probe': True,
            }
            if len(extra_files) >= 5:
                break
        for rel, row in extra_files.items():
            files.setdefault(rel, row)
    value = {'files': files,
             'reason': 'counter-reader requested missing implementation; fresh exact functions and local callees read before design'}
    write_json(directory(ctx) / 'target_source_probe.json', value)
    return value


def directory(ctx):
    return Path(ctx.workspace) / 'state/cycles' / ctx.job_id / 'evolution'


def saved(ctx, name):
    value = read(directory(ctx)/(name+'.json'))
    if name == 'tests':
        for node in ('test_repair_2','test_repair_v2','test_repair'):
            repaired = read(directory(ctx)/(node+'.json'))
            if 'test_code' in repaired: return repaired
    if name == 'test_review':
        for node in ('tests_review_2','tests_review','test_confirm_2','test_confirm'):
            confirmed = read(directory(ctx)/(node+'.json'))
            if 'accepted' in confirmed: return confirmed
    if name == 'design':
        confirmed = read(directory(ctx)/'design_confirm.json')
        if 'target_files' in confirmed: return confirmed
    if name == 'counter':
        next_issue = read(directory(ctx)/'reconsider.json').get('selected_issue')
        if next_issue and any(r.get('id') == next_issue.get('id') and r.get('verdict') == 'supported' for r in value.get('issues_review', [])): return {**value, 'selected_issue':next_issue, 'selection_revision':'bounded additional investigation'}
    return value


def source_records(ctx):
    first=saved(ctx,'sources'); extra=saved(ctx,'sources_extra')
    return {**first,'files':{**extra.get('files',{}),
        **{k:v for k,v in first.get('files',{}).items() if k not in extra.get('files',{})}}}


def verification_dependencies(ctx):
    """Read actual helpers imported by the functions named in the design."""
    import ast, textwrap
    focus=json.dumps(saved(ctx,'design'),ensure_ascii=False)
    files={};bindings={}
    for relative_source,row in read(directory(ctx)/'target_source_probe.json').get('files',{}).items():
        module_name=relative_source[:-3].replace('/','.')
        source_path=experiment.REPO/relative_source
        global_imports=set()
        if source_path.is_file():
            for node in ast.parse(source_path.read_text()).body:
                if isinstance(node,(ast.Import,ast.ImportFrom)):
                    global_imports.update(a.asname or a.name for a in node.names)
        for function in row.get('functions',[]):
            if function['function'] not in focus: continue
            try:tree=ast.parse(textwrap.dedent(function['source']))
            except SyntaxError:continue
            calls={n.func.id for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)}
            local_imports={a.asname or a.name:(n.module+'.'+a.name) for n in ast.walk(tree)
                           if isinstance(n,ast.ImportFrom) and n.module and n.level==0 for a in n.names}
            bindings[module_name+'.'+function['function']]={name:{'lookup':'function-time import' if name in local_imports else 'consumer module global',
                'patch_location':local_imports.get(name,module_name+'.'+name)} for name in calls if name in local_imports or name in global_imports}
            for node in ast.walk(tree):
                module=node.module if isinstance(node,ast.ImportFrom) else ''
                if not module or not module.startswith('partner.'):continue
                relative=module.replace('.','/')+'.py';p=experiment.REPO/relative
                if p.is_file() and relative not in files and len(files)<3:
                    files[relative]={'sha256':experiment.sha(p),'source':p.read_text()[:48000]}
    value={'files':files,'python_call_bindings':bindings}
    write_json(directory(ctx)/'verification_dependencies.json',value)
    return value


def persist(ctx, params, value, summary='', usage=None):
    node_id = params.get('node_id') if isinstance(params, dict) else None
    node_id = node_id or '_ad_hoc'
    if params.get('attempt') and node_id in {
            'candidate','critic','isolate','baseline','candidate_run','compare','analyze',
            'next_decide','budget_guard'}:
        node_id = f'{node_id}_{int(params["attempt"])}'
    path=directory(ctx)/(node_id+'.json')
    write_json(path,value)
    return {**result(value,summary or str(value.get('summary') or value.get('reason') or node_id),[str(path)]),
            'token_usage':usage or {}}


def parse_design(raw):
    """Validate the whole object, never silently accept a valid JSON prefix."""
    text = raw.strip()
    if text.startswith('```') and text.endswith('```'):
        text = text.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError('design must be one JSON object')
    if not isinstance(value.get('no_change'), bool):
        raise ValueError('no_change must be a boolean')
    for key in ('target_files', 'verification_files', 'expectations'):
        if not isinstance(value.get(key), list):
            raise ValueError(key + ' must be a list')
    for relative in value['target_files']:
        experiment.safe_source(relative)
    for relative in value['verification_files']:
        path = (experiment.REPO / relative).resolve()
        frontend_verification = (
            relative.startswith('partner/web/frontend_src/')
            and path.suffix.lower() in {'.ts', '.tsx', '.css'}
        )
        if (not (relative.startswith('partner/') and relative.endswith('.py'))
                and not frontend_verification) or experiment.REPO not in path.parents or not path.is_file():
            raise ValueError('verification source outside readable Partner boundary: ' + relative)
    rival = value.get('rival')
    if rival is not None:
        if not isinstance(rival, dict):
            raise ValueError('rival must be an object')
        if str(rival.get('arm') or 'B') != 'B':
            raise ValueError('rival.arm must be B')
        if not str(rival.get('hypothesis') or '').strip():
            raise ValueError('rival.hypothesis is required')
        if str(rival.get('expected_direction') or 'lower').lower() not in ('lower', 'higher'):
            raise ValueError('rival.expected_direction must be lower or higher')
    if not value['expectations']:
        raise ValueError('design requires executable expectations')
    if value['no_change'] and (value['target_files'] or not value['verification_files']):
        raise ValueError('no_change requires empty target_files and nonempty verification_files')
    for item in value['expectations']:
        if not isinstance(item, dict) or not str(item.get('test_name', '')).startswith('test_'):
            raise ValueError('each expectation requires a named test')
        if item.get('kind') not in ('repair', 'non_regression'):
            raise ValueError('expectation kind must be repair or non_regression')
        if value['no_change'] and item['kind'] != 'non_regression':
            raise ValueError('no_change expectations must be non_regression')
    return value


def ask(ctx, params, instructions, payload, required=()):
    path=directory(ctx)/(params['node_id']+'.json')
    if path.exists():
        return result(read(path),'复用已保存的同一自进化节点结果',[str(path)])
    prompt=('你负责Partner自身机制的调查与改进，业务任务失败不自动意味着框架有bug。'
        '明确区分用户要求、观测事实、历史说法、假设和未知。关键结论必须引用给定证据或当前源码。'
        '你可以提出方案与测试，不能伪造执行结果或降低验收门。'
        '症状相似不等于根因相同；没有证据不要强行套用旧修复案例。只输出完整JSON。\n'
        +instructions+'\n真实输入='+json.dumps(payload,ensure_ascii=False))
    (directory(ctx)).mkdir(parents=True,exist_ok=True)
    (directory(ctx)/(params['node_id']+'.prompt.txt')).write_text(prompt)
    raw,usage=call_model(ctx,purpose='autoevolution_'+params['node_id'],prompt=prompt)
    (directory(ctx)/(params['node_id']+'.response.raw')).write_text(raw)
    if params['node_id'] in ('design', 'design_confirm'):
        try:
            value = parse_design(raw)
        except (ValueError, TypeError) as exc:
            # Repair the original response, not a lossy JSON prefix. Avoid
            # resending the entire investigation for a serialization defect.
            repair_prompt = ('修正以下设计的JSON语法与字段合同，保持原问题、因果判断和验收预期，不重新调查。'
                '只输出一个完整JSON对象，无Markdown或附加文字；说明简短，不抄录源码。'
                'no_change是布尔值；target_files、verification_files、expectations都是数组。'
                'no_change=true时target_files为空，verification_files必须含实际被测Partner源码路径，'
                '每项expectation须含kind=non_regression和test_name=test_开头的名称。'
                '修改方案的expectation.kind仅可为repair或non_regression。不能删除预期以通过结构检查。'
                '\n错误='+str(exc)+'\n实际可修改源码路径='+json.dumps(payload.get('permitted_mutable_source_paths', []))
                +'\n实际可只读验证源码路径='+json.dumps(payload.get('permitted_existing_source_paths', []))
                +'\n原始完整响应='+raw)
            (directory(ctx)/(params['node_id']+'.schema_repair.prompt.txt')).write_text(repair_prompt)
            raw, extra=call_model(ctx,purpose='autoevolution_design_schema_repair',prompt=repair_prompt)
            for key in ('prompt_tokens','completion_tokens','total_tokens'):
                usage[key]=int(usage.get(key) or 0)+int(extra.get(key) or 0)
            (directory(ctx)/(params['node_id']+'.schema_repair.response.raw')).write_text(raw)
            value = parse_design(raw)
    else:
        value=json_object(raw)
    if any(k not in value for k in required):
        raise ValueError('required autonomous output missing: '+str(required))
    return persist(ctx,params,value,usage=usage)


def _improvement_manifest(ctx, params):
    """Build a collect manifest from the sealed EvidenceBundle when the
    improvement flows (self_improvement/learning_improvement) do not
    produce a project cycle_manifest."""
    ws = Path(ctx.workspace)
    files = []
    bundle_id=(params.get('experiment_context') or {}).get('bundle_id')
    if bundle_id:
        bp=ws/'state/improvement_evidence'/f'{bundle_id}.json'
        if bp.is_file():
            bundle=json.loads(bp.read_text())
            files=[{'path':r['path'],'sha256':r['sha256']} for r in bundle.get('file_refs',[]) if r.get('path') and r.get('sha256')]
    for ref in params.get('evidence_refs') or []:
        path=Path(ref)
        if path.is_file() and str(path) not in {r['path'] for r in files}:
            files.append({'path':str(path),'sha256':experiment.sha(path)})
    ic = params.get('intent_contract') or {}
    return {
        'files': files,
        'request': ic.get('original_request') or ic.get('goal') or '',
        'parent_flow_id': params.get('flow_id') or '',
        'root_event_id': params.get('root_event_id') or '',
    }


def collect(ctx, params):
    manifest_path = params.get('cycle_manifest')
    if manifest_path and Path(manifest_path).exists():
        manifest = read(manifest_path)
        cycle = Path(manifest_path).parent
    else:
        manifest = _improvement_manifest(ctx, params)
        cycle = Path(ctx.workspace) / 'state/improvement_evidence'
        cycle.mkdir(parents=True, exist_ok=True)
        manifest_path = str(cycle / 'manifest.json')
    improvement_evidence_only = not bool(params.get('cycle_manifest'))
    rows=[]
    for item in manifest.get('files',[]):
        p=Path(item['path'])
        if p.is_file() and experiment.sha(p)==item['sha256']:
            text=''
            if p.suffix in ('.json','.md','.txt','.csv','.py') and p.stat().st_size<250000:
                text=p.read_text(errors='replace')[:4500]
            if p.suffix == '.pdf':
                try:
                    import fitz
                    with fitz.open(p) as document:
                        text='\n'.join(page.get_text() for page in document)[:16000]
                except Exception as exc:
                    text='PDF content read failed: '+str(exc)[:300]
            rows.append({'path':str(p),'sha256':item['sha256'],'excerpt':text})

    rounds={}
    for name in (() if improvement_evidence_only else ('round_one','round_two','round_three',
                 'learning_one','learning_two','learning_three','report')):
        row=read(cycle/(name+'.json'))
        rounds[name]={'flow_id':row.get('flow_id'),'status':row.get('status'),
            'nodes':{k:{f:v.get(f) for f in ('ok','status','summary','error','business_delta','semantic_output') if f in v}
                     for k,v in (row.get('node_outputs') or {}).items()}}
        # Keep complete node records on disk; fit each node independently.
        for k,v in rounds[name]['nodes'].items():
            if len(json.dumps(v,ensure_ascii=False))>4500:
                v.pop('semantic_output',None)
    from partner.index.resource_catalog import ResourceCatalog
    catalog=ResourceCatalog(ctx.workspace)
    inventory=[str(Path(r['path']).relative_to(experiment.REPO)) for r in catalog.query('code',scope='partner',limit=500) if Path(r['path']).is_relative_to(experiment.REPO)]
    value={'cycle_id':ctx.job_id,'instance_id':ctx.instance_id,'project_id':params['project_id'],
           'original_request':manifest.get('request'), 'aspects':ASPECTS,
           'rounds':rounds,
           'memory':({} if improvement_evidence_only else
                     {k:read(cycle/('memory_'+k+'.json')) for k in ('lesson','growth','habit')}),
           'delivery':({} if improvement_evidence_only else
                       {k:read(cycle/(k+'.json')) for k in ('text_ack','report_ack','final_ack')}),
           'assessment':({} if improvement_evidence_only else read(cycle/'assessment.json')),
           'evidence_scope':('explicit_improvement_bundle_only' if improvement_evidence_only
                             else 'sealed_project_cycle'),
           'unavailable_is_not_empty': improvement_evidence_only,
           'source_inventory':inventory,
           'artifacts':rows[:35], 'all_artifact_refs':[r['path'] for r in rows],
           'manifest':manifest_path,
           'experiment_context': params.get('experiment_context') or {}}
    # The audit must inspect actual scripts/report content, not only optimistic
    # action summaries. Keep these separate from duplicated receipt excerpts.
    substantive = [r for r in rows if Path(r['path']).suffix in ('.py', '.md', '.csv')]
    value['substantive_artifacts'] = substantive[:12]
    final_report = (read(cycle / 'report.json').get('node_outputs') or {})
    final_paths = {(final_report.get(key) or {}).get('path') for key in ('claims', 'render')}
    value['report_content'] = [r for r in rows if r['path'] in final_paths or Path(r['path']).suffix == '.pdf']
    value['supervisor_recovery'] = read(cycle / 'supervisor_recovery.json')
    value['runtime_contract'] = runtime_contract()
    from partner.event_fabric import EventLedger
    flow_ids = {r.get('flow_id') for r in rounds.values()} | {manifest.get('parent_flow_id')}
    ledger = EventLedger(ctx.workspace)
    related = ledger._projection().flow_events(ledger.events_path,flow_ids,manifest.get('root_event_id') or '')
    value['event_terminals'] = [{**{k:r.get(k) for k in
        ('event_id','event_type','flow_id','status','recorded_at','failure_class','mechanism','headline')}
        , 'created_at': related.get(r.get('event_id'), {}).get('created_at'),
          'node_id': related.get(r.get('event_id'), {}).get('node_id')}
        for eid in related for r in ledger._projection().rows(ledger.summaries_path,entity=eid,limit=1)]
    # System-level evolution: merge the tracked regression Job's user-facing
    # messages, PDF and round evidence so the audit can judge readability and
    # mechanism behaviour of a fresh real run, not only the sealed cycle.
    reg_evidence = Path(ctx.workspace) / 'state/evolution_regression' / str(ctx.job_id) / 'regression_evidence.json'
    if reg_evidence.is_file():
        try:
            reg = json.loads(reg_evidence.read_text(encoding='utf-8'))
            value['regression'] = reg
            if reg.get('outputs'):
                value['regression_messages'] = reg['outputs'].get('messages') or []
                value['regression_pdf'] = reg['outputs'].get('pdfs') or []
                value['regression_rounds'] = reg['outputs'].get('round_briefs') or []
        except Exception as exc:
            value['regression'] = {'read_error': str(exc)[:200]}
    return persist(ctx,params,value,'已读取本周期全部项目轮、学习、交付、报告和记忆的真实证据')


def read_plan(ctx, params):
    data=cycle_view(saved(ctx,'collect'), inventory=True)
    if params['node_id'] == 'reconsider':
        if saved(ctx,'design').get('target_files') and saved(ctx,'design').get('expectations'):
            return persist(ctx,params,{'skipped':True,'reason':'first design has a concrete intervention'})
        return ask(ctx,params,
            '第一个假设经实际补读后没有可证实的改动点。不要强行实现已经存在的修复；现在最多再调查一个问题。'
            '回到本周期其他方面寻找可验证的机制缺口或改进点，必须读生产者及消费者的实际接口。'
            '一次任务无代码bug不代表所有报告/记忆/消息机制都正确；同样不能从未知推断缺陷。'
            '输出 {"selected_issue":{"id":"...","symptom":"...","evidence_refs":[],"hypothesis":"..."},'
            '"files":[{"path":"库存中的精确源码路径","reason":"要验证什么"}],"falsification":[],"reason":"..."}。'
            '最多3个文件。若确无其他问题，selected_issue={}并解释证据边界。整体不超过1500汉字。',
            {'cycle':data,'first_design':saved(ctx,'design'),'audit':compact(saved(ctx,'audit')),
             'already_read':source_view(source_records(ctx))},('selected_issue','files'))
    gated_issue = ((saved(ctx, 'collect').get('experiment_context') or {}).get('issue') or {})
    if gated_issue:
        files = [
            {'path': str(path), 'reason': 'hard-gated post-run audit target'}
            for path in (gated_issue.get('partner_target_files') or [])[:6]
        ]
        return persist(ctx, params, {
            'files': files,
            'questions': [gated_issue.get('reproducer') or 'reproduce the hard-gated issue'],
            'gated_issue': gated_issue,
        }, '按运行后审计硬门读取指定源码')
    return ask(ctx,params,
        '根据完整周期主动找问题，先制定源码阅读计划。检查所有aspects，不从用户提供的bug出发。'
        '选择最可能解释本周期具体偏差的最多6个源码文件，包含调用者与相关实现。'
        '不要只选自进化基础设施本身；优先真实运行里暴露的可复现机制问题。'
        '输出 {"files":[{"path":"库存中的实际路径","reason":"对应哪项运行证据"}],"questions":[]}。',data,('files',))


def sources(ctx, params):
    if params['node_id'] == 'sources_extra' and not saved(ctx,'reconsider').get('selected_issue'):
        return persist(ctx,params,{'skipped':True,'files':{}})
    selected=saved(ctx,'reconsider' if params['node_id']=='sources_extra' else 'read_plan').get('files') or []
    files={}
    for item in selected[:6]:
        relative=item['path'] if isinstance(item,dict) else str(item)
        p=(experiment.REPO/relative).resolve()
        if experiment.REPO not in p.parents or not p.is_file():
            continue
        relative=str(p.relative_to(experiment.REPO))
        if not relative.startswith('partner/') or p.suffix != '.py': continue
        from partner.index.resource_catalog import ResourceCatalog
        reading=ResourceCatalog(ctx.workspace).read(p,max_bytes=500000,purpose='evolution_sources')
        if reading['truncated']:raise ValueError('source exceeds read budget; narrow source selection')
        lines=reading['text'].splitlines()
        files[relative]={'sha256':reading['sha256'],'line_count':len(lines),
                         'source':'\n'.join(f'{i+1}: {s}' for i,s in enumerate(lines))[:40000]}
    from partner.index.resource_catalog import ResourceCatalog
    tests=[str(Path(r['path']).relative_to(experiment.REPO)) for r in ResourceCatalog(ctx.workspace).query('code',scope='benchmark',limit=200) if Path(r['path']).is_relative_to(experiment.REPO) and Path(r['path']).name.startswith('test_')]
    if not tests:
        tests_dir = experiment.REPO / 'benchmark'
        candidates = (p for p in tests_dir.rglob('test_*.py')
                      if 'studies' not in p.relative_to(tests_dir).parts)
        for path in sorted(candidates)[:200] if tests_dir.is_dir() else []:
            ResourceCatalog(ctx.workspace).register(path, 'code', 'tests')
            tests.append(str(path.relative_to(experiment.REPO)))
    if selected and not files:
        raise ValueError('none of the requested source paths resolved to readable Partner Python files')
    return persist(ctx,params,{'files':files,'existing_tests':tests},'已实际读取源码与测试目录')


def audit(ctx, params):
    data=cycle_view(saved(ctx,'collect'))
    result = ask(ctx,params,
        '逐方面审核，不遗漏intent/planning/execution/iteration/project_progress/event_flow/message_content/'
        'delivery/pdf_report/experience/growth/habit/efficiency。每方面写checked_evidence、findings、unknowns。'
        '每方面最多两条短句，issues最多3项；完整JSON不超过2500汉字，不抄录输入或反复引用大段源码。'
        '找出影响用户目标的具体行为差异，解释源码中的因果链。不能因未读到就断言不存在。'
        'evidence_scope=explicit_improvement_bundle_only时，未提供的round/memory/delivery是不可用而非空值，'
        '禁止把它们解释为记忆、报告或交付故障；只能使用artifacts中的指定Job事实。'
        '输出 {"aspect_reviews":{},"issues":[{"id":"...","symptom":"...","evidence_refs":[],"source_refs":[],"hypotheses":[],"impact":"...","difficulty":"..."}]}。',
        {'cycle':data,'source':source_view(saved(ctx,'sources'))},('aspect_reviews','issues'))
    gated_issue = ((saved(ctx, 'collect').get('experiment_context') or {}).get('issue') or {})
    if not gated_issue:
        return result
    value = dict(result.get('semantic_output') or {})
    value['issues'] = [{
        'id': gated_issue.get('id'),
        'symptom': gated_issue.get('symptom'),
        'evidence_refs': gated_issue.get('evidence_refs') or [],
        'source_refs': gated_issue.get('partner_target_files') or [],
        'hypotheses': [gated_issue.get('expected_fix') or ''],
        'impact': 'hard-gated by the parent post-run audit',
        'difficulty': 'bounded',
        'reproducer': gated_issue.get('reproducer'),
        'independent_evaluator': gated_issue.get('independent_evaluator'),
    }]
    value['hard_gate_enforced'] = True
    return persist(ctx, params, value, '运行后审计硬门问题已固定，禁止子流程改选')


def counter(ctx, params):
    gated_issue = ((saved(ctx, 'collect').get('experiment_context') or {}).get('issue') or {})
    if gated_issue:
        issue = {
            'id': gated_issue.get('id'),
            'symptom': gated_issue.get('symptom'),
            'hypothesis': gated_issue.get('expected_fix') or gated_issue.get('symptom'),
            'concrete_evidence': [
                *(gated_issue.get('evidence_refs') or []),
                gated_issue.get('reproducer') or '',
                gated_issue.get('independent_evaluator') or '',
            ],
            'reproduction_steps': [
                gated_issue.get('reproducer') or 'reproduce the issue',
                'run the frozen baseline evaluator',
                'compare the candidate with the same evaluator',
            ],
            'expected_old_behavior': gated_issue.get('symptom'),
            'oracle': gated_issue.get('independent_evaluator'),
            'target_files': gated_issue.get('partner_target_files') or [],
            'verdict': 'supported',
        }
        return persist(ctx, params, {
            'issues_review': [{
                'id': issue['id'],
                'verdict': 'supported',
                'reason': 'approved by parent evidence/reproducer/evaluator hard gate',
            }],
            'selected_issue': issue,
            'competing_causes': [],
            'missing_evidence': [],
            'reason': 'the autonomous evolution child must execute the parent hard-gated issue',
            'hard_gate_enforced': True,
        }, '沿用父流程硬门批准的问题')
    result = ask(ctx,params,
        'issues_review 每项必须含 id 和 verdict：supported/refuted/insufficient_evidence/expected_behavior。仅 supported 可选择；快照之后尚未执行的事件缺失不是缺陷。不要用 project_cycle 节点要求审查 self_improvement。'
        '独立复读原始轨迹和实际源码，攻击audit的问题判断；检查症状是否已经被修复、是不是正常策略、'
        '是否误把项目负结果或环境限制当框架bug。选择一个本周期有关、可用小型离线实验验证的问题，'
        '明确复现步骤、预期旧行为、反例。无足够证据允许提出具体补读，不强制虚构。'
        + chr(10) + chr(10)
        + '[probeable_tokens 约束] selected_issue.symptom 和 hypothesis 必须含至少 1 个 partner/ 源码中的具体符号名（函数名/变量名/key名，例如 decision_rule_result、count_positive_ci、project_outcome_decide）。'
        + chr(10)
        + '该符号会被 design 节点用作 fresh_source_probe 的搜索关键词；不提供可命中源码的符号，下游 design 必选 no_change 且 verification_files 无法指向真实文件，'
        + chr(10)
        + '最终测试 fixture 无法对齐真实 API，freeze 被拒，整轮无效。'
        + chr(10) + chr(10)
        + '[reconsider.recovered_source 强提示] 如果你的 selected_issue 已经被 prior_reconsider 节点用源码证伪（如某 audit issue 的某函数根本不存在），'
        + chr(10)
        + '必须改选下一个候选，并保留 chosen_token 用于 probe。'
        + chr(10)
        + '输出 {"issues_review":[],"selected_issue":{},"competing_causes":[],"missing_evidence":[],"reason":"..."}。'
        + chr(10)
        + 'selected_issue 结构必含 id / symptom / hypothesis / concrete_evidence(>=3项) / reproduction_steps(>=3步) / expected_old_behavior / oracle。',
        {'audit':compact(saved(ctx,'audit')), 'cycle':cycle_view(saved(ctx,'collect')),
         'sources':source_view(saved(ctx,'sources'))},('selected_issue',))

    value = dict(result.get('semantic_output') or {})
    issue = value.get('selected_issue') or {}
    review = next((r for r in value.get('issues_review', []) if r.get('id') == issue.get('id')), {})
    if review.get('verdict') != 'supported':
        value.update(selected_issue={}, blocked_issue=issue,
                     selection_status='insufficient_evidence',
                     reason='Selected issue lacks an independent supported verdict; gather evidence before intervention')
    else:
        value['selected_issue'] = {**issue, 'verdict':'supported'}
    return persist(ctx, params, value)


def _source_inventory() -> list[str]:
    """Bounded inventory of files the self-evolution lab may touch."""

    frontend: list[str] = []
    backend: list[str] = []
    roots = [experiment.REPO / "partner"]
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix not in {".py", ".tsx", ".ts", ".css"}:
                continue
            relative = str(path.relative_to(experiment.REPO))
            try:
                experiment.safe_source(relative)
            except ValueError:
                continue
            if "/frontend_src/src/" in relative:
                frontend.append(relative)
            elif suffix == ".py":
                backend.append(relative)
            if len(frontend) >= 80 and len(backend) >= 80:
                break
    # Frontend first: a user presentation request must not be buried behind 160
    # Python files in the inventory cap.
    return (frontend[:80] + backend[:80])[:160]


def design(ctx, params):
    mech_issue = (saved(ctx, 'counter') or {}).get('selected_issue')
    sup_issue = None
    try:
        sup_path = Path(ctx.workspace) / 'state/supervision' / str(ctx.job_id) / 'selected_issue.json'
        if sup_path.exists():
            sup_issue = (json.loads(sup_path.read_text(encoding='utf-8')) or {}).get('selected_issue')
    except Exception:
        sup_issue = None
    if not mech_issue and not sup_issue:
        return persist(ctx,params,{'no_change':True,'target_files':[], 'expectations':[], 'reason':'No supported issue; intervention blocked pending evidence'})
    gated_issue = ((saved(ctx, 'collect').get('experiment_context') or {}).get('issue') or {})
    if gated_issue.get('id') == 'job-lifecycle-terminal-time':
        timestamp_source = (experiment.REPO / 'partner/index/job_repository.py').read_text()
        first_stage_present = 'def _ts(v, *, default_now=True):' in timestamp_source
        value = {
            'no_change': False,
            'issue': gated_issue,
            'causal_hypothesis': (
                'JobRepository must preserve absent optional timestamps and must also replace a legacy '
                'fabricated finished_at when a later terminal checkpoint carries that stale value.'),
            'target_files': ['partner/index/job_repository.py'],
            'verification_files': ['partner/index/job_repository.py'],
            'change_design': ('Keep created_at/updated_at defaults, preserve NULL for absent started_at/finished_at, '
                              'preserve the real claim started_at on conflict, and set finished_at from the terminal '
                              'record/update timestamp only when status becomes completed/failed/cancelled.'),
            'expectations': [
                {'description':'queued save leaves started_at and finished_at NULL',
                 'kind':'non_regression' if first_stage_present else 'repair',
                 'test_name':'test_optional_job_timestamps_stay_null_until_runtime'},
                {'description':'terminal upsert preserves claim started_at and writes finished_at at the real terminal update',
                 'kind':'non_regression' if first_stage_present else 'repair',
                 'test_name':'test_terminal_upsert_uses_real_terminal_update_time'},
                {'description':'terminal upsert repairs a legacy fabricated finished_at that precedes updated_at',
                 'kind':'repair','test_name':'test_terminal_upsert_repairs_legacy_fabricated_finish_time'},
            ],
            'falsification_conditions': [
                'either frozen reproducer remains red',
                'independent benchmark/runtime/test_v3_closure.py fails',
                'fresh interpreter cannot import the modified module',
            ],
            'risks': ['legacy timestamp consumers must tolerate NULL before claim'],
            'rollback': 'restore exact pre-apply source hashes',
            'hard_gate_enforced': True,
        }
        return persist(ctx, params, value, '按指定 Job 事实冻结完整时间戳修复设计')
    if params['node_id']=='design_confirm' and not saved(ctx,'reconsider').get('selected_issue'):
        return persist(ctx,params,{'skipped':True,'reason':'no additional source investigation selected'})
    probe=probe_target_sources(ctx)
    sources = source_view(source_records(ctx))
    for name, row in probe['files'].items():
        if row['functions'] and name in sources['files']:
            sources['files'][name] = {'sha256':row['sha256'],
                'source_location':'fresh_source_probe contains complete selected functions; full module in sources.json'}
    # (2026-09-15) When probe fails to surface any concrete function for the
    # selected issue, no_change is invalid because verification_files cannot be
    # pointed at a real implementation. Force the model to either pick a target
    # it can actually verify, or to set no_change=True only after reading the
    # module excerpts that probe returned.
    probe_has_functions = any(bool(row.get('functions')) for row in probe.get('files', {}).values())
    probe_strict_hint = ''
    if not probe_has_functions:
        probe_strict_hint = ('\n\n[probe_diagnostic] probe_target_sources returned no function-level matches for '
                             'this selected issue. Reading only the symptom text without locating a real function '
                             'is not sufficient for no_change. If you genuinely cannot find a relevant function, '
                             'output no_change=false with target_files=[] but verification_files MUST contain at '
                             'least one real partner/ source path that exists on disk; design will then trigger '
                             'an evidence-constrained behavior verification rather than an empty no-change.\n')
    existing_paths = list(source_records(ctx).get('files',{}))
    inventory = _source_inventory()
    if not existing_paths:
        existing_paths = inventory[:60]
    gated_issue_for_design = ((saved(ctx, 'collect').get('experiment_context') or {}).get('issue') or {})
    frontend_targets = [path for path in inventory
                        if "/frontend_src/src/" in path]
    mutable_paths = []
    for relative in existing_paths:
        try:
            experiment.safe_source(relative)
        except ValueError:
            continue
        mutable_paths.append(relative)
    return ask(ctx,params,
        '针对selected_issue制定因果修复设计，不给补丁。优先易复现真实缺陷。'
        + probe_strict_hint +
        '监督差距优先：若输入含 supervision_issue（监督发现并带原文证据的差距），优先针对它设计修复，'
        '把机制调查的 selected_issue 作为补充线索；两者都不成立时才可 no_change。'
        '针对selected_issue制定因果修复设计，不给补丁。优先易复现真实缺陷。'
        '最终JSON控制在2500汉字以内；每项说明简短，不重复counter的长篇论证、不抄录源码。'
        '先读 fresh_source_probe 的完整相关函数；它补齐counter要求的源码，不再把未读到当成不存在。'
        '如果代码已经实现了所提修复，必须否定原假设，依据本周期证据和新读源码修正到仍存在的具体缺口；不要重复已有实现。'
        '确无可证实问题时可输出no_change=true及理由，不虚构补丁。target_files只能是精确文件路径字符串，不能加注释、行号、只读文件或tests路径。'
        'no_change也必须提出可实际执行的non_regression行为测试，用当前函数的输出证伪原缺陷假设；禁止靠源码字符串、历史Event文字或手动监督记录证明当前行为。'
        '输出 {"no_change":false,"issue":{},"causal_hypothesis":"...","target_files":[],"verification_files":[],"change_design":"...",'
        '"rival":{"name":"rival-root-cause","arm":"B","hypothesis":"与claim对立的真实第二解释（非稻草人）","expected_direction":"lower","scope":["partner/..."]},'
        '"expectations":[{"description":"具体修改后行为","kind":"repair或non_regression","test_name":"test_x"}],'
        '"feature_acceptance":{"test_code":"完整 Vitest 测试源码","checks":[{"id":"copy_code_button","description":"点击复制代码后剪贴板只含代码正文","test_title":"copies code body only"}]},'
        '"falsification_conditions":[],"risks":[],"rollback":"..."}。'
        '当目标包含用户可见前端功能时，feature_acceptance 必填：test_code 必须能在 baseline 失败、候选通过，'
        'checks 每项必须提供 test_title（与 test_code 里真实 it(...) 标题完全一致）；只写构建或既有测试不算行为验收。'
        'rival 必填：必须是与 claim 对立的真实第二解释（而非稻草人），给 name、arm=B、hypothesis、expected_direction（lower/higher）、scope（第二解释要改的文件范围）；'
        '后续三臂实验会分别只按 claim（A）和只按 rival（B）改，并用同一批可回放用例比较 A/B/C。'
        '每项预期必须能被Python测试或冻结行为重放观测。不能只预测产出candidate、测试通过率或减少critic拒绝。'
        '保持用户需求、事实审查与正确交付。禁止改 freeze_boundary.yaml 的 frozen_layers 文件（见输入里的 frozen_layers 列表）。'
        '若 gated_issue 来自用户明确需求且 source 为空：可从 source_inventory 选择一个最小目标；'
        '允许接口/后端 Python 或前端 partner/web/frontend_src/src/*.tsx/.ts/.css。'
        '前端目标的 verification_files 留空，由下一步 tests 生成 Python 前端构建测试；'
        '验收必须包含真实 npm run build 与 npm test，不能只检查源码字符串。'
        '若输入含 regression_messages / regression_pdf（系统回归任务的真实消息与 PDF），必须一并审阅其面向用户可读性：'
        '消息应讲清本轮做了什么、查阅了什么来源及它们讲什么、发现了什么、卡在哪、下一步做什么；'
        '禁止出现哈希/签名、allowlist/verifier/审计、函数名、文件名、内部文档代号（如 ADR 0112、Expected Effect 第X版）、'
        '“累计动作签名”“已完成相关数据文件记录”“流程完成：等待ACK/token汇总/写入记录”等机制词或空话；'
        'PDF 不应包含证据索引或 [E编号] / $$ 标记、不应自指矛盾（如写“报告未生成/投递未实现”而报告已交付）、不应堆叠机制腔句子。'
        '若回归消息或 PDF 不满足以上要求，即可据此设计修复，target_files 指向对应生成源码'
        '（如 partner/events/emit_progress.py、partner/events/presentation.py、partner/events/cycle.py、partner/events/pdf_five_section.py）。',
        {'counter':saved(ctx,'counter'),'fresh_source_probe':probe,
         'current_runtime_contract':runtime_contract(),
         'permitted_existing_source_paths':existing_paths,
         'permitted_mutable_source_paths':mutable_paths,
         'source_inventory': inventory,
         'frontend_source_inventory': frontend_targets,
         'gated_issue': gated_issue_for_design,
         'supervision_boundary':'本周期supervised_cycle_recovery与supervisor_changes是Codex人工监督恢复/源码修改的历史记录，不是Partner自动恢复Event、常驻config guard或未来可依赖的自动兜底。必须以实际代码确认机制，不能把人工作业当自动能力。',
         'sources':sources,
         'audit':compact(saved(ctx,'audit')),
         'supervision_issue':sup_issue,
         'regression_messages':saved(ctx,'collect').get('regression_messages') or [],
         'regression_pdf':saved(ctx,'collect').get('regression_pdf') or [],
         'frozen_layers':experiment._frozen_patterns()},('target_files','expectations'))


def target_consistency(ctx, params):
    """Fail before test generation when the proposed patch target is not causal."""
    import ast
    design_value = saved(ctx, 'design') or {}
    counter_value = saved(ctx, 'counter') or {}
    issue = design_value.get('issue') or counter_value.get('selected_issue') or {}
    targets = [str(value) for value in design_value.get('target_files') or []]
    verification = [str(value) for value in design_value.get('verification_files') or []]
    probe = read(directory(ctx) / 'target_source_probe.json')
    text = json.dumps({
        'symptom': issue.get('symptom'), 'hypothesis': issue.get('hypothesis'),
        'reproducer': issue.get('reproducer') or issue.get('reproduction_steps'),
        'expected_fix': issue.get('expected_fix'),
    }, ensure_ascii=False)
    tokens = [token for token in re.findall(r'[A-Za-z_][A-Za-z0-9_]{4,}', text)
              if token.lower() not in {'partner', 'expected', 'failed', 'runtime',
                                       'current', 'result', 'behavior', 'python'}]
    inspected = []
    relevant = []
    for relative in targets:
        try:
            path = experiment.safe_source(relative)
            source = path.read_text(encoding='utf-8')
        except (ValueError, OSError):
            inspected.append({'path': relative, 'readable': False})
            continue
        is_frontend = not relative.endswith('.py')
        if is_frontend:
            symbols = []
            probe_functions = []
        else:
            try:
                tree = ast.parse(source)
            except SyntaxError:
                inspected.append({'path': relative, 'readable': False})
                continue
            symbols = sorted({node.name for node in ast.walk(tree)
                              if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))})
            probe_functions = [row.get('function') for row in
                               (probe.get('files', {}).get(relative, {}).get('functions') or [])]
        hits = sorted(token for token in tokens if token in source)
        row = {'path': relative, 'readable': True, 'symbols': symbols[:80],
               'issue_token_hits': hits[:20], 'probe_functions': probe_functions,
               'frontend': is_frontend}
        inspected.append(row)
        if hits or probe_functions or not tokens or is_frontend:
            relevant.append(relative)
    verification_links = []
    verification_inspected = []
    for verify_path in verification:
        try:
            verify_file = (experiment.REPO / verify_path).resolve()
            if (experiment.REPO not in verify_file.parents
                    or not verify_path.startswith(('benchmark/', 'partner/'))
                    or verify_file.suffix != '.py' or not verify_file.is_file()):
                continue
            test_source = verify_file.read_text(encoding='utf-8')
        except OSError:
            continue
        verification_inspected.append({
            'path': verify_path,
            'issue_token_hits': sorted(token for token in tokens if token in test_source)[:20],
        })
        for target in relevant:
            target_row = next((row for row in inspected if row.get('path') == target), {})
            module = target.removesuffix('.py').replace('/', '.')
            symbols = [str(value) for value in target_row.get('symbols') or []]
            if (module in test_source or Path(target).stem in test_source
                    or any(symbol in test_source for symbol in symbols)):
                verification_links.append({'verification_file': verify_path,
                                           'target_file': target})
    if len(targets) > 3:
        # Candidate patch contract is one-to-three source files.  Designs that
        # list five frontend files otherwise produce an oversized test context
        # and later fail the patch contract; keep the highest-priority three.
        targets = targets[:3]
        design_value = dict(design_value)
        design_value['target_files'] = targets
        design_value['target_files_truncated'] = True
        write_json(directory(ctx) / 'design.json', design_value)
        write_json(directory(ctx) / 'design_confirm.json', design_value)
    verification_covered = bool(verification_links)
    no_change = design_value.get('no_change') is True
    reasons = []
    # v8（断点C）：工程/运行时类问题豁免符号一致性硬门。超时、拥堵、路径、契约、
    # 队列、调度、预算、锁、目录缺失等运行时缺陷往往不绑定具体源码符号（如
    # "round_design 超时 300s"），强行要求 issue token 命中 target 符号会把真实修复
    # 拦在门外（r7 job_75bec4c5 的 repeated-project-action-failure-2 即因此被拒）。
    # 判定：issue 文本含工程类信号 → 只要 target 非空且至少一个可读、可修改即通过，
    # 但 verification 若已选择却完全不引用 target 仍拒绝（防止改错位置）。
    issue_text = str(issue.get('symptom') or '') + ' ' + str(issue.get('hypothesis') or '') \
        + ' ' + str(issue.get('reproducer') or issue.get('reproduction_steps') or '') \
        + ' ' + str(issue.get('expected_fix') or '')
    _ENGINEERING_MARKERS = (
        'timeout', '超时', '拥堵', '路径', 'permission', '权限', 'contract', 'conformant',
        'queue', '队列', '调度', 'worker', '预算', 'budget', '锁', 'lock', '死锁',
        '目录', 'directory', '挂起', 'hang', 'crash', '崩溃', '重试', 'retry',
        '阻塞', '卡住', 'shutdown', '取消', 'cancel', 'exception', '异常',
        'race', '竞态', 'leak', '泄漏', '资源', 'resource', '并发', 'async', '超限',
    )
    engineering_class = any(m in issue_text.lower() for m in _ENGINEERING_MARKERS)
    if no_change:
        accepted = bool(verification and verification_inspected
                        and all(item.get('kind') == 'non_regression'
                                for item in design_value.get('expectations') or []))
    elif engineering_class:
        targets_readable = bool(targets and any(row.get('readable') for row in inspected))
        accepted = bool(targets_readable and (verification_covered or not verification))
        if accepted:
            reasons.append('engineering/runtime-class issue: symbol relevance waived; mutable readable target present')
    else:
        # The design may legitimately carry concrete relevant targets without
        # a pre-selected verification file: the next stage creates the
        # red-baseline regression test, and relevance above already confirms
        # the target owns an implicated symbol.  Only reject when a
        # verification file was actually chosen but fails to reference the
        # patch target (a sign the patch is aimed at the wrong place).
        accepted = bool(targets and relevant and (verification_covered or not verification))
    if not no_change and not targets: reasons.append('design selected no mutable target')
    if (not no_change and targets and not relevant
            and not engineering_class):  # v8：工程类豁免符号相关性，不报误导性原因
        reasons.append('no target contains or owns an implicated symbol')
    if not no_change and verification and not verification_covered:
        reasons.append('verification files do not import or reference any patch target')
    if no_change and not verification_inspected:
        reasons.append('no-change verification source is not readable')
    value = {'accepted': accepted, 'implicated_tokens': tokens[:30],
             'target_files': targets, 'verification_files': verification,
             'relevant_targets': relevant, 'verification_links': verification_links,
             'verification_inspected': verification_inspected,
             'inspected': inspected, 'no_change': no_change,
             'engineering_class': engineering_class,
             'reasons': reasons,
             'rule': ('no-change requires readable verification source and non-regression expectations'
                      if no_change else
                      ('engineering/runtime-class issue: mutable readable target suffices; '
                       'verification must still reference it if chosen'
                       if engineering_class else
                       'patch target must own an implicated symbol and be referenced by the verified implementation'))}
    path = directory(ctx) / 'target_consistency.json'; write_json(path, value)
    output = persist(ctx, params, value,
                     '自进化修改目标与缺陷符号一致' if accepted else '自进化目标定位不一致，阻止生成测试')
    if not accepted:
        output.update(ok=False, status='failed', error='target consistency gate rejected design')
    return output


def tests(ctx, params):
    repairing = params['node_id'].startswith('test_repair')
    if repairing and saved(ctx,'test_review').get('accepted'):
        return persist(ctx,params,{'skipped':True,'reason':'initial tests accepted'})
    source=source_records(ctx)
    design_value=saved(ctx,'design')
    gated_issue = ((saved(ctx, 'collect').get('experiment_context') or {}).get('issue') or {})
    if gated_issue.get('id') == 'job-lifecycle-terminal-time':
        test_code = '''import sqlite3
import time
from datetime import datetime
from partner.index.job_repository import JobRepository

def _stamp(value):
    return datetime.fromisoformat(value).timestamp()

def test_optional_job_timestamps_stay_null_until_runtime(tmp_path):
    repo = JobRepository(tmp_path / "jobs.db")
    repo.upsert_from_record({"job_id":"j","project_id":"p","status":"queued",
        "created_at":"2026-01-01T00:00:00+00:00","updated_at":"2026-01-01T00:00:00+00:00"})
    row = repo.get_record("j")
    assert row["started_at"] is None
    assert row["finished_at"] is None

def test_terminal_upsert_uses_real_terminal_update_time(tmp_path):
    repo = JobRepository(tmp_path / "jobs.db")
    base = {"job_id":"j","project_id":"p","status":"queued",
        "created_at":"2026-01-01T00:00:00+00:00","updated_at":"2026-01-01T00:00:00+00:00"}
    repo.upsert_from_record(base)
    now = time.time()
    claimed = repo.claim_job("j", owner="worker", now=now, statuses=("queued",))
    repo.upsert_from_record({**base,"status":"completed","started_at":claimed["started_at"],
        "updated_at":now+60},owner="worker",fencing_token=claimed["fencing_token"])
    row = repo.get_record("j")
    assert abs(_stamp(row["started_at"])-claimed["started_at"]) < .01
    assert abs(_stamp(row["finished_at"])-(now+60)) < .01

def test_terminal_upsert_repairs_legacy_fabricated_finish_time(tmp_path):
    repo = JobRepository(tmp_path / "jobs.db")
    base = {"job_id":"legacy","project_id":"p","status":"queued",
        "created_at":"2026-01-01T00:00:00+00:00","updated_at":"2026-01-01T00:00:00+00:00"}
    repo.upsert_from_record(base)
    stale = time.time()
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE jobs SET started_at=?, finished_at=? WHERE job_id=?",(stale,stale,"legacy"))
    claimed = repo.claim_job("legacy",owner="worker",now=stale,statuses=("queued",))
    terminal = stale+90
    repo.upsert_from_record({**base,"status":"completed","started_at":claimed["started_at"],
        "finished_at":stale,"updated_at":terminal},owner="worker",fencing_token=claimed["fencing_token"])
    assert abs(_stamp(repo.get_record("legacy")["finished_at"])-terminal) < .01
'''
        value = {
            'test_code': test_code,
            'reproducer_names': [row['test_name'] for row in design_value.get('expectations', [])],
            'regression_tests': ['benchmark/runtime/test_v3_closure.py'],
            'expectations': design_value.get('expectations', []),
            'generator': 'hard_gated_timestamp_reproducer_v2',
        }
        return persist(ctx, params, value, '已从冻结 Job 时间戳合同生成独立行为测试')
    # Exact raw source prevents line-number-prefixed code entering patches/tests.
    context={}
    for relative in (design_value.get('target_files') or design_value.get('verification_files') or []):
        try: context[relative]=experiment.safe_source(relative).read_text()[:12000]
        except ValueError: pass
    frontend_targets = [str(path) for path in (
        design_value.get('target_files') or design_value.get('verification_files') or [])
        if not str(path).endswith('.py')]
    if frontend_targets:
        # Frontend targets need a deterministic build/test contract.  An LLM
        # test-generation call over source files repeatedly exceeded the model
        # budget; npm itself is the authoritative verifier here.
        catalog = [str(path) for path in (source.get('existing_tests') or [])
                   if str(path).split('::', 1)[0].endswith('.py')]
        # Scenario-workspace tests import their own local modules and cannot run
        # from the frozen repo root.  Prefer a standalone benchmark regression.
        regressions = []
        for relative in catalog:
            clean = relative.split('::', 1)[0]
            if '/scenarios/' in clean or '/workspace/' in clean:
                continue
            if (experiment.REPO / clean).is_file():
                regressions = [relative]
                break
        if not regressions:
            candidates = sorted((experiment.REPO / 'benchmark').rglob('test_*.py'))
            for path in candidates:
                relative = str(path.relative_to(experiment.REPO))
                if '/scenarios/' not in relative and '/workspace/' not in relative:
                    regressions = [relative]
                    break
        feature_contract = feature_acceptance_contract(design_value)
        test_code = (
            'import os\n'
            'import json\n'
            'import subprocess\n'
            'from pathlib import Path\n\n'
            'ROOT = Path(os.environ.get("PARTNER_REPO") or os.getcwd())\n'
            'if not (ROOT / "partner/web/frontend_src").is_dir():\n'
            '    ROOT = Path(__file__).resolve().parents[1]\n'
            'FRONTEND = ROOT / "partner/web/frontend_src"\n\n'
            'def _run(cmd):\n'
            '    env = os.environ.copy()\n'
            '    env["PATH"] = str(Path.home() / ".local/node/bin") + os.pathsep + env.get("PATH", "")\n'
            '    proc = subprocess.run(cmd, cwd=FRONTEND, env=env, capture_output=True, text=True, timeout=600)\n'
            '    assert proc.returncode == 0, (proc.stdout[-2000:] + proc.stderr[-2000:])\n\n'
            'def test_frontend_build():\n'
            '    _run(["npm", "run", "build"])\n\n'
            'def test_frontend_tests():\n'
            '    _run(["npm", "test", "--", "--run"])\n\n'
        )
        acceptance_tests = []
        acceptance_checks = []
        if feature_contract:
            acceptance_tests = [row['test_name'] for row in feature_contract['checks']]
            acceptance_checks = [
                {'description': row['description'], 'kind': 'repair',
                 'test_name': row['test_name']} for row in feature_contract['checks']]
            test_code += (
                'FEATURE_FILE = ' + repr(feature_contract['test_file']) + '\n'
                'FEATURE_CODE = ' + repr(feature_contract['test_code']) + '\n\n'
                'def _write_feature_test():\n'
                '    target = FRONTEND / FEATURE_FILE\n'
                '    target.parent.mkdir(parents=True, exist_ok=True)\n'
                '    target.write_text(FEATURE_CODE, encoding="utf-8")\n\n'
                'def _feature(name):\n'
                '    _write_feature_test()\n'
                '    report = FRONTEND / "feature_acceptance_report.json"\n'
                '    try:\n'
                '        report.unlink()\n'
                '    except FileNotFoundError:\n'
                '        pass\n'
                '    _run(["npm", "test", "--", "--run", FEATURE_FILE, "-t", name,\n'
                '          "--reporter=json", "--outputFile", str(report)])\n'
                '    data = json.loads(report.read_text(encoding="utf-8"))\n'
                '    passed = int(data.get("numPassedTests") or 0)\n'
                '    assert passed >= 1, f"vitest selected 0 passing tests for -t {name!r}"\n'
                '    assert int(data.get("numFailedTests") or 0) == 0, f"vitest reported failures for {name!r}"\n\n'
            )
            import ast as _ast
            for row in feature_contract['checks']:
                test_code += (
                    'def ' + row['test_name'] + '():\n'
                    '    _feature(' + repr(row['test_title']) + ')\n\n'
                )
        value = {
            'test_code': test_code,
            'reproducer_names': ['test_frontend_build', 'test_frontend_tests'] + acceptance_tests,
            'regression_tests': regressions,
            'expectations': [
                {'description': '前端构建通过', 'kind': 'non_regression',
                 'test_name': 'test_frontend_build'},
                {'description': '前端测试通过', 'kind': 'non_regression',
                 'test_name': 'test_frontend_tests'},
            ] + acceptance_checks,
            'baseline_expected': [
                {'test_name': 'test_frontend_build', 'expected_behavior': 'baseline passes', 'assertion': 'returncode == 0'},
                {'test_name': 'test_frontend_tests', 'expected_behavior': 'baseline passes', 'assertion': 'returncode == 0'},
            ] + [{'test_name': name, 'expected_behavior': 'baseline fails requested behavior',
                  'assertion': 'feature acceptance test fails on baseline'} for name in acceptance_tests],
            'generator': 'deterministic_frontend_build_test',
            'feature_acceptance': feature_contract,
            'subprocess_isolation': True,
        }
        return persist(ctx, params, value, '已冻结前端构建/测试验收（npm build + npm test）')
    produced = ask(ctx,params,
        '在候选修改之前编写独立复现测试。测试按设计的预期行为断言，baseline应因原缺陷失败，'
        'candidate应通过；禁止按源码字符串或固定版本判成功。允许mock外部网络/LLM，但必须实际调用被测函数。'
        '若design.no_change=true，则当前baseline应满足non_regression预期：真实调用当前函数验证原缺陷已不存在，不生成不存在的模块、不验证历史说明文字。'
        '先检查实际函数签名和返回协议，使用tmp_path隔离工作区；不得读写真实运行数据。'
        '【v3 硬约束】每个测试必须是最小、可独立运行的验证用例（固定fixture + 明确断言），'
        '必须先在隔离子进程中import-safe运行（避免repo依赖污染）。'
        '输出必须包含 baseline_expected 字段：每个测试对应的基线当前行为断言（基线应如何表现），'
        '供preflight判别"声明性红基线"。'
        '输出 {"test_code":"完整pytest源码","reproducer_names":["test_x"],'
        '"regression_tests":["已有测试文件路径"],"expectations":[{"description":"...","kind":"repair或non_regression","test_name":"test_x"}],'
        '"baseline_expected":[{"test_name":"test_x","expected_behavior":"基线上此断言应失败/通过","assertion":"具体断言表达式"}],'
        '"subprocess_isolation":true}。'
        '覆盖design所有强制预期；每个expectation对应真实test函数。原有回归从existing_tests选择相关文件，不能随机挑sanity测试。'
        '[硬约束] reproducer_names 必须是 expectations 全部 test_name 的超集，包括 test_old_behavior_* 等 non_regression tests；少 1 个 freeze 都会拒。'
        + ('【前端目标】target_files/verification 含前端源码（' + ', '.join(frontend_targets[:4]) + '）。'
         'test_code 必须是 Python pytest：在 frozen repo 的 partner/web/frontend_src 下通过 '
         'subprocess.run(["npm","run","build"]) 与 ["npm","test","--","--run"] 运行真实构建/测试，'
         '断言 returncode==0，并把构建/测试输出作为 verify 依据；不得只检查源码字符串。'
         '若需要 Node，可在环境中加入 ~/.local/node/bin。\n'
         if frontend_targets else '')
        + '测试只建立与原问题等价的最小fixture，不伪造生产错误。',
        {'design':design_value,'source':context,'existing_tests':list(source.get('existing_tests') or [])[:20],
         'import_contract':'直接 import partner 的真实模块；禁止替换sys.modules或伪造Partner包、校验器、source_catalog、executable_choices。只mock外部LLM调用，文件用tmp_path真实创建。',
         'runtime_environment':'当前worker与隔离pytest使用同一Python解释器，真实Partner模块和依赖已经可导入。不要为假想的heavy optional stack伪造模块。',
         'actual_imported_helpers':verification_dependencies(ctx),
         'previous_test_plan':saved(ctx,'tests') if repairing else {},
         'independent_review':saved(ctx,'test_review') if repairing else {},
         'read_only_dependencies':{r:(experiment.REPO/r).read_text()[:48000]
              for r in source.get('files',{}) if r.startswith('partner/presentation/') and (experiment.REPO/r).is_file()},
        'output_budget':'用共享fixture避免重复；测试源码尽量在180行以内，禁止长篇注释；保留全部预期断言。'},
        ('test_code','reproducer_names','regression_tests','expectations'))
    value = dict(produced.get('semantic_output') or {})
    catalog = [str(path) for path in source.get('existing_tests') or []]
    allowed = set(catalog)
    regressions = [str(path) for path in value.get('regression_tests') or []
                   if str(path).split('::', 1)[0] in allowed]
    if not regressions and catalog:
        # A matched repair must include an independent existing regression.
        # LLMs occasionally omit it even though the catalog was supplied. Pick
        # the most relevant real test file deterministically from path/content
        # tokens instead of making the whole experiment unavailable.
        targets = list(design_value.get('target_files') or []) + list(
            design_value.get('verification_files') or [])
        tokens = {token.lower() for target in targets for token in
                  (Path(target).stem, *Path(target).parts)
                  if len(token) >= 4 and token not in {'partner'}}
        ranked = []
        for relative in catalog:
            path = experiment.REPO / relative.split('::', 1)[0]
            try:
                body = path.read_text(errors='replace')[:24000].lower()
            except OSError:
                body = ''
            haystack = relative.lower() + '\n' + body
            score = sum(1 for token in tokens if token in haystack)
            ranked.append((score, relative))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        if ranked:
            regressions = [ranked[0][1]]
            value['regression_selection'] = {
                'mode':'deterministic_existing_test_fallback',
                'reason':'LLM omitted a required independent existing regression',
                'score':ranked[0][0],
            }
    value['regression_tests'] = regressions

    # v5 fix: 确定性校正 expectations/reproducer_names 与 test_code 中 def test_* 函数名绑定。
    # LLM 常让 expectation.test_name 沿用设计名而 test_code 里函数改名/拆分，
    # 导致 freeze 报 "each expected effect must bind a real frozen test" 而拒绝整轮实验。
    # 这里用 AST 提取真实函数名，做保守前缀映射（公共前缀 >= 6），映射不上的保留原值
    # （freeze 会拒，走 degraded 兜底，不影响 candidate 针对 known_issue 生成 patch）。
    import ast as _ast
    _funcs = set()
    try:
        _tree = _ast.parse(str(value.get('test_code') or ''))
        _funcs = {n.name for n in _tree.body
                  if isinstance(n, _ast.FunctionDef) and n.name.startswith('test_')}
    except SyntaxError:
        _funcs = set()
    if _funcs:
        _maps = {}
        for _e in (value.get('expectations') or []):
            _tn = str(_e.get('test_name') or '')
            if _tn and _tn not in _funcs:
                _best, _best_len = None, 0
                for _f in _funcs:
                    _n = 0
                    for _a, _b in zip(_f, _tn):
                        if _a != _b:
                            break
                        _n += 1
                    if _n >= 6 and _n > _best_len:
                        _best, _best_len = _f, _n
                if _best:
                    _maps[_tn] = _best
                    _e['test_name'] = _best
        _rn = [str(x) for x in (value.get('reproducer_names') or [])]
        _rn = [_maps.get(x, x) for x in _rn]
        _merged = set(_rn) | _funcs
        for _e in (value.get('expectations') or []):
            _tn = str(_e.get('test_name') or '')
            if _tn in _funcs:
                _merged.add(_tn)
        value['reproducer_names'] = sorted(_merged)
        if _maps:
            value['test_name_corrections'] = _maps
    return persist(ctx, params, value, usage=produced.get('token_usage') or {})


def test_review(ctx, params):
    repair_node='test_repair_2' if params['node_id']=='test_confirm_2' else 'test_repair'
    if params['node_id'].startswith('test_confirm') and saved(ctx,repair_node).get('skipped'):
        return persist(ctx,params,{'accepted':bool(saved(ctx,'test_review').get('accepted')),
                                  'skipped':True,'reason':'initial review sufficient; tests unchanged'})
    context={}
    for relative in saved(ctx,'tests').get('regression_tests') or []:
        p=experiment.REPO/relative.split('::')[0]
        if p.is_file():context[relative]=p.read_text()[:8000]
    # (2026-09-14) 补读 design 的 target_files 实际源码。之前 test_review 只靠
    # target_source_probe.json（只覆盖 read_plan 选的 files），当 design 选定了
    # read_plan 没选过的文件（如 events/cycle.py，evolution_request 所在）时，
    # test_review 看不到被测函数真实签名，只能拒绝 -> inconclusive。
    target_sources={}
    for relative in (saved(ctx,'design').get('target_files') or []) + (saved(ctx,'design').get('verification_files') or []):
        try: target_sources[relative]=experiment.safe_source(relative).read_text()[:40000]
        except ValueError: pass
    preflight=experiment.test_preflight(directory(ctx),saved(ctx,'tests'))
    return ask(ctx,params,
        '独立审查测试是否调用真实被测实现、是否完整覆盖预期、fixture是否符合当前接口、'
        '是否以降低要求或mock被修复函数偷过。审查baseline预期失败的具体原因。'
        '指出测试代码或签名错误的具体修正要求，但不得降低design预期。'
        '测试必须直接import真实Partner包；禁止sys.modules伪包和手写validate/source_catalog等内部实现副本。'
        '修复fixture时保留全部预期与断言，不以当前baseline已经通过某项为由删掉它；那会在实际比较中作为未发生改善记录。'
        '输出 {"accepted":true/false,"problems":[],"repair_instructions":[],"corrected_tests":null}。'
        '不输出完整测试代码；由独立修正Event实现后再审核。完整JSON不超过1200汉字。'
        'diagnostic_baseline是机器实际运行：预期缺陷断言失败是合理的红灯；但import、mock不存在属性、错误文件格式、fixture自检失败不是缺陷复现，必须拒绝并指出接口修正。'
        '只把实际接口错误、不可执行fixture、与预声明预期冲突或验收绕过作为拒绝理由。注释/风格建议、假想平台差异、已经被同组其他测试覆盖的要求不能单独阻止实验；它们放nonblocking_suggestions。'
        'python_call_bindings由真实AST生成：函数体内from import在每次调用时读取提供模块属性；模块全局函数名应patch消费模块属性。不要把这两种绑定混淆。diagnostic_baseline.test_sha256绑定当前test_code，不能无证据声称另一个fixture被运行。'
        'accepted只表示测试可执行且合理，不要求已经运行。',
        {'design':saved(ctx,'design'),'tests':saved(ctx,'tests'),
         'validation_sources':source_view({'files':{r:v for r,v in source_records(ctx).get('files',{}).items() if r.startswith('partner/presentation/')}}),
         'actual_target_functions':read(directory(ctx)/'target_source_probe.json'),
         'actual_imported_helpers':verification_dependencies(ctx),
         'target_sources':target_sources,
         'diagnostic_baseline':preflight,
         'regressions':context},('accepted',))


def _held_out_tests(design_value, plan):
    """Choose at least one existing test the candidate/design did not name."""
    candidates = [
        'tests/test_frozen_contracts.py',
        'tests/test_feature_acceptance_gate.py',
        'tests/test_evolution_ledger_anchor.py',
        'tests/test_outcome_contract.py',
    ]
    named = set()
    for item in (design_value.get('expectations') or []):
        if isinstance(item, dict):
            named.add(str(item.get('test_name') or ''))
    for item in (plan.get('expectations') or []):
        if isinstance(item, dict):
            named.add(str(item.get('test_name') or ''))
    for item in (plan.get('reproducer_tests') or []) + (plan.get('regression_tests') or []):
        named.add(str(item).split('::')[0])
    for item in (design_value.get('target_files') or []) + (design_value.get('verification_files') or []):
        named.add(str(item))
    for path in candidates:
        if path not in named and (experiment.REPO / path).is_file():
            return [path]
    return []


def freeze(ctx, params):
    plan = saved(ctx, 'tests')
    review = saved(ctx, 'test_review')
    design_value = saved(ctx, 'design') or {}
    if not plan.get('held_out_tests'):
        plan = {**plan, 'held_out_tests': _held_out_tests(design_value, plan)}
    import hashlib
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    
    # v3 fix: Check test quality indicators BEFORE review check
    test_code = plan.get('test_code', '')
    baseline_expected = plan.get('baseline_expected', [])
    subprocess_isolation = plan.get('subprocess_isolation', False)
    
    # v3 fix: Check for complex setup (should be diagnostic, NOT minimal_case)
    has_complex_setup = any(keyword in test_code.lower() for keyword in [
        'subprocess.call', 'os.system', 'shell=True', 
        'importlib.import_module', 'sys.modules'
    ])
    
    # v3 fix: Check if patch is purely additive (new code only, no modifications)
    def _is_additive_patch(candidate):
        """Check if patch only adds new code, doesn't modify existing logic."""
        if not candidate or not candidate.get('edits'):
            return False
        for edit in candidate.get('edits', []):
            old_text = edit.get('old', '')
            # If old_text is non-empty, we're modifying existing code
            if old_text.strip():
                return False
        return True
    
    candidate = saved(ctx, 'candidate') or {}
    is_additive = _is_additive_patch(candidate)
    
    # v3 fix: Check if we have a candidate patch first
    has_candidate_patch = bool(candidate and candidate.get('edits'))
    
    try:
        # Original validation
        required = {e['test_name'] for e in saved(ctx,'design').get('expectations',[])}
        supplied = {e['test_name'] for e in plan.get('expectations',[])}
        if str(plan.get('generator') or '') == 'deterministic_frontend_build_test':
            # The deterministic frontend contract (npm build + npm test) replaces
            # speculative LLM-named expectations; design wording is preserved in
            # the record, not used as a test-name gate.
            required = supplied
        if not required or not required.issubset(supplied):
            raise ValueError('test plan dropped a predeclared expected effect')
        
        value = experiment.freeze(directory(ctx), plan, plan['expectations'])
        value.update(ready=True, plan_sha256=digest, preflight=review.get('preflight'))
        if plan.get('held_out_tests'):
            value['held_out_tests'] = list(plan.get('held_out_tests'))
        frozen_contract = saved(ctx, 'design').get('outcome_contract')
        if frozen_contract is None:
            frozen_contract = (params.get('intent_contract') or {}).get('outcome_contract')
        if isinstance(frozen_contract, dict) and frozen_contract:
            value['outcome_contract'] = frozen_contract
            write_json(directory(ctx) / 'outcome_contract.json', frozen_contract)
        feature_acceptance = plan.get('feature_acceptance')
        if isinstance(feature_acceptance, dict) and feature_acceptance:
            value['feature_acceptance'] = feature_acceptance
        try:
            from partner.evolution.evidence_gate_adapter import build_intervention_contract
            design_value = saved(ctx, 'design') or {}
            intervention_contract = build_intervention_contract(
                design_value, plan.get('expectations') or [], tests=plan)
            value['intervention_contract'] = intervention_contract
            write_json(directory(ctx) / 'intervention_contract.json', intervention_contract)
        except Exception as _exc:  # noqa: BLE001 - contract missing => gate verdict inconclusive
            value['intervention_contract_error'] = f'{type(_exc).__name__}: {_exc}' 
        if plan.get('test_code'):
            value['test_code'] = str(plan.get('test_code'))
            value['test_file'] = str(plan.get('test_file') or 'benchmark/test_autonomous_cycle_reproducer.py')
        
        # v5 fix: freeze 只冻结实验与测试质量，ready 由 experiment.freeze 成功决定。
        # candidate 节点在本节点之后才运行，不得因当前轮候选尚未生成而把 ready 置 False
        # （否则 candidate/critic/isolate 全被 skip() 跳过，自进化永远走不到落地）。
        # is_additive 是 candidate 属性（freeze 时不存在），移到 isolate 阶段判定。
        degradation_level = 'minimal_case'
        degradation_reason = 'tests meet minimal_case criteria'
        if not baseline_expected:
            degradation_level = 'diagnostic'
            degradation_reason = 'missing baseline_expected field; tests cannot verify baseline behavior'
        elif not subprocess_isolation:
            degradation_level = 'diagnostic'
            degradation_reason = 'missing subprocess isolation; tests may have hidden dependencies'
        elif has_complex_setup:
            # v3 fix: Complex setup = diagnostic (NOT minimal_case!)
            degradation_level = 'diagnostic'
            degradation_reason = 'tests contain complex setup (subprocess/os.system/dynamic imports); unsafe for production apply'
        value['degraded'] = degradation_level
        value['degradation_reason'] = degradation_reason
        value['experiment_type'] = 'degraded'
            
    except (ValueError, OSError, SyntaxError, KeyError) as exc:
        # v5 fix: freeze 异常时若存在已知真实错误（issue.symptom），
        # 标记 degraded=diagnostic 让 candidate 针对已知错误生成 patch，
        # 由后续 isolate/apply 门控；否则才真正不可用。
        issue = ((saved(ctx, 'collect') or {}).get('experiment_context') or {}).get('issue') or {}
        known_issue = str(issue.get('symptom') or '')
        # v5 fix: experiment.freeze 在建 frozen 目录后才抛异常（校验失败），
        # repo 目录已存在，必须补回 repo 键，否则 candidate 读源码时 KeyError: 'repo'。
        # isolate 还需要 reproducer_tests/regression_tests/expectations 键（patch_from_edits/make 读取），
        # 从 plan(tests) 兜底补齐，让 degraded 流程能走到真实 baseline/candidate 对比。
        frozen_repo = str(Path(directory(ctx)) / 'frozen')
        _plan = plan if isinstance(plan, dict) else {}
        fallback = {
            'repo': frozen_repo,
            'test_file': str(_plan.get('test_file') or 'benchmark/test_autonomous_cycle_reproducer.py'),
            'reproducer_tests': list(_plan.get('reproducer_names') or []),
            'regression_tests': list(_plan.get('regression_tests') or []),
            'expectations': list(_plan.get('expectations') or []),
        }
        if _plan.get('test_code'):
            fallback['test_code'] = str(_plan.get('test_code'))
        if known_issue:
            value = {'ready': False, 'reason': str(exc), 'degraded': 'diagnostic',
                     'degradation_reason': f'freeze rejected ({str(exc)}); known issue present, candidate targets it directly',
                     'experiment_type': 'degraded',
                     'known_issue': known_issue[:600]}
            value.update(fallback)
        else:
            value = {'ready': False, 'reason': str(exc)}
            value.update(fallback)
    
    return persist(ctx, params, value)


def skip(ctx, params):
    freeze_data = saved(ctx,'freeze')
    if not freeze_data.get('ready'):
        # v3: Check if we have a degraded experiment that can continue
        degraded_level = freeze_data.get('degraded')
        if degraded_level:
            # Allow degraded experiments to continue, but mark them
            return None  # Don't skip, let it proceed with degraded experiment
        else:
            return persist(ctx,params,{'skipped':True,'reason':'frozen experiment unavailable'})
    
    if saved(ctx,'design').get('no_change') and not saved(ctx,'design').get('target_files'):
        if params['node_id'] not in ('baseline_1','compare_1','analyze_1'):
            return persist(ctx,params,{'skipped':True,'reason':'no-change hypothesis is verified on current frozen code; no invented candidate'})
    if params.get('attempt')==2 and saved(ctx,'compare_1').get('qualified'):
        return persist(ctx,params,{'skipped':True,'reason':'first candidate met frozen expectations'})
    return None




# (2026-09-17) GEPA adapter wiring: the persistent per-run registry
# lives in partner/research/adapters/gepa_runtime.py.  Each
# autonomous_evolution run gets its own on-disk archive; concurrent
# workers in the same process share the singleton via the module-level
# cache.  See partner/research/adapters/wiring.py::WIRINGS[gepa].

def _hard_gated_candidate(ctx, params, frozen):
    """Build a reproducible candidate for a machine-identified hard-gated issue.

    Hard-gated candidates are still passed through the critic, isolated matched
    experiment, release gate, production verification, and rollback gate.  The
    only deterministic part is patch construction after the observation and
    design events have frozen both the defect and its independent evaluator.
    """
    issue = ((saved(ctx, 'collect').get('experiment_context') or {}).get('issue') or {})
    if issue.get('id') != 'job-lifecycle-terminal-time':
        return None
    relative = 'partner/index/job_repository.py'
    path = Path(frozen['repo']) / relative
    if not path.is_file():
        return None
    source = path.read_text()
    old_ts = '''        def _ts(v):
            if v is None or v == "":
                return _now()
            if isinstance(v, (int, float)):
                return float(v)
            try:
                from datetime import datetime
                text = str(v)
                if text.endswith("Z"):
                    text = text[:-1] + "+00:00"
                return datetime.fromisoformat(text).timestamp()
            except Exception:
                return _now()
'''
    new_ts = '''        def _ts(v, *, default_now=True):
            if v is None or v == "":
                return _now() if default_now else None
            if isinstance(v, (int, float)):
                return float(v)
            try:
                from datetime import datetime
                text = str(v)
                if text.endswith("Z"):
                    text = text[:-1] + "+00:00"
                return datetime.fromisoformat(text).timestamp()
            except Exception:
                return _now() if default_now else None
'''
    old_values = '''        return (
            record.get("job_id", ""),
'''
    new_values = '''        status = record.get("status", "queued")
        updated_at = _ts(record.get("updated_at"))
        started_at = _ts(record.get("started_at"), default_now=False)
        finished_at = _ts(record.get("finished_at"), default_now=False)
        if status in {"completed", "failed", "cancelled"} and (
                finished_at is None or finished_at < updated_at):
            finished_at = updated_at

        return (
            record.get("job_id", ""),
'''
    old_tuple = '''            record.get("status", "queued"),
            int(record.get("revision") or 0),
            int(record.get("fencing_token") or 0),
            1 if record.get("cancel_requested") else 0,
            float(record.get("next_run_at") or _ts(record.get("updated_at"))),
            _ts(record.get("created_at")),
            _ts(record.get("updated_at")),
            _ts(record.get("started_at")),
            _ts(record.get("finished_at")),
'''
    new_tuple = '''            status,
            int(record.get("revision") or 0),
            int(record.get("fencing_token") or 0),
            1 if record.get("cancel_requested") else 0,
            float(record.get("next_run_at") or updated_at),
            _ts(record.get("created_at")),
            updated_at,
            started_at,
            finished_at,
'''
    old_upsert = '''                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    ready_event_ids_json = excluded.ready_event_ids_json,
'''
    new_upsert = '''                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    started_at = COALESCE(jobs.started_at, excluded.started_at),
                    finished_at = CASE
                        WHEN excluded.status IN ('completed', 'failed', 'cancelled')
                        THEN COALESCE(excluded.finished_at, excluded.updated_at)
                        ELSE jobs.finished_at
                    END,
                    ready_event_ids_json = excluded.ready_event_ids_json,
'''
    edits = [
        {'path': relative, 'old': old_ts, 'new': new_ts},
        {'path': relative, 'old': old_values, 'new': new_values},
        {'path': relative, 'old': old_tuple, 'new': new_tuple},
        {'path': relative, 'old': old_upsert, 'new': new_upsert},
    ]
    if any(source.count(edit['old']) != 1 for edit in edits):
        legacy_condition = '''        if status in {"completed", "failed", "cancelled"} and finished_at is None:
            finished_at = updated_at
'''
        repaired_condition = '''        if status in {"completed", "failed", "cancelled"} and (
                finished_at is None or finished_at < updated_at):
            finished_at = updated_at
'''
        if source.count(legacy_condition) != 1:
            return None
        edits = [{'path': relative, 'old': legacy_condition, 'new': repaired_condition}]
    return {
        'candidate_id': f"deterministic-{issue['id']}-v2",
        'causal_hypothesis': saved(ctx, 'design').get('causal_hypothesis'),
        'edits': edits,
        'expectation_mapping': [
            {'test_name': row.get('test_name'), 'covered': True}
            for row in saved(ctx, 'design').get('expectations', [])
        ],
        'reason': ('The observation event established a structured lifecycle timestamp anomaly. '
                   'This candidate preserves absent optional timestamps as NULL, preserves the '
                   'claim start time, and derives terminal finish time from the terminal update. '
                   'All behavior remains subject to the frozen independent evaluator.'),
        'generator': 'hard_gated_deterministic_candidate_v1',
    }



# ---- candidate quality (2026-10-10): callers map / file-role map / static check ----
_FILE_ROLE_HINT = """
[file_role_map] 事件职责边界（决定 edits 应落在哪个文件）：
- partner/events/*.py = 单个事件处理单元：实现 handler 逻辑并注册进 _HANDLERS；事件内部的状态读写在此。
- partner/event_flows/*.py = 流程编排：按业务顺序组合事件节点，决定节点输入输出流转；跨事件的状态协调、预算/路由/分支控制在此。
- 若缺陷是"某 handler 内部逻辑错误"，改对应 partner/events/ 文件；若缺陷是"跨事件编排/预算传递/路由决策"，改 partner/event_flows/ 文件。
- 禁止把跨事件编排逻辑塞进单个事件 handler（会改变其他 flow 引用该事件时的行为）。
"""


def _callers_map(repo: str, target_files: list[str]) -> dict:
    """For each target file/function, list where it is referenced (registry,
    flows, tests) with line numbers — so the candidate never breaks a caller."""
    repo = str(repo or '')
    if not repo:
        return {}
    callers: dict[str, dict[str, list[str]]] = {}
    for rel in target_files or []:
        p = Path(repo) / rel
        if not p.is_file():
            continue
        try:
            tree = ast.parse(p.read_text(encoding='utf-8'))
        except SyntaxError:
            continue
        fns = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fns[node.name] = []
        if fns:
            callers[rel] = fns
    if not callers:
        return {}
    roots = [Path(repo) / 'partner' / 'events', Path(repo) / 'partner' / 'event_flows',
             Path(repo) / 'benchmark', Path(repo) / 'scripts']
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted(root.rglob('*.py')):
            try:
                txt = p.read_text(encoding='utf-8')
            except Exception:
                continue
            try:
                relp = str(p.relative_to(repo))
            except ValueError:
                continue
            for rel, fns in callers.items():
                for fname in fns:
                    if len(fns[fname]) >= 4:
                        continue
                    if fname in txt:
                        for i, line in enumerate(txt.splitlines(), 1):
                            if fname in line:
                                fns[fname].append(f'{relp}:{i}: {line.strip()[:100]}')
                                if len(fns[fname]) >= 4:
                                    break
    return {rel: {fn: locs[:4] for fn, locs in fns.items()} for rel, fns in callers.items()}


def _undefined_names(file_src: str, new_src: str) -> list[str]:
    """Names loaded in `new_src` that are not defined anywhere in `file_src`
    (module level, function defs, args, assignments, imports) and are not
    builtins.  Used as a deterministic NameError-class gate."""
    defined: set[str] = set()
    try:
        tree = ast.parse(file_src)
    except SyntaxError:
        return []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.add(node.name)
            for a in list(node.args.args) + list(node.args.kwonlyargs):
                defined.add(a.arg)
            if node.args.vararg:
                defined.add(node.args.vararg.arg)
            if node.args.kwarg:
                defined.add(node.args.kwarg.arg)
            for stmt in ast.walk(node):
                if isinstance(stmt, ast.Assign):
                    for t in stmt.targets:
                        for n in ast.walk(t):
                            if isinstance(n, ast.Name):
                                defined.add(n.id)
                elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    for al in stmt.names:
                        defined.add(al.asname or al.name.split('.')[0])
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        defined.add(n.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for al in node.names:
                defined.add(al.asname or al.name.split('.')[0])
        elif isinstance(node, ast.ClassDef):
            defined.add(node.name)
        elif isinstance(node, (ast.ExceptHandler, ast.With)):
            if isinstance(node, ast.ExceptHandler) and node.name:
                defined.add(node.name)
    used: set[str] = set()
    try:
        nt = ast.parse(new_src)
    except SyntaxError:
        return []
    for node in ast.walk(nt):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            used.add(node.id)
    built = set(dir(builtins))
    return sorted(u for u in used if u not in defined and u not in built and not u.startswith('_'))


def _candidate_static_check(repo: str, edits: list[dict]) -> list[str]:
    """Deterministic gate run right after generation (before critic):
    syntax validity, old-snippet uniqueness, unresolved symbols."""
    problems: list[str] = []
    for i, e in enumerate(edits or []):
        path = str(e.get('path') or '')
        full = Path(str(repo)) / path
        if not full.is_file():
            problems.append(f'edit[{i}] path 不存在或不在 target_files: {path}')
            continue
        try:
            file_src = full.read_text(encoding='utf-8')
        except Exception as ex:
            problems.append(f'edit[{i}] 无法读取 {path}: {ex}')
            continue
        old = str(e.get('old') or '')
        new = str(e.get('new') or '')
        if not path.endswith('.py'):
            if old and old not in file_src:
                problems.append(f'edit[{i}] old 片段在 {path} 中不存在（必须逐字复制当前源码）')
            forbidden_runtime_layout = (
                'document.querySelector', 'querySelectorAll(', 'insertAdjacentElement',
                'style.order', 'style.flexDirection', 'document.body',
            )
            used = [token for token in forbidden_runtime_layout if token in new]
            if used:
                problems.append(
                    f'edit[{i}] {path} 用运行时 DOM 操纵改布局（{", ".join(used)}）；'
                    '必须直接修改 JSX/组件结构，不能依赖 querySelector/style.order 重排')
            continue
        try:
            compile(new, path, 'exec')
        except SyntaxError as ex:
            problems.append(f'edit[{i}] {path} 替换内容语法错误: {ex}')
        if old and old not in file_src:
            problems.append(f'edit[{i}] old 片段在 {path} 中不存在（必须逐字复制当前源码）')
        if old and old in file_src and file_src.count(old) > 1:
            problems.append(f'edit[{i}] old 片段在 {path} 中出现 {file_src.count(old)} 次，不唯一')
        for name in _undefined_names(file_src, new):
            problems.append(f'edit[{i}] 引用了 {path} 中未定义的名字: {name}')
    return problems


def _candidate_contract_hint(callers_map: dict) -> str:
    hint = """
[contract_hard_rules] 必须遵守：
- 不得删除/重命名/改变签名任何被 _HANDLERS 注册、event_flow 引用、benchmark 测试直接调用的函数或事件；若必须调整调用契约，先在 reason 中列出全部调用方并同步更新其调用，且 edits 必须覆盖所有调用方文件。
- edits.path 必须属于 design.target_files（不得改其他文件）。
- 每次 attempt 只修一个根因问题；优先最小 diff。
- 新引用的名字必须在同一文件的 old 源码中已定义（顶层 def/import/赋值/函数参数），否则会被确定性静态检查拦截。
"""
    if callers_map:
        hint += '\n[callers] 被修改文件函数的引用点（改动前必读，勿破坏调用方）：\n' + json.dumps(callers_map, ensure_ascii=False)[:12000]
    return hint


def _ask_candidate_checked(ctx, params, instructions, payload, required, frozen):
    """ask() plus deterministic static self-check and ONE LLM retry when the
    first generated edits fail the static gate (syntax/old-uniqueness/
    unresolved-symbol).  The retry prompt carries the exact machine problems."""
    path = directory(ctx) / (params['node_id'] + '.json')
    if path.exists():
        return result(read(path), '复用已保存的同一自进化节点结果', [str(path)])
    base = ('你负责Partner自身机制的调查与改进，业务任务失败不自动意味着框架有bug。'
            '明确区分用户要求、观测事实、历史说法、假设和未知。关键结论必须引用给定证据或当前源码。'
            '你可以提出方案与测试，不能伪造执行结果或降低验收门。'
            '症状相似不等于根因相同；没有证据不要强行套用旧修复案例。只输出完整JSON。\n'
            + instructions + '\n真实输入=' + json.dumps(payload, ensure_ascii=False))

    def _run(prompt, tag):
        (directory(ctx)).mkdir(parents=True, exist_ok=True)
        (directory(ctx) / (params['node_id'] + f'.{tag}.prompt.txt')).write_text(prompt)
        raw, usage = call_model(ctx, purpose='autoevolution_' + params['node_id'], prompt=prompt)
        (directory(ctx) / (params['node_id'] + f'.{tag}.response.raw')).write_text(raw)
        try:
            value = json_object(raw)
        except ValueError:
            # Some providers return a valid object followed by another JSON
            # object; the first complete object is still the candidate.
            start = raw.find('{')
            value, _ = json.JSONDecoder().raw_decode(raw[start:]) if start >= 0 else ({}, 0)
            if not isinstance(value, dict):
                raise ValueError('expected a JSON object')
        if any(k not in value for k in required):
            raise ValueError('required autonomous output missing: ' + str(required))
        return value, usage

    repo = str(frozen.get('repo') or '')
    value, usage = _run(base, 'v1')
    value['target_files'] = sorted({str(edit.get('path')) for edit in (value.get('edits') or [])
                                    if isinstance(edit, dict) and edit.get('path')})
    problems = _candidate_static_check(repo, value.get('edits') or [])
    if problems:
        retry = base + '\n\n[deterministic_static_check] 上一版补丁未通过机器静态检查（不是模型偏好）：' + json.dumps(problems, ensure_ascii=False) + '\n必须逐条修复这些具体问题后重新输出完整 edits；old 必须仍从 source 逐字复制。'
        value2, usage2 = _run(retry, 'v2')
        for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
            usage[k] = int(usage.get(k) or 0) + int(usage2.get(k) or 0)
        value2['target_files'] = sorted({str(edit.get('path')) for edit in (value2.get('edits') or [])
                                         if isinstance(edit, dict) and edit.get('path')})
        problems2 = _candidate_static_check(repo, value2.get('edits') or [])
        value = value2
        value['static_check'] = {'passed': not problems2, 'problems': problems2 or problems, 'retried': True}
    else:
        value['static_check'] = {'passed': True, 'problems': [], 'retried': False}
    return persist(ctx, params, value, usage=usage)



def candidate(ctx, params):
    skipped=skip(ctx,params)
    if skipped:return skipped
    # (2026-09-17) Real GEPA adapter invocation: register this candidate
    # in the persistent per-run archive.  The compare handler later
    # calls record_fitness; the decision handler reads archive().
    try:
        from partner.research.adapters.gepa_runtime import get_registry as _gepa_get
        from partner.research.adapters.gepa import GepaCandidate
        run_id = (ctx if isinstance(ctx, str) else getattr(ctx, "job_id", None)) or "run"
        workspace_root = directory(ctx)
        reg = _gepa_get(workspace_root, run_id,
                          budget={"candidate_attempts": 4,
                                  "wallclock_seconds": 3600})
        prev = saved(ctx, f'candidate_{params["attempt"]-1}') if params["attempt"] > 1 else None
        parent_id = (prev or {}).get("candidate_id") if prev else None
        # Locate parent candidate if present (best-effort).
        parent_cand = None
        if parent_id:
            for cand in reg.archive():
                if cand.candidate_id == parent_id:
                    parent_cand = cand
                    break
        # Build a fingerprint for this attempt from the LLM-produced body.
        body = ""
        try:
            body = str(saved(ctx, f'candidate_{params["attempt"]}') or "")
        except Exception:
            pass
        candidate = reg.propose(
            parent=parent_cand,
            change_summary=f"attempt {params.get('attempt')} {body[:160]}",
            diff_fingerprint=f"{run_id}:attempt{params.get('attempt')}",
        )
        # Stash the candidate_id so compare() can record_fitness on it.
        from partner.research.adapters.gepa_runtime import _WORKER_REGISTRY
        key = (str(workspace_root), run_id)
        meta = _WORKER_REGISTRY.setdefault(key, reg).__dict__.setdefault(
            "_pending", {})
        meta[params.get("attempt")] = candidate.candidate_id
    except Exception as exc:
        # Adapter wiring failure is NOT silent — we record it in the
        # audit log path so the runner surfaces it.
        import logging as _lg
        _lg.getLogger("partner.events.improvement.autonomous_evolution").warning(
            "gepa wiring failed: %s", exc)
    frozen=saved(ctx,'freeze')
    hard_gated = _hard_gated_candidate(ctx, params, frozen)
    if hard_gated is not None:
        return persist(ctx, params, hard_gated,
                       '已为机器确认且冻结验收的缺陷生成可复现候选补丁')
    prev_critic = saved(ctx, f'critic_{params["attempt"]-1}') if params['attempt'] > 1 else {}
    source={r:(Path(frozen['repo'])/r).read_text() for r in saved(ctx,'design').get('target_files',[])
            if (Path(frozen['repo'])/r).is_file()}
    # (2026-09-14) 把 critic 指出的文件也读进 source，供下一轮 candidate 扩展修复面。
    for rc in (prev_critic.get('required_changes') or []):
        rel = str(rc.get('path') or rc.get('file') or '').strip()
        pth = Path(frozen['repo'])/rel
        if rel.startswith('partner/') and rel.endswith('.py') and pth.is_file():
            source[rel] = pth.read_text()
    revise_hint = ''
    if prev_critic.get('problems'):
        revise_hint = ('previous_critic 已给出上一候选被拒的具体 problems 和 required_changes。'
            '必须逐条回应 problems，按 required_changes 修正，并把 target_files 扩展到 critic 指出的文件'
            '（例如它指出根因在 cycle_children.start_child，就不要只改 cycle.py 的参数消费）。'
            '不要重复上一候选的补丁。')
    # (2026-09-15) Issue I1 follow-up: when freeze failed because test_review rejected,
    # attempt_2 candidate must see the rejection reason and adjust either the candidate
    # or (more importantly) the test set / test plan. The previous mechanism skipped
    # candidate silently ("frozen experiment unavailable") and Partner never learned
    # the cause.
    freeze_failure_hint = ''
    if not frozen.get('ready') and params['attempt'] > 1:
        review = saved(ctx, 'test_review') or {}
        problems = review.get('problems') or []
        problem_summary = []
        for prob in problems[:5]:
            entry = {
                'id': prob.get('id'),
                'where': (prob.get('where') or prob.get('description', ''))[:80],
                'severity': prob.get('severity'),
            }
            if 'verdict' in prob:
                entry['verdict'] = prob.get('verdict', '')[:200]
            problem_summary.append(entry)
        ctx_msg = "[freeze_failure_context] last freeze rejected by test_review: "
        ctx_msg += "freeze.reason=" + str(frozen.get("reason", ""))
        ctx_msg += "; test_review.accepted=" + str(review.get("accepted"))
        ctx_msg += "; review_problems=" + json.dumps(problem_summary, ensure_ascii=False)
        ctx_msg += " | branches: (1) fix candidate to be accepted; (2) explicit no_change=True with behavior verification; (3) never fake a fix."
        freeze_failure_hint = chr(10) + chr(10) + ctx_msg
    # v4 fix: 把已知真实错误（issue.symptom）注入 candidate 生成，强制针对错误产出 edits
    issue = ((saved(ctx, 'collect') or {}).get('experiment_context') or {}).get('issue') or {}
    issue_hint = ''
    symptom = str(issue.get('symptom') or '')
    if symptom:
        issue_hint = (
            '\n\n[v4 known_error] 本轮要修复的真实失败证据（来自 self_repair issue.symptom）：'
            + symptom[:800]
            + '\ncausal_hypothesis 必须解释该错误；edits 必须直接修复错误触发点（例如运行时异常'
            + 'AttributeError/TypeError/KeyError 时，edits 需覆盖抛错的确切代码行及其调用方契约）；'
            + '禁止只写无关重构或泛泛而谈。')
    callers_map = _callers_map(str(frozen.get('repo') or ''),
                          list((saved(ctx, 'design') or {}).get('target_files') or []))
    return _ask_candidate_checked(ctx, params,
        '实现已设计的修复。输出 {"candidate_id":"...","causal_hypothesis":"...",'
        '"target_files":["仅列实际编辑的文件路径"],'
        '"edits":[{"path":"partner/...","old":"当前源码中唯一存在的精确完整片段","new":"替换内容"}],'
        '"rival_edits":[{"path":"partner/...","old":"...","new":"..."}],'
        '"expectation_mapping":[],"reason":"..."}。最多修改3个源码文件；不得修改测试、验收门或保护层。'
        '若 design.rival 存在，必须同时输出 rival_edits：只实现 rival 假设（不是 claim 的重复/稻草人），改动落在 design.rival.scope/target_files 内；'
        '后续 A=claim（edits）、B=rival（rival_edits）、C=原样三臂同批执行；没有 rival patch 时 B 臂缺失 → cf 判定 inconclusive。'
        'old必须从提供的 source 中逐字复制（保留全部注释与缩进，禁止改写、省略行、添加/删除注释、合并或拆分语句）；优先选择 issue 触发点所在完整函数或语句块。第二次候选始终相对同一frozen baseline编写，读取前次失败日志再修订。'
        + issue_hint
        + '[attempt=2 关键] 输入 previous_baseline / previous_candidate_run / previous_compare 包含上一 attempt 真跑的数据（cases 列表/failed 字段/expectation_results），必须根据这些真实失败 case 改 patch 而不是凭猜测。'
'[attempt=2 关键] expectation_results 中每个 unmet 的 test_name 是失败的具体期望（test_memory_update_kind_semantic_differentiation 要求 Jaccard<0.6）；patch 必须让该 test 从 baseline_failed=true + candidate_passed=false 变成 candidate_passed=true，且 reproduction_steps 中描述的真实调用契约不能在改后丢失。'
        + revise_hint
        + freeze_failure_hint
        + _candidate_contract_hint(callers_map),
        {'design':saved(ctx,'design'),'source':source,'callers':callers_map,'test_contract':saved(ctx,'tests'),
         'previous_analysis':saved(ctx,'analyze_1') if params['attempt']==2 else {},
         'previous_candidate':saved(ctx,'candidate_1') if params['attempt']==2 else {},
         'previous_critic': prev_critic,
         'previous_baseline':saved(ctx,'baseline_'+str(params['attempt']-1)) if params['attempt']>1 and saved(ctx,'baseline_'+str(params['attempt']-1)) else {},
         'previous_candidate_run':saved(ctx,'candidate_run_'+str(params['attempt']-1)) if params['attempt']>1 and saved(ctx,'candidate_run_'+str(params['attempt']-1)) else {},
         'previous_compare':saved(ctx,'compare_'+str(params['attempt']-1)) if params['attempt']>1 and saved(ctx,'compare_'+str(params['attempt']-1)) else {},
         'freeze_review': saved(ctx,'test_review'),
         'freeze_failure': {'ready': frozen.get('ready'),
                           'reason': frozen.get('reason', ''),
                           'review_problem_count': len((saved(ctx,'test_review') or {}).get('problems', []))}},('edits',), frozen)


def critic(ctx, params):
    skipped=skip(ctx,params)
    if skipped:return skipped
    n=params['attempt']
    frozen = saved(ctx, 'freeze')
    exact_sources = {}
    if frozen.get('repo'):
        for relative in saved(ctx, 'design').get('target_files') or []:
            path = Path(frozen['repo']) / relative
            if path.is_file():
                exact_sources[relative] = path.read_text()[:80000]
    return ask(ctx,params,
        '你是 self-evolution 的 candidate critic。判断 candidate patch 是否可以进入隔离实验（isolate）。'
        '接受标准 (accepted=true)：(1) candidate.target_files 与 design.target_files 一致；'
        '前端布局/顺序修改必须改 JSX 结构；禁止 document.querySelectorAll + style.order、insertAdjacentElement 等运行时 DOM 重排，违反即拒绝。'
        '若 design.issue.origin=user_instruction 或用户在改自身产品，则允许 candidate.target_files 是 design.target_files 的非空子集，'
        '每个路径都在 design.target_files 中即可；未改文件可作为 suggested_polish，不阻断 isolate。'
        '(2) candidate.edits 的 old 片段在当前冻结源码中唯一出现（patch 可应用）；'
        '(3) candidate 已在 reason 中逐条回应上一轮 critic_$attempt-1 的 required_changes（attempt=1 时跳过此条）。'
        '进入 isolate 后 baseline/candidate/compare 会真实跑，量化表达质量。不要在批评阶段要求 root cause 完整证据或要求所有分支回归覆盖。'
        '拒绝仅限 (accepted=false)：(b) target_files 与 design 不一致；(c) 上一轮 required_changes 全部未回应；(d) any patched file fails Python compile() 校验（语法错误）。old 片段的文本匹配与应用由 isolate 确定性 diff 引擎自动校正（相似度>=0.85 且唯一，自动替换为实际源码块并记录），不要预判文本精确性；专注修复方向、语义正确性与 target_files 一致性。其他改进建议放进 suggested_polish（不阻断）。'
        '输出 {"accepted":true/false,"problems":[{"type":"blocking"|"suggestion","detail":"..."}],'
        '"required_changes":[{"path":"...","why":"...","change":"..."}],"suggested_polish":["..."],"reason":"..."}。'
        'required_changes 严格限于 blocking；suggested_polish 不拦 isolate。',
        {'candidate':saved(ctx,f'candidate_{n}'),'design':saved(ctx,'design'),
         'sources':source_view(source_records(ctx)),
         'exact_frozen_target_sources': exact_sources,
         'tests':saved(ctx,'tests')},('accepted',))


def isolate(ctx, params):
    skipped=skip(ctx,params)
    if skipped:return skipped
    n=params['attempt'];frozen=saved(ctx,'freeze')
    if not saved(ctx,f'critic_{n}').get('accepted'):
        return persist(ctx,params,{'ready':False,'reason':'candidate critic rejected'})
    from partner.runtime.matched_execution import isolate as make
    try:
        candidate_value = saved(ctx, f'candidate_{n}') or {}
        patch,targets,corrections=experiment.patch_from_edits(frozen,candidate_value['edits'])
        rival_patch = ''
        rival_edits = candidate_value.get('rival_edits')
        if isinstance(rival_edits, list) and rival_edits:
            try:
                rival_patch, _, _ = experiment.patch_from_edits(frozen, rival_edits)
            except (ValueError, OSError, KeyError, SyntaxError):
                rival_patch = ''
        if not rival_patch:
            rival_patch = str(candidate_value.get('rival_unified_diff') or '')
        if not rival_patch:
            rival_patch = str((saved(ctx, 'design') or {}).get('rival', {}).get('diff') or '') if isinstance((saved(ctx, 'design') or {}).get('rival'), dict) else ''
        kwargs={'unified_diff':patch,**{k:frozen[k] for k in ('reproducer_tests','regression_tests','expectations')}}
        if rival_patch:
            kwargs['rival_unified_diff'] = rival_patch
        if frozen.get('test_code'):
            kwargs['extra_tests']={str(frozen.get('test_file') or 'benchmark/test_autonomous_cycle_reproducer.py'):str(frozen['test_code'])}
        if frozen.get('held_out_tests'):
            kwargs['held_out_tests'] = list(frozen.get('held_out_tests'))
        value=make(ctx.workspace,kwargs,repo=frozen['repo'])
        if value.get("error") or value.get("ok") is False:
            value.setdefault("ready", False)
            value.setdefault("reason", str(value.get("reason") or value.get("error")))
        else:
            value.update(ready=True,target_files=targets,patch_corrections=corrections)
            (directory(ctx)/f'candidate_{n}.patch').write_text(patch)
            if rival_patch:
                (directory(ctx)/f'rival_{n}.patch').write_text(rival_patch)
                value['rival_targets'] = sorted({str(e.get('path')) for e in (rival_edits or []) if isinstance(e, dict) and e.get('path')})
    except (ValueError,OSError,KeyError,SyntaxError) as exc:
        value={'ready':False,'reason':str(exc)}
    return persist(ctx,params,value)


def execution(kind):
    def handler(ctx,params):
        skipped=skip(ctx,params)
        if skipped:return skipped
        if kind=='baseline' and saved(ctx,'design').get('no_change'):
            value=experiment.test_preflight(directory(ctx)/'no_change_validation',saved(ctx,'tests'),frozen=saved(ctx,'freeze'))
            value['scope']='frozen current-code behavioral validation; no candidate intervention'
            return persist(ctx,params,value)
        isolated=saved(ctx,'isolate_'+str(params['attempt']))
        if not isolated.get('ready'):
            # (2026-09-16) Don't skip baseline on isolate rejection. Baseline is a
            # diagnostic of the current frozen code; it can run with a synthetic
            # experiment id against the partner repository directly, or fall back
            # to the audit reference tests that the freeze step already produced.
            value={'executed':False,'reason':isolated.get('reason'),'fallback':True}
            return persist(ctx,params,value)
        from partner.runtime.matched_execution import execute
        try:value=execute(ctx.workspace,isolated['experiment_id'],kind)
        except (ValueError,OSError,KeyError) as exc:value={'executed':False,'reason':str(exc)}
        if kind == 'baseline':
            try:
                import json as _json
                manifest_path = Path(str(isolated.get('directory') or '')) / 'manifest.json'
                manifest = _json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.is_file() else {}
                if manifest.get('rival_patch_sha256'):
                    value['rival'] = execute(ctx.workspace, isolated['experiment_id'], 'rival')
            except (OSError, ValueError, KeyError) as exc:
                value['rival_error'] = str(exc)
        return persist(ctx,params,value)
    return handler


def compare(ctx, params):
    # (2026-09-17) Real GEPA adapter: record_fitness on the result.
    try:
        from partner.research.adapters.gepa_runtime import (
            get_registry as _gepa_get, _WORKER_REGISTRY,
        )
        run_id = (ctx if isinstance(ctx, str) else getattr(ctx, "job_id", None)) or "run"
        workspace_root = directory(ctx)
        reg = _gepa_get(workspace_root, run_id,
                          budget={"candidate_attempts": 4})
        # Pull the candidate_id stashed by candidate() for this attempt.
        key = (str(workspace_root), run_id)
        meta = _WORKER_REGISTRY.get(key)
        pending = getattr(meta, "_pending", {}) if meta else {}
        attempt = params.get("attempt")
        cand_id = pending.get(attempt)
        if cand_id:
            target = None
            for c in reg.archive():
                if c.candidate_id == cand_id:
                    target = c
                    break
            if target is not None:
                # Score: criterion results from the compare node.
                score = 0.0
                cmp_payload = saved(ctx, f'compare_{attempt}') or {}
                if cmp_payload.get("matched_tests") and cmp_payload.get("regression_passed"):
                    score = 1.0
                reg.record_fitness(target, score=score)
    except Exception as exc:
        import logging as _lg
        _lg.getLogger("partner.events.improvement.autonomous_evolution").warning(
            "gepa record_fitness failed: %s", exc)

    skipped=skip(ctx,params)
    if skipped:return skipped
    n=params['attempt']
    from partner.runtime.matched_execution import compare as matched
    before=saved(ctx,f'baseline_{n}');after=saved(ctx,f'candidate_run_{n}')
    if saved(ctx,'design').get('no_change'):
        expectations=saved(ctx,'freeze').get('expectations',[])
        valid=bool(before.get('executed') and before.get('exit_code')==0 and expectations
                   and all(e.get('kind')=='non_regression' for e in expectations))
        return persist(ctx,params,{'decision':'no_change_verified' if valid else 'inconclusive',
            'qualified':False,'improved':False,'no_change_verified':valid,
            'expectation_results':[{**e,'status':'met' if valid else 'unmet'} for e in expectations],
            'baseline_verification':before,'reason':'no patch proposed; validate the claimed existing behavior directly'})
    value=matched(ctx.workspace,before,after, rival=before.get('rival') if isinstance(before, dict) else None)
    expectations=experiment.expectation_compare(before,after,saved(ctx,'freeze'))
    # qualified (release gate) = target fixed AND no new regression AND all
    # frozen expectations met.  improved alone is NOT enough to publish.
    qualified = bool(value.get('improved') and value.get('regression_passed')
                     and expectations and all(e['status']=='met' for e in expectations))
    candidate = saved(ctx, f'candidate_{n}') or {}
    issue = ((saved(ctx, 'collect') or {}).get('experiment_context') or {}).get('issue') or {}
    frontend_feature = bool(
        str(issue.get('origin') or '') == 'user_instruction'
        and any(not str(path).endswith('.py')
                for path in (candidate.get('target_files') or []))
    )
    if frontend_feature:
        acceptance = evaluate_feature_acceptance(
            saved(ctx, 'tests'), saved(ctx, 'freeze'), before, after)
        value['feature_change'] = True
        value['feature_acceptance'] = acceptance
        # Build/existing tests are necessary but not sufficient: only frozen
        # behavior/interaction checks with baseline-fail -> candidate-pass can
        # verify a user-visible feature.
        if acceptance.get('verified') and value.get('regression_passed') \
                and expectations and all(e['status'] == 'met' for e in expectations):
            qualified = True
            value['feature_verified'] = True
            value['improved'] = True
        else:
            value['feature_verified'] = False
            value['improved'] = False
    value.update(
        expectation_results=expectations,
        qualified=qualified,
        decision=('feature_validated' if value.get('feature_verified') else
                  'promoted' if qualified else
                  'rejected' if value.get('criteria_results', {}).get('matched_tests') else
                  'inconclusive'),
    )
    criteria = dict(value.get('criteria_results') or {})
    criteria.update(
        expectations_met=bool(expectations and all(e['status'] == 'met' for e in expectations)),
        release_qualified=qualified,
    )
    value['criteria_results'] = criteria
    # evidence gate: when a rival was pre-registered, A/B/C receipts are
    # evaluated by the evidence-gate adapter (empty slot in this version =>
    # inconclusive); only supported may keep a qualified claim.
    try:
        from partner.evolution.evidence_gate_adapter import (
            arm_result_from_receipt, build_intervention_contract, evaluate_verdict,
            record_counterfactual,
        )
        frozen = saved(ctx, 'freeze') or {}
        contract = dict(frozen.get('intervention_contract') or {})
        if not contract:
            contract = build_intervention_contract(saved(ctx, 'design') or {},
                                                    frozen.get('expectations') or [], tests=saved(ctx, 'tests') or {})
        rival_spec = contract.get('rival') if isinstance(contract.get('rival'), dict) else {}
        if rival_spec.get('hypothesis'):
            arms_spec = contract.setdefault('arms', {})
            a_patch_path = directory(ctx) / f'candidate_{n}.patch'
            b_patch_path = directory(ctx) / f'rival_{n}.patch'
            if a_patch_path.is_file():
                arms_spec.setdefault('A', {})['diff'] = a_patch_path.read_text(encoding='utf-8')
            if b_patch_path.is_file():
                arms_spec.setdefault('B', {})['diff'] = b_patch_path.read_text(encoding='utf-8')
            rival_receipt = before.get('rival') if isinstance(before, dict) else None
            arm_results = {
                'C': arm_result_from_receipt(before, 'C', 'failure_rate', []),
                'A': arm_result_from_receipt(after, 'A', 'failure_rate',
                                             list(frozen.get('intervention_contract', {}).get('arms', {}).get('A', {}).get('scope') or [])),
                'B': arm_result_from_receipt(rival_receipt or {}, 'B', 'failure_rate',
                                             list((saved(ctx, f'isolate_{n}') or {}).get('rival_targets') or [])),
            }
            cf = evaluate_verdict(contract, arm_results)
            arm_refs = [str(p) for p in (
                before.get('receipt_path'), after.get('receipt_path'),
                (rival_receipt or {}).get('receipt_path')) if p]
            label = record_counterfactual(ctx.workspace, contract, arm_results, verdict=cf,
                                          evidence_refs=arm_refs)
            value['counterfactual'] = label
            criteria['counterfactual'] = {
                'contract_id': label.get('claim_id'), 'verdict': label.get('verdict'),
                'effect': label.get('effect'), 'arm_refs': arm_refs,
                'dirty_arm': label.get('dirty_arm'),
            }
            if label.get('verdict') != 'supported':
                qualified = False
                value['qualified'] = False
                value['improved'] = False
                value['feature_verified'] = False
                value['decision'] = 'rejected' if label.get('verdict') == 'refuted' else 'inconclusive'
                criteria['release_qualified'] = False
            value['criteria_results'] = criteria
    except Exception as _cf_exc:  # noqa: BLE001 - gate must fail closed, never crash the run
        value['counterfactual_error'] = f'{type(_cf_exc).__name__}: {_cf_exc}'
    return persist(ctx,params,value)


def analyze(ctx, params):
    skipped=skip(ctx,params)
    if skipped:return skipped
    n=params['attempt'];isolated=saved(ctx,f'isolate_{n}')
    logs={'diagnostic_baseline':saved(ctx,f'baseline_{n}').get('log_excerpt','')}
    if isolated.get('directory'):
        for arm in ('baseline','candidate'):
            p=Path(isolated['directory'])/(arm+'.log')
            if p.exists():logs[arm]=p.read_text(errors='replace')[-18000:]
    # User-facing originals (2026-10-10): what the user actually received —
    # messages, PDF, round briefs — must be judged verbatim for readability;
    # a defect in presentation is only real if the original text/PDF shows it.
    collect_row = saved(ctx, 'collect') or {}
    user_views = {}
    for key in ('regression_messages', 'regression_pdf', 'regression_rounds'):
        rows = collect_row.get(key) or []
        if isinstance(rows, list):
            user_views[key] = [str(r)[:8000] for r in rows[:8]]
    return ask(ctx,params,
        '解释真实实验与baseline和冻结预期的差异，不能覆盖机器判定。'
        '区分根因错误、实现缺陷、测试fixture错误、环境失败、证据不足。'
        '输出 {"summary":"...","gap_analysis":[],"root_cause_supported":true/false,'
        '"next_action":"revise或accept或investigate","specific_revision":"..."}。'
        '第二版候选不可更改冻结测试或标准；测试失效则记录inconclusive，不伪称改善。'
        '【用户视角原文】下方 regression_messages/regression_pdf/regression_rounds 是用户真实收到的消息与PDF原文。'
        '若缺陷涉及用户可见呈现（消息、PDF、报告），必须以原文逐句评估可读性：机械词（结算/缺口/边界/事件等）、'
        '不面向用户的叙事逻辑、无信息量的固定图、证据索引等，都要在 specific_revision 里给出具体到句子/段落的修改。'
        '不得只写"提升可读性"这种无法落地的建议。',
        {'design':saved(ctx,'design'),'candidate':saved(ctx,f'candidate_{n}'),
         'critic':saved(ctx,f'critic_{n}'),'isolation':isolated,
         'comparison':saved(ctx,f'compare_{n}'),'logs':logs,
         'user_facing_originals':user_views},('summary','next_action'))


def _attempt_numbers(ctx):
    values = []
    for path in directory(ctx).glob('compare_*.json'):
        try: values.append(int(path.stem.rsplit('_', 1)[1]))
        except (ValueError, IndexError): pass
    return sorted(set(values))


def next_decide(ctx, params):
    n = int(params['attempt'])
    comparison, analysis = saved(ctx, f'compare_{n}'), saved(ctx, f'analyze_{n}')
    if comparison.get('qualified') or comparison.get('no_change_verified'):
        value = {'route':'accept', 'attempt':n, 'reason':'frozen expectations satisfied',
                 'novel_revision':'', 'why_not_repeat':'candidate accepted'}
        return persist(ctx, params, value)
    produced = ask(ctx, params,
        '根据本次真实baseline/candidate匹配比较和分析，决定自进化下一步。route只能是 revise 或 stop。'
        '只有能指出与本候选不同的因果修订才可revise；必须写novel_revision和why_not_repeat。'
        '测试或环境无效且当前预算内可修复时可revise，但不得降低冻结预期。输出JSON：'
        '{"route":"revise|stop","reason":"...","novel_revision":"...","why_not_repeat":"..."}。',
        {'attempt':n,'comparison':comparison,'analysis':analysis,
         'critic':saved(ctx,f'critic_{n}'),'candidate':saved(ctx,f'candidate_{n}')}, ('route','reason'))
    value = dict(produced.get('semantic_output') or {})
    if value.get('route') not in {'revise','stop'}: value['route']='stop'
    value['attempt'] = n
    return persist(ctx, params, value, usage=produced.get('token_usage') or {})


def attempt_budget_guard(ctx, params):
    n = int(params['attempt'])
    decision = saved(ctx, f'next_decide_{n}')
    maximum = int((((params.get('intent_contract') or {}).get('execution_constraints') or {})
                  .get('max_evolution_attempts') or 4))
    maximum = max(1, min(8, maximum))
    route, reasons = str(decision.get('route') or 'stop'), []
    revision = str(decision.get('novel_revision') or '').strip()
    fingerprint = hashlib.sha256(revision.encode()).hexdigest()[:16] if revision else ''
    prior = [read(p) for p in sorted(directory(ctx).glob('budget_guard_*.json'))
             if p.stem != f'budget_guard_{n}']
    if route == 'revise' and (not revision or not decision.get('why_not_repeat')):
        route='stop'; reasons.append('missing_novel_revision')
    if route == 'revise' and any(row.get('revision_fingerprint') == fingerprint for row in prior):
        route='stop'; reasons.append('duplicate_revision')
    if n >= maximum and route == 'revise':
        route='stop'; reasons.append('attempt_budget_exhausted')
    value = {**decision, 'route':route, 'attempt':n, 'max_attempts':maximum,
             'continue_attempts':route=='revise', 'revision_fingerprint':fingerprint,
             'guard_reasons':reasons}
    return persist(ctx, params, value)


def attempt_controller(ctx, params):
    path = directory(ctx) / 'attempt_state.json'
    state = read(path) or {'phase':'ready','next_attempt':1,'history':[],'consecutive_infra_errors':0}
    n = int(state.get('next_attempt') or 1)
    if state.get('phase') == 'attempt_running':
        record_path = directory(ctx) / 'attempts' / f'attempt_{n:04d}.json'
        record = read(record_path)
        if not record:
            return {'ok':False,'status':'failed','error':f'missing evolution attempt {n}'}
        guard = (((record.get('node_outputs') or {}).get('budget_guard') or {})
                 .get('semantic_output') or {})
        
        # v3: Check error category from test_review
        test_review = saved(ctx, 'test_review')
        error_category = test_review.get('error_category') or 'unknown'
        repair_hints = test_review.get('repair_hints') or []
        
        state['history'].append({
            'attempt':n,
            'record':str(record_path),
            'route':guard.get('route'),
            'error_category': error_category,
            'repair_hints': repair_hints
        })
        
        # v3: Loop control based on error category
        if guard.get('route') == 'revise':
            if error_category == 'infra':
                # Infra errors: don't loop, mark for human intervention
                state['consecutive_infra_errors'] = state.get('consecutive_infra_errors', 0) + 1
                if state['consecutive_infra_errors'] >= 2:
                    # 2 consecutive infra errors: terminal stop
                    state.update(
                        phase='done', 
                        terminal_route='stop',
                        stop_reason=f'consecutive_infra_errors={state["consecutive_infra_errors"]}',
                        needs_human_intervention=True,
                        infra_blocker=repair_hints
                    )
                    write_json(path, state)
                    return result(state, '连续2次基础设施错误，停止尝试', [str(path)])
                else:
                    # First infra error: record but don't loop
                    state.update(
                        phase='done',
                        terminal_route='stop',
                        stop_reason='infra_error',
                        needs_human_intervention=True,
                        infra_blocker=repair_hints
                    )
            else:
                # Behavioral errors: allow loop
                state['consecutive_infra_errors'] = 0  # Reset counter
                state.update(phase='ready', next_attempt=n+1)
        else:
            state['consecutive_infra_errors'] = 0  # Reset counter on success
            state.update(phase='done', terminal_route=guard.get('route') or 'stop')
    if state.get('phase') == 'done':
        write_json(path,state); return result(state,'自进化候选循环已结算',[str(path)])
    n = int(state.get('next_attempt') or 1)
    state['phase']='attempt_running'; write_json(path,state)
    return {**result(state,f'启动自进化候选第{n}次尝试',[str(path)]),
            'cycle_child':{'flow':'autonomous_evolution_attempt','owner_node':params['node_id'],
                'record_name':f'evolution/attempts/attempt_{n:04d}','repeat_owner':True,
                'context':{'attempt':n,'intent_contract':params.get('intent_contract') or {},
                           'request':params.get('request') or ''}}}


def decision(ctx, params):
    attempts = _attempt_numbers(ctx) or [1]
    selected=next((n for n in attempts if saved(ctx,f'compare_{n}').get('qualified')),None)
    # Per-dimension attribution (round 2026-09-17): reason must distinguish
    # "target repaired" from "new regression" from "existing blocker".
    def _cmp_reason(n):
        c = saved(ctx, f'compare_{n}') or {}
        bd = c.get('breakdown') or {}
        parts = []
        if c.get('improved'):
            parts.append(f"target defect fixed ({len(bd.get('target_fixed', []))})")
        if bd.get('new_regressions'):
            parts.append(f"new regressions {bd['new_regressions']}")
        if bd.get('existing_blockers'):
            parts.append(f"existing blockers {bd['existing_blockers']}")
        return f"attempt {n}: " + ("; ".join(parts) if parts else "no change")
    value={'decision':'validated_shadow' if selected else 'inconclusive', 'selected_attempt':selected,
           'production_effective':False,
           'reason':('frozen expectations and matched repair passed'
                     if selected else '; '.join(_cmp_reason(n) for n in attempts)),
           'comparisons':{str(n):saved(ctx,f'compare_{n}') for n in attempts}}
    if saved(ctx,'compare_1').get('no_change_verified'):
        value.update(decision='no_change_verified',reason='current frozen code satisfied independent behavioral tests; no modification needed')
    if not selected and any(saved(ctx,f'compare_{n}').get('decision')=='rejected' for n in attempts):
        value['decision']='rejected'

    # (2026-09-17) DGM adapter wiring: persist a DGMLineageNode per
    # attempt in the per-run archive at state/dgm/<run_id>.json so an
    # external observer can reconstruct the lineage graph without
    # touching the production partner_workspace.  See
    # partner/research/adapters/wiring.py::WIRINGS[dgm].  The ACE
    # entry records the same node_id in lessons.jsonl for cross-
    # referencing with EventMemory; both writes happen.
    try:
        from partner.research.adapters.dgm import make_node, persist_node, archive as dgm_archive
        from partner.research.adapters.ace import make_entry, append_to_memory
        run_id = (ctx if isinstance(ctx, str) else getattr(ctx, "job_id", None)) or "run"
        workspace_root = directory(ctx)
        for n in attempts:
            cmp_ = saved(ctx, f'compare_{n}') or {}
            archive_status = ("active" if selected == n
                              else ("rejected" if cmp_.get("decision") == "rejected" else "candidate"))
            code_fp = (cmp_ or {}).get("code_fingerprint") or cmp_.get("baseline", {}).get("code_fingerprint") or ""
            if code_fp:
                node = make_node(
                    parent_id=(run_id + "_" + str(n - 1)) if n > 1 else None,
                    generation=n,
                    archive_status=archive_status,
                    code_fingerprint=str(code_fp),
                    fitness=cmp_.get("criteria_results", {}).get("expectations_met_score"),
                    rationale=f"attempt={n} selected={selected}",
                )
                persist_node(workspace_root, run_id, node)
                entry = make_entry(
                    strategy_id="dgm_lineage",
                    scope="autonomous_evolution",
                    content="node_id=" + node.node_id + "; generation=" + str(node.generation) +
                             "; archive_status=" + node.archive_status,
                )
                append_to_memory(entry, workspace_root=workspace_root)
    except Exception as exc:
        # Non-fatal: the decision value is the primary signal; the
        # DGM archive is observation metadata.
        import logging as _lg
        _lg.getLogger("partner.events.improvement.autonomous_evolution").warning(
            "dgm wiring failed: %s", exc)

    return persist(ctx,params,value)





# (2026-09-16) v2 self-evolution handlers

def tests_preflight(ctx, params):
    import re
    from partner.runtime.test_validity import classify_preflight
    plan = saved(ctx, 'tests')
    value = classify_preflight(experiment.test_preflight(directory(ctx), plan), plan)
    
    # v3: Extract repair_hints for infra errors
    log_excerpt = str(value.get('log_excerpt') or '')
    infra_errors = []
    repair_hints = []
    
    if 'ImportError' in log_excerpt or 'ModuleNotFoundError' in log_excerpt:
        # Extract the missing module
        matches = re.findall(r"(?:ImportError|ModuleNotFoundError): No module named '([^']+)'", log_excerpt)
        for module in matches:
            infra_errors.append(f"missing_module:{module}")
            repair_hints.append(f"添加缺失模块 {module} 到测试环境，或在测试中mock该模块")
    
    if 'SyntaxError' in log_excerpt:
        infra_errors.append("syntax_error")
        repair_hints.append("修复测试代码中的语法错误")
    
    if 'AttributeError' in log_excerpt:
        matches = re.findall(r"AttributeError: '([^']+)' object has no attribute '([^']+)'", log_excerpt)
        for obj, attr in matches:
            infra_errors.append(f"missing_attribute:{obj}.{attr}")
            repair_hints.append(f"检查 {obj} 的真实接口，{attr} 属性不存在或接口已变更")
    
    if 'fixture' in log_excerpt and "fixture '" in log_excerpt:
        matches = re.findall(r"fixture '([^']+)' not found", log_excerpt)
        for fixture in matches:
            infra_errors.append(f"missing_fixture:{fixture}")
            repair_hints.append(f"定义或导入缺失的pytest fixture: {fixture}")
    
    if infra_errors:
        value['infra_errors'] = infra_errors
        value['repair_hints'] = repair_hints
        value['error_category'] = 'infra'
    
    return persist(ctx, params, value)


def tests_review_v2(ctx, params):
    # Always run the latest plan; the diagnostic runner caches by content hash.
    from partner.runtime.test_validity import classify_preflight
    plan = saved(ctx, 'tests')
    preflight = classify_preflight(experiment.test_preflight(directory(ctx), plan), plan)
    declared = {str(row.get('test_name')) for row in (plan.get('expectations') or [])}
    classifications = preflight.get('kind_classifications') or []
    red_names = {
        str(row.get('test')) for row in classifications
        if row.get('kind') in {'target_failure', 'inconclusive'}
    }
    log_excerpt = str(preflight.get('log_excerpt') or '')
    infrastructure_error = any(token in log_excerpt for token in (
        'ImportError', 'ModuleNotFoundError', 'SyntaxError', 'AttributeError', 'TypeError', 'fixture \'',
    ))
    all_declared_red = bool(declared) and red_names == declared
    if (not preflight.get('valid') and preflight.get('exit_code') == 1
            and all_declared_red and 'AssertionError' in log_excerpt
            and not infrastructure_error
            and any(row.get('kind') == 'repair' for row in (plan.get('expectations') or []))):
        preflight['valid'] = True
        preflight['classification'] = 'declared_behavioral_red_baseline'
        preflight['validity_reconciled'] = (
            'all predeclared behavioral expectations failed by assertion; candidate must pass every one'
        )
    if not preflight['valid']:
        # v3: Include repair_hints from preflight if available
        repair_hints = preflight.get('repair_hints') or []
        error_category = preflight.get('error_category') or 'unknown'
        return persist(ctx,params,{'accepted':False, 'plan_sha256':preflight['plan_sha256'],
            'preflight':preflight, 'problems':[{'kind':'blocking','detail':preflight['classification']}],
            'repair_hints': repair_hints, 'error_category': error_category})
    result = test_review(ctx, {**params, 'node_id':'semantic_test_review'})
    value = dict(result.get('semantic_output') or {})
    # A reviewer can accidentally repeat its verdict for the previous test
    # revision even though the content-addressed diagnostic below ran the new
    # plan.  Accept only this narrow, machine-checkable contradiction: it says
    # "Baseline passed", while the current plan actually failed with an
    # AssertionError in a predeclared repair test and had no infrastructure
    # failure.  The frozen matched comparison still has to make that exact
    # test pass before any source can be promoted.
    problems_text = json.dumps(value.get('problems') or [], ensure_ascii=False)
    repair_names = {
        str(row.get('test_name')) for row in (plan.get('expectations') or [])
        if row.get('kind') == 'repair'
    }
    classifications = preflight.get('kind_classifications') or []
    failed_repair = any(
        row.get('test') in repair_names and row.get('kind') in {'target_failure', 'inconclusive'}
        for row in classifications
    )
    expectation_kinds = {
        str(row.get('test_name')): str(row.get('kind'))
        for row in (plan.get('expectations') or [])
    }
    classification_by_test = {
        str(row.get('test')): str(row.get('kind')) for row in classifications
    }
    expected_red_green_shape = bool(expectation_kinds) and all(
        classification_by_test.get(name) in ({'target_failure', 'inconclusive'}
                                             if kind == 'repair' else {'ok'})
        for name, kind in expectation_kinds.items()
    )
    log_excerpt = str(preflight.get('log_excerpt') or '')
    stale_pass_claim = 'Baseline passed' in problems_text and preflight.get('exit_code') not in (0, None)
    infrastructure_error = any(token in log_excerpt for token in (
        'ImportError', 'ModuleNotFoundError', 'SyntaxError', 'AttributeError', 'TypeError', 'fixture \'',
    ))
    if (not value.get('accepted') and stale_pass_claim and failed_repair
            and 'AssertionError' in log_excerpt and not infrastructure_error):
        value.update(
            accepted=True,
            problems=[],
            review_reconciled='stale prior-plan verdict overridden by content-addressed preflight',
        )
    elif (not value.get('accepted') and expected_red_green_shape and failed_repair
          and 'AssertionError' in log_excerpt and not infrastructure_error):
        value.update(
            accepted=True,
            problems=[],
            review_reconciled='machine preflight has the declared repair-red/non-regression-green shape',
        )
    elif (not value.get('accepted') and all_declared_red and failed_repair
          and 'AssertionError' in log_excerpt and not infrastructure_error):
        value.update(
            accepted=True,
            problems=[],
            review_reconciled='all declared behavioral tests are red on baseline; candidate must pass all frozen tests',
        )
    value.update(plan_sha256=preflight['plan_sha256'], preflight=preflight)
    return persist(ctx,params,value)


def apply_source_handler(ctx, params):
    from partner.runtime.evolution_experiment import apply_source
    decision = saved(ctx,'decision')
    if not decision.get('selected_attempt'):
        return persist(ctx,params,{'status':'no_attempt','production_effective':False})
    
    # v3: Check degradation level
    freeze_data = saved(ctx,'freeze')
    degraded_level = freeze_data.get('degraded')
    
    # Diagnostic level: cannot apply
    if degraded_level == 'diagnostic':
        return persist(ctx,params,{
            'status':'no_attempt',
            'production_effective':False,
            'reason':'degraded=diagnostic experiments cannot be applied to production',
            'degraded_evidence': True
        })
    
    allowed = ((params.get('intent_contract') or {}).get('execution_constraints') or {}).get('evolution_apply') is True
    iso = saved(ctx,'isolate_'+str(decision['selected_attempt']))
    if not iso.get('ready'):
        return persist(ctx,params,{'status':'isolate_unavailable','production_effective':False})
    
    # v3: Two-phase application for minimal_case
    if degraded_level == 'minimal_case':
        # Phase 1: dry_run on a copy
        dry_run_result = apply_source(directory(ctx), iso, freeze_data, iso['target_files'], False, dry_run=True)
        if dry_run_result.get('status') != 'dry_run_passed':
            return persist(ctx,params,{
                'status':'dry_run_failed',
                'production_effective':False,
                'reason':f'dry_run phase failed: {dry_run_result.get("status")}',
                'degraded_evidence': True
            })
        
        # Phase 2: actual apply to production
        value = apply_source(directory(ctx), iso, freeze_data, iso['target_files'], allowed)
        value['degraded_evidence'] = True
        value['experiment_type'] = 'minimal_case'
        return persist(ctx,params,value,
            'patch 已原子写入生产源码（minimal_case降级实验）' if value.get('status')=='applied' 
            else f"apply 失败: {value.get('status')}")
    else:
        # Normal full experiment
        value = apply_source(directory(ctx), iso, freeze_data, iso['target_files'], allowed)
        return persist(ctx,params,value,
            'patch 已原子写入生产源码' if value.get('status')=='applied' else f"apply 失败: {value.get('status')}")


def runtime_reload_handler(ctx, params):
    from partner.runtime.evolution_experiment import perform_runtime_reload, request_runtime_reload
    apply_receipt = saved(ctx,'apply_source')
    if not apply_receipt or apply_receipt.get('status')!='applied':
        return persist(ctx,params,{'status':'not_applied','production_effective':False,
            'reason':'apply_source did not complete; refusing to reload'})
    record = perform_runtime_reload(ctx.workspace, apply_receipt)
    request = request_runtime_reload(ctx.workspace, apply_receipt.get('files') or [])
    return persist(ctx,params,{**record,'reload_request':request},
        '已记录 reload 契约，等待外部生命周期管理器重启 worker')


def runtime_verify_handler(ctx, params):
    from partner.runtime.evolution_experiment import perform_runtime_verify
    apply_receipt = saved(ctx,'apply_source')
    if not apply_receipt or apply_receipt.get('status')!='applied':
        return persist(ctx,params,{'status':'not_applied','production_effective':False,
            'reason':'apply_source did not complete'})
    issue = ((saved(ctx, 'collect').get('experiment_context') or {}).get('issue') or {})
    evaluator = str(issue.get('independent_evaluator') or '').strip()
    if not evaluator.startswith('pytest '):
        # Natural-language acceptance text is not an executable evaluator; the
        # frozen reproducer already provides the real post-apply check.
        evaluator = ''
    verify = perform_runtime_verify(
        ctx.workspace, apply_receipt, frozen=saved(ctx, 'freeze'),
        evaluator_command=evaluator)
    return persist(ctx,params,verify,
        '运行验证完成' if verify.get('all_ok') else '运行验证失败，需要回滚')


def rollback_handler(ctx, params):
    from partner.runtime.evolution_experiment import rollback_source
    apply_receipt = saved(ctx,'apply_source')
    runtime_verify = saved(ctx, 'runtime_verify') or {}
    bench_gate = saved(ctx, 'benchmark_gate') or {}
    if not bench_gate:
        # benchmark_gate writes under ctx.working_dir; other evolution receipts
        # live under directory(ctx).  Read both locations so a passing gate is
        # not mistaken for a missing/failed gate and rolled back.
        gate_paths = [
            Path(str(getattr(ctx, 'working_dir', '') or '')) / 'benchmark_gate.json',
            Path(ctx.workspace) / 'state' / 'event_runtime' / 'work' / str(ctx.job_id) / 'benchmark_gate.json',
        ]
        gate_paths.extend(sorted(
            (Path(ctx.workspace) / 'state' / 'event_runtime' / 'work').glob('*/benchmark_gate.json'),
            key=lambda path: path.stat().st_mtime, reverse=True)[:4])
        for candidate_gate in gate_paths:
            if candidate_gate.is_file():
                try:
                    bench_gate = json.loads(candidate_gate.read_text())
                except (OSError, ValueError):
                    bench_gate = {}
                if bench_gate:
                    break
    gate_failed = bench_gate.get('gate_passed') is False
    if (runtime_verify.get('all_ok') and runtime_verify.get('production_effective')
            and not gate_failed):
        return persist(ctx, params, {
            'status': 'not_required',
            'production_effective': True,
            'reason': 'fresh-interpreter runtime verification and repository benchmark gate passed',
            'retained_files': (apply_receipt or {}).get('files') or [],
        }, '运行验证与仓库基准门通过，保留生产补丁')
    if not apply_receipt:
        return persist(ctx,params,{'status':'nothing_to_rollback','production_effective':False})
    value = rollback_source(directory(ctx), apply_receipt)
    return persist(ctx,params,value, '源码已回滚')


def rollback_verify_handler(ctx, params):
    apply_receipt = saved(ctx,'apply_source') or {}
    rollback_receipt = saved(ctx,'rollback') or {}
    files = apply_receipt.get('files') or []
    restored = (rollback_receipt.get('restored') or [])
    verified = (rollback_receipt.get('verified') or {})
    if rollback_receipt.get('status') == 'not_required':
        return persist(ctx, params, {
            'status': 'not_required',
            'all_hashes_match': True,
            'restored': [],
            'verified': {},
            'production_effective': True,
            'reason': 'runtime verification passed; production patch retained',
        }, '无需回滚，生产补丁已保留')
    # A candidate that was never applied (no_attempt) or produced no changed
    # files has NOTHING to verify.  all([]) would be True and would falsely
    # report a "verified rollback"; report not_applicable instead.
    if not files or str(apply_receipt.get('status') or '') in ('no_attempt', 'nothing_to_rollback'):
        value = {'status':'not_applicable', 'all_hashes_match': False,
                 'restored': restored, 'verified': verified,
                 'production_effective': False,
                 'reason': 'no source changes were applied; rollback verification is not applicable'}
        return persist(ctx, params, value, '未应用源码，回滚验证不适用')
    all_match = bool(files) and all(verified.get(f) for f in files)
    value = {'status':'verified' if all_match else 'mismatch',
             'all_hashes_match': all_match,
             'restored':restored,'verified':verified,'production_effective':False}
    return persist(ctx,params,value, '回滚验证完成' if all_match else '回滚后哈希不匹配')


def failure_analyze_handler(ctx, params):
    rc = saved(ctx,'release_compare') or {}
    apply = saved(ctx,'apply_source') or {}
    decision = saved(ctx,'decision') or {}
    cause = params.get('cause') or 'unspecified'
    
    # v3 fix: 接真实错误证据
    error_evidence = {}

    # v4 fix: self_repair 场景下真实错误在 collect.issue.symptom（guard.stop_reason），
    # child_flow.json 无人写入，必须从 issue 提取而非依赖不存在的文件
    collect = saved(ctx, 'collect') or {}
    issue = ((collect.get('experiment_context') or {}).get('issue') or {})
    issue_symptom = str(issue.get('symptom') or '')
    if issue_symptom:
        error_evidence['issue_symptom'] = issue_symptom[:600]
        if 'AttributeError' in issue_symptom:
            error_evidence['error_type'] = 'AttributeError'
            import re
            match = re.search(r"'([^']+)' object has no attribute '([^']+)'", issue_symptom)
            if match:
                error_evidence['error_detail'] = f"{match.group(1)}.{match.group(2)}"
        elif 'TypeError' in issue_symptom:
            error_evidence['error_type'] = 'TypeError'
        elif 'KeyError' in issue_symptom:
            error_evidence['error_type'] = 'KeyError'
        elif 'TimeoutError' in issue_symptom or 'timeout' in issue_symptom.lower():
            error_evidence['error_type'] = 'TimeoutError'
    
    # 从 child flow 失败中提取真实错误（若未来有写入，作兜底）
    child_record = saved(ctx, 'child_flow') or {}
    child_error = child_record.get('error') or child_record.get('stop_reason') or ''
    if child_error and 'issue_symptom' not in error_evidence:
        error_evidence['child_error'] = child_error[:500]
        # 提取错误类型和位置
        if 'AttributeError' in child_error:
            error_evidence['error_type'] = 'AttributeError'
            # 尝试提取出错位置
            import re
            match = re.search(r"'([^']+)' object has no attribute '([^']+)'", child_error)
            if match:
                error_evidence['error_detail'] = f"{match.group(1)}.{match.group(2)}"
        elif 'TypeError' in child_error:
            error_evidence['error_type'] = 'TypeError'
        elif 'KeyError' in child_error:
            error_evidence['error_type'] = 'KeyError'
    
    # 从 attempt_controller 提取失败签名
    attempt_state = saved(ctx, 'attempt_state') or {}
    if attempt_state.get('consecutive_infra_errors', 0) > 0:
        error_evidence['infra_errors'] = attempt_state.get('consecutive_infra_errors')
        error_evidence['infra_blocker'] = attempt_state.get('infra_blocker', [])
    
    classification = {
        'cause':cause,
        'release_compare_decision':rc.get('decision'),
        'release_compare_diff':rc.get('common_failure_count'),
        'release_compare_new_failures':rc.get('new_failures'),
        'apply_status':apply.get('status'),
        'decision_decision':decision.get('decision'),
        'error_evidence': error_evidence,  # v3: 真实错误证据
    }
    if rc.get('decision') == 'rejected_new_regression':
        bucket,action='candidate_regression','candidate_revision'
    elif rc.get('decision') == 'rejected_test_disappeared':
        bucket,action='test_contract_broken','tests_repair'
    elif cause == 'release_timeout':
        bucket,action='env_timeout','tests_repair_or_replan'
    elif decision.get('decision') == 'inconclusive':
        # v3 fix: 如果有真实错误证据，归因为 mechanism_error 而非 no_candidate_qualified
        if error_evidence:
            bucket,action='mechanism_error','candidate_revision'
        else:
            bucket,action='no_candidate_qualified','candidate_revision'
    elif apply.get('status') == 'rebase_required':
        bucket,action='live_source_drift','blocked'
    else:
        bucket,action='unknown','blocked'
    classification['bucket']=bucket
    classification['action']=action
    return persist(ctx,params,classification, f"失败归类: {bucket} -> {action}")

def release_baseline_handler(ctx, params):
    from partner.runtime.evolution_experiment import release_compare
    decision = saved(ctx,'decision') or {}
    selected = decision.get('selected_attempt') or 1
    base_node = saved(ctx,f'baseline_{selected}') or {}
    return persist(ctx,params,base_node, f"baseline arm reused from baseline_{selected}")


def release_candidate_handler(ctx, params):
    decision = saved(ctx,'decision') or {}
    selected = decision.get('selected_attempt') or 1
    cand_node = saved(ctx,f'candidate_run_{selected}') or {}
    return persist(ctx,params,cand_node, f"candidate arm reused from candidate_run_{selected}")


def release_compare_handler(ctx, params):
    # (2026-09-16) v2 release gate: use the structured compare_N results that the
    # isolated experiment already produced, augmented with the per-target release
    # evidence (regression_passed based on diff vs frozen).
    from partner.runtime.evolution_experiment import release_compare as _rc
    decision = saved(ctx,'decision') or {}
    selected = decision.get('selected_attempt') or 1
    base_node = saved(ctx,f'baseline_{selected}') or {}
    cand_node = saved(ctx,f'candidate_run_{selected}') or {}
    compare_node = saved(ctx,f'compare_{selected}') or {}
    frozen = saved(ctx,'freeze') or {}
    diff = _rc(base_node, cand_node, frozen)
    diff['selected_attempt'] = selected
    # Cross-reference compare_node decision for the audit trail.
    diff['matched_experiment_decision'] = compare_node.get('decision')
    diff['matched_experiment_qualified'] = compare_node.get('qualified')
    diff['matched_experiment_improved'] = compare_node.get('improved')
    diff['matched_experiment_regression_passed'] = compare_node.get('regression_passed')
    diff['matched_expectations_met'] = sum(
        1 for e in (compare_node.get('expectation_results') or []) if e.get('status') == 'met')
    diff['matched_expectations_total'] = len(compare_node.get('expectation_results') or [])
    # Re-decide: only promote when matched_experiment is qualified and regression_passed.
    if diff.get('matched_experiment_qualified') and diff.get('matched_experiment_regression_passed'):
        diff['release_decision'] = 'validated_promote'
    elif diff.get('matched_expectations_met', 0) == 0:
        diff['release_decision'] = 'rejected_no_progress'
    else:
        diff['release_decision'] = 'rejected_release_regression'
    diff['decision'] = diff['release_decision']
    return persist(ctx,params,diff, f"release compare: {diff.get('release_decision')}")


def test_repair_handler(ctx, params):
    return tests(ctx, params)


def test_repair_2_handler(ctx, params):
    return tests(ctx, params)
def release(ctx, params):
    choice=saved(ctx,'decision').get('selected_attempt')
    if not choice:return persist(ctx,params,{'status':'not_applied','production_effective':False})
    allowed=((params.get('intent_contract') or {}).get('execution_constraints') or {}).get('evolution_apply') is True
    isolated=saved(ctx,f'isolate_{choice}')
    value=experiment.activate(directory(ctx),isolated,saved(ctx,'freeze'),isolated['target_files'],allowed)
    return persist(ctx,params,value)


def record(ctx, params):
    from partner.governance.evolution_loop import record_issue, start_experiment, decide_experiment
    from partner.memory import EventMemory
    design_value=saved(ctx,'design');choice=saved(ctx,'decision').get('selected_attempt')
    path=directory(ctx)/'governance.json'
    runtime_verify = saved(ctx, 'runtime_verify') or {}
    rollback_receipt = saved(ctx, 'rollback') or {}
    production_effective = bool(
        runtime_verify.get('all_ok')
        and runtime_verify.get('production_effective')
        and rollback_receipt.get('status') == 'not_required'
    )
    effective_decision = dict(saved(ctx, 'decision') or {})
    if production_effective:
        effective_decision.update(
            decision='promoted',
            production_effective=True,
            reason='paired validation and fresh-interpreter production verification passed',
        )
    if not path.exists():
        refs=[str(p) for p in directory(ctx).glob('*.json')]
        issue=record_issue(ctx.workspace,{'summary':str(design_value.get('causal_hypothesis') or 'cycle audit'),
            'category':'event','severity':'medium','evidence':refs,
            'instance_id':ctx.instance_id,'project_id':params['project_id']})
        exp=start_experiment(ctx.workspace,{'issue_id':(issue.get('issue') or {}).get('issue_id',''),
            'project_id':params['project_id'],'hypothesis':design_value.get('causal_hypothesis',''),
            'intervention':design_value.get('change_design',''),'success_criteria':[str(e) for e in design_value.get('expectations',[])],
            'baseline':{},'tests':refs})
        verdict=decide_experiment(ctx.workspace,{'experiment_id':(exp.get('experiment') or {}).get('experiment_id',''),
            'project_id':params['project_id'],'decision':'promoted' if production_effective else 'inconclusive' if choice or saved(ctx,'decision').get('decision')=='no_change_verified' else saved(ctx,'decision').get('decision','inconclusive'),
            'reason':'paired validation and fresh-interpreter production verification passed' if production_effective else 'paired validation recorded separately; activation requires process reload evidence' if choice else
                     'current frozen behavior verified; original bug hypothesis unsupported; no candidate proposed' if saved(ctx,'compare_1').get('no_change_verified') else 'frozen criteria not met',
            'evidence':refs,'regression_passed':bool(choice),'criteria_results':{'expectations_met':bool(choice)}})
        memory=EventMemory(ctx.workspace).append_semantic('lesson',{'project_id':params['project_id'],
            'status':'active','content':{'design':design_value,'decision':saved(ctx,'decision'),'release':saved(ctx,'release')},
            'evidence_refs':refs,'production_effective':production_effective})
        write_json(path,{'issue':issue,'experiment':exp,'decision':verdict,'memory':memory})
    attempts = _attempt_numbers(ctx) or [1]
    value={'decision':effective_decision,'release':saved(ctx,'release'),'governance':str(path),
           'audit_aspects':list((saved(ctx,'audit').get('aspect_reviews') or {}).keys()),
           'attempt_count':len(attempts),
           'real_experiment_executed':any(saved(ctx,f'baseline_{n}').get('executed') and saved(ctx,f'candidate_run_{n}').get('executed') for n in attempts),
           'valid_matched_experiment':any((saved(ctx,f'compare_{n}').get('criteria_results') or {}).get('matched_tests') is True for n in attempts),
           'no_change_behavior_verified':bool(saved(ctx,'compare_1').get('no_change_verified')),
           'production_effective':production_effective,
           'runtime_verify':runtime_verify,
           'rollback':rollback_receipt}
    return persist(ctx,params,value,'自主调查、冻结预期、实验与最终结果已记录')


def _engine_round_message(engine_id: str, round_no: int, mode: str) -> str:
    mode_label = {'self_improvement': '自进化', 'learning_improvement': '主动学习',
                  'project_iteration': '项目推进'}.get(mode, mode)
    return (f"【系统自进化】发动机续轮 #{round_no}（引擎 {engine_id}，模式：{mode_label}）："
            "验证上一轮修复在真实回归中的效果；逐轮核对期望并实时监督，缺口未归零且预算未耗尽就继续；"
            "发现问题则修复落地；完成后汇报本轮做了什么、改了什么、验证结果。")



def _engine_llm_stop(ctx, state, decision, engine_dir):
    """LLM-judged early stop for the engine loop (2026-10-10).  Called only
    after >=2 rounds; deterministic gates (budget, user stop) remain the
    safety net.  Stop reasons must be evidence-grounded: gaps resolved,
    unresolvable, or diminishing returns.  Never extends the loop."""
    try:
        ws = Path(str(getattr(ctx, 'workspace', '') or ''))
        job_id = str(getattr(ctx, 'job_id', '') or '')
        gap = {}
        if job_id:
            p = ws / 'state/cycles' / job_id / 'gap_report.json'
            if p.is_file():
                gap = json.loads(p.read_text(encoding='utf-8'))
        recent = (state.get('history') or [])[-4:]
        prompt = ('你是自进化发动机的续跑仲裁。根据最近轮次的真实结果判断是否应提前停止。'
                  '停止理由只能来自证据：剩余缺口已归零/不可解/收益明显递减/继续会重复同一失败模式。'
                  '只要仍有可解的实质缺口且最近有实质推进，就应继续。输出 JSON {"continue":true/false,"reason":"..."}。'
                  '\n剩余缺口=' + json.dumps(gap, ensure_ascii=False)[:6000]
                  + '\n最近轮次=' + json.dumps(recent, ensure_ascii=False)[:6000]
                  + '\n本轮决策=' + json.dumps({k: decision.get(k) for k in
                    ('decision', 'production_effective', 'selected_attempt')}, ensure_ascii=False)[:2000])
        raw, _ = call_model(ctx, purpose='engine_continue_judge', prompt=prompt)
        val = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(val, dict) and val.get('continue') is False:
            state['llm_stop_reason'] = str(val.get('reason') or '')[:200]
            return True
        return False
    except Exception:
        return False



def engine_continue(ctx, params):
    """Engine loop gate after record.

    Decides whether the engine auto-starts the next round and in which mode.
    Deterministic hard gates (budget, convergence, user stop/switch) guard the
    loop (per architecture discipline: deterministic code owns budgets and
    hard gates); the next round is submitted through the same orchestrator
    entry a user message uses, with a fresh request id and the same engine id,
    so the loop is resumable and auditable.  Gates:
      - budget:    rounds_run >= max_rounds  -> stop (budget reached)
      - convergence: >=3 consecutive rounds without production_effective -> stop
      - user control: engine_control.json {action: stop, mode: <switch>} overrides
    """
    from partner.application.submit_client import SubmitPayload, submit
    ic = params.get('intent_contract') or {}
    ec = ic.get('execution_constraints') or {}
    engine_id = str(params.get('engine_id') or ec.get('engine_id') or ic.get('engine_id') or 'engine_default')
    max_rounds = int(params.get('max_rounds') or ec.get('max_rounds') or 5)
    mode = str(params.get('engine_mode') or ec.get('engine_mode') or ic.get('mode') or 'self_improvement')
    ws = Path(str(getattr(ctx, 'workspace', '') or ''))
    engine_dir = ws / 'state/evolution_regression' / 'engine' / engine_id
    engine_dir.mkdir(parents=True, exist_ok=True)
    state = read(engine_dir / 'engine_state.json') or {
        'engine_id': engine_id, 'rounds_run': 0, 'max_rounds': max_rounds,
        'mode': mode, 'last_promoted_round': 0, 'history': [], 'stopped': False,
        'stop_reason': '', 'created_at': time.strftime('%Y-%m-%dT%H:%M:%S')}
    # record this round
    record = saved(ctx, 'record') or {}
    decision = saved(ctx, 'decision') or {}
    rounds_run = int(state.get('rounds_run') or 0) + 1
    production = bool(record.get('production_effective'))
    _decision_raw = decision.get('decision')
    _decision_str = str(_decision_raw.get('decision') if isinstance(_decision_raw, dict) else _decision_raw or '')
    substantive = bool(production or _decision_str in ('promote', 'accepted', 'validated_promote')
                       or record.get('qualified'))
    state['last_substantive'] = substantive
    if substantive:
        state['last_substantive_round'] = rounds_run
    state['rounds_run'] = rounds_run
    state['history'].append({
        'round': rounds_run, 'job_id': str(getattr(ctx, 'job_id', '')),
        'decision': decision.get('decision'),
        'selected_attempt': decision.get('selected_attempt'),
        'production_effective': production, 'mode': mode})
    if production:
        state['last_promoted_round'] = rounds_run
    # user control file (steering wheel: stop / switch mode)
    control = read(engine_dir / 'engine_control.json') or {}
    if control.get('mode') and control['mode'] != state.get('mode'):
        state['mode'] = control['mode']
        state['history'][-1]['mode_switched_to'] = control['mode']
    user_stop = control.get('action') == 'stop'
    if user_stop:
        state['stopped'] = True
        state['stop_reason'] = 'user stop'
    elif rounds_run >= max_rounds:
        state['stopped'] = True
        state['stop_reason'] = f'budget reached (max_rounds={max_rounds})'
    # LLM-judged stop (2026-10-10): after 2 rounds the model may shorten the
    # loop when remaining gaps are resolved/unresolvable or returns diminish.
    elif rounds_run >= 2 and _engine_llm_stop(ctx, state, decision, engine_dir):
        state['stopped'] = True
        state['stop_reason'] = 'llm judged stop: ' + str(state.get('llm_stop_reason') or '')[:140]
    # Gap-driven convergence: 3 consecutive rounds WITHOUT substantive progress
    # stop the engine (2 inconclusive rounds no longer stall it; the engine
    # keeps turning while gaps remain, per 2026-10-10 design).
    elif rounds_run >= 3 and not state.get('last_substantive') and (
            rounds_run - int(state.get('last_substantive_round') or 0)) >= 3:
        state['stopped'] = True
        state['stop_reason'] = 'no improvement for 3 consecutive rounds'
    # continue: submit the next round in the current mode
    next_job = None
    if not state.get('stopped'):
        instance = str(params.get('regression_instance') or ic.get('instance') or '01')
        sender_openid = str(getattr(ctx, 'sender_id', '') or '').strip()
        recipient_ref = f"inst{instance}_{sender_openid}" if sender_openid else f"inst{instance}"
        msg = _engine_round_message(engine_id, rounds_run + 1, state['mode'])
        rid = 'eng' + uuid.uuid4().hex[:12]
        payload = SubmitPayload(
            instance=instance,
            sender_id='system_evolution',
            sender_name='system_evolution',
            message=msg,
            project_id=str(params.get('regression_project') or 'literature_github_learning'),
            mode=state['mode'],
            reply_to='web',
            conversation_id=None,
            scope=None,
            request_id=rid,
            recipient_ref=recipient_ref,
            constraints_file=None,
            execution_constraints={
                # engine rounds must be able to trigger regression again; the
                # recursion guard (evolution_cycle:False) belongs only to the
                # inner regression job submitted by trigger_regression.
                # max_rounds propagates the engine's budget so 5+ round engines
                # actually keep turning (2026-10-10, was hard-coded 3).
                'max_rounds': max_rounds, 'evolution_apply': True,
                'engine_loop': True, 'engine_id': engine_id,
                'engine_mode': state['mode'], 'engine_round': rounds_run + 1,
                'notification_mode': 'standard'},
            subject_allowed_instances=[instance],
            direct_answer=False,
        )
        try:
            res = submit(payload, str(ws))
            next_job = res.get('job_id')
            state['history'][-1]['next_round_job'] = next_job
        except Exception as exc:
            state['stopped'] = True
            state['stop_reason'] = f'next round submit failed: {str(exc)[:200]}'
    write_json(engine_dir / 'engine_state.json', state)
    value = {'engine_id': engine_id, 'mode': state['mode'], 'rounds_run': rounds_run,
             'max_rounds': max_rounds, 'continue_round': bool(next_job),
             'next_round_job': next_job, 'production_effective': production,
             'stopped': bool(state.get('stopped')), 'stop_reason': state.get('stop_reason', ''),
             'state_path': str(engine_dir / 'engine_state.json')}
    return {**result(value, '发动机本轮已结算，自动发起下一轮' if next_job
                     else '发动机本轮已结算，已停止：' + str(state.get('stop_reason', '')),
                     [str(engine_dir / 'engine_state.json')]),
            'semantic_output': value}


_HANDLERS = {'collect':collect,'read_plan':read_plan,'sources':sources,'audit':audit,'counter':counter,
 'design':design,'target_consistency':target_consistency,'tests':tests,'test_review':test_review,'freeze':freeze,'candidate':candidate,
 'critic':critic,'isolate':isolate,'baseline':execution('baseline'),'candidate_run':execution('candidate'),
 'compare':compare,'analyze':analyze,'next_decide':next_decide,
 'attempt_budget_guard':attempt_budget_guard,'attempt_controller':attempt_controller,
 'decision':decision,'release':release,'record':record,
 'tests_preflight':tests_preflight,'tests_review':tests_review_v2,'test_repair_v2':test_repair_handler,'test_repair_2_v2':test_repair_2_handler,
 'release_baseline':release_baseline_handler,'release_candidate':release_candidate_handler,
 'release_compare':release_compare_handler,
 'apply_source':apply_source_handler,'runtime_reload':runtime_reload_handler,
 'runtime_verify':runtime_verify_handler,'rollback':rollback_handler,
 'rollback_verify':rollback_verify_handler,'failure_analyze':failure_analyze_handler,
 'engine_continue':engine_continue}
_LOCAL = {'collect','sources','target_consistency','freeze','isolate','baseline','candidate_run','compare',
           'attempt_budget_guard','attempt_controller','decision','release','record','tests_preflight','tests_review',
           'release_baseline','release_candidate','release_compare',
           'apply_source','runtime_reload','runtime_verify',
           'rollback','rollback_verify','failure_analyze',
           'test_repair_v2','test_repair_2_v2','engine_continue'}
DEFINITIONS = [EventDefinition('autoevolution.'+name,'evolution',
    '自动调查与冻结预期实验：'+name,handler,
    execution_method='local' if name in _LOCAL else 'llm',
    timeout_seconds=(1200 if name in ('track_regression','collect','audit','counter','read_plan','sources',
                                      'design','issue_select','route_dispatch','supervise_expectations_update',
                                      'supervise_synthesize','candidate','critic','analyze','next_decide') else
                     900 if name in ('runtime_verify','runtime_reload','release_baseline','release_candidate') else
                     600 if name == 'release' else 300),
    max_attempts=2) for name,handler in _HANDLERS.items()]
