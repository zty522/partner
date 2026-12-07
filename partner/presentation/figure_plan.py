"""Executable figure contracts checked before expensive report writing."""
from pathlib import Path
import json
from partner.presentation.figures import KINDS,select,csv_data,json_data


def validate(plans,sources):
    errors=[];normalized=[]
    if not isinstance(plans,list) or not 1<=len(plans)<=10:return [],['choose 1–10 executable figures']
    aliases={r.get('evidence_id'):r['path'] for r in sources if r.get('exists')}
    paths=list(aliases.values());names={}
    for p in paths:names.setdefault(Path(p).name,[]).append(p)
    def resolve(value):
        if value in aliases:return aliases[value]
        if value in paths:return value
        matches=names.get(Path(str(value)).name,[])
        if len(matches)==1:return matches[0]
        # (2026-10-29) execute 是"直接读本地文件"模式：数据文件可能不在证据
        # 清单里但真实存在。LLM 引用真实存在的绝对路径时直接放行——图数据源
        # 的可用性以文件真实存在为准，不必强求来自 E ID 清单。
        if Path(str(value)).is_file():
            return str(value)
        raise ValueError(f'unknown/ambiguous source {value}; use a supplied E ID')
    for value in plans:
        try:
            p=dict(value)
            options=p.pop('parameters', p.pop('params', {}))
            if not isinstance(options,dict):raise ValueError('parameters must be an object')
            if any(k in p and p[k]!=v for k,v in options.items()):raise ValueError('conflicting nested and top-level parameters')
            p={**options,**p};kind=p['kind'];identifier=p['id']
            if kind not in KINDS:raise ValueError(f'unsupported kind {kind}')
            p['source_refs']=[resolve(r) for r in p['source_refs']]
            if not p['source_refs']:raise ValueError('source_refs empty')
            if p.get('pose_path'):p['pose_path']=resolve(p['pose_path'])
            if p.get('residue_source'):p['residue_source']=resolve(p['residue_source'])
            source=Path(p['source_refs'][0])
            if kind=='pdb_structure' and source.suffix.lower()!='.pdb':raise ValueError('pdb_structure first source must be receptor PDB; ligand PDBQT belongs in pose_path')
            if kind=='csv_line':
                if any(Path(raw).suffix.lower()!='.csv' for raw in p['source_refs']):raise ValueError('csv_line requires CSV inputs; for JSON array scores use distribution with rows_key and value_key')
                for raw in p['source_refs']:
                    row=csv_data(raw)[0]
                    float(row[p['x']]);float(row[p['y']])
                if p.get('labels') and len(p['labels'])!=len(p['source_refs']):raise ValueError('labels must match source count')
            if kind=='prediction_scatter':
                if len(p['source_refs']) != 1: raise ValueError('prediction_scatter needs exactly one per-sample CSV')
                if Path(p['source_refs'][0]).suffix.lower() != '.csv': raise ValueError('prediction_scatter needs a CSV input with true_key/pred_key columns')
                # (2026-10-30) 确定性补参：LLM 常漏传 true_key/pred_key（两轮重试
                # 仍漏 → 报告 0 图）。校验层直接从 CSV 表头按语义自动匹配真实列，
                # 不依赖 LLM 记住列名；匹配失败才报错。
                # (2026-10-30 第12轮) 补参加强：LLM 即使传了 true_key/pred_key，
                # 列名也可能与 CSV 实际表头不符（如指向分组误差 CSV 却填
                # actual_age/predicted_age）→ validate 通过、渲染时列不存在才崩。
                # 改为：只要（未传参 或 传的列在表头不存在）都尝试语义重匹配。
                _cols = [str(c) for c in csv_data(p['source_refs'][0])[0]]
                _lcols = [c.lower() for c in _cols]
                _needs_fill = (not p.get('true_key') or not p.get('pred_key')
                               or str(p['true_key']).lower() not in _lcols
                               or str(p['pred_key']).lower() not in _lcols)
                if _needs_fill:
                    _true = next((c for c in _cols if any(t in c.lower() for t in
                                ('actual', 'true', 'ground', 'target', '真实', '实际'))), None)
                    _pred = next((c for c in _cols if any(t in c.lower() for t in
                                ('pred', 'estimat', 'predict', '预测'))), None)
                    if _true and _pred:
                        p['true_key'] = _true
                        p['pred_key'] = _pred
                        p['auto_key_fill'] = True
                    else:
                        raise ValueError(f'prediction_scatter needs a CSV with true/pred columns; got columns {_cols}')
            if kind=='metric_progress':
                if not 2 <= len(p['source_refs']) <= 6: raise ValueError('metric_progress needs 2–6 round records (one per iteration)')
                if p.get('labels') and len(p['labels']) != len(p['source_refs']): raise ValueError('metric_progress labels must match records count')
                if not p.get('metric_path') and not p.get('metric_column'):
                    raise ValueError('metric_progress requires metric_path (JSON) or metric_column (CSV)')
            if kind=='distribution':
                if not p.get('value_key'):raise ValueError('distribution requires value_key (exact numeric field) and rows_key (exact array location)')
                field_name=str(p.get('value_key') or '').lower()
                if any(token in field_name for token in ('byte','confidence','token','hash','exit_code','duration_ms')):
                    raise ValueError('operational metadata is not a research-result distribution')
                # (2026-10-30 第14轮实证) auto 分组误差图源是 CSV
                # （error_comparison_plot_data.csv），validate 只走 json_data →
                # CSV 文本 json.loads 必失败 → auto 图被清空 → PDF 无图。
                # CSV 源用 DictReader 行列表（每行 dict 可直接 select 列）。
                if Path(source).suffix.lower() == '.csv':
                    data = csv_data(source)
                else:
                    data = json_data(source)
                requested=p.get('rows_key','')
                try:rows=select(data,requested)
                except (KeyError,ValueError,TypeError):
                    # Source excerpts wrap sampled arrays for display. Resolve
                    # that wrapper only against an actual existing full array.
                    canonical='.'.join(x for x in requested.split('.') if x not in {'items_preview','tail_preview'})
                    if canonical==requested:raise
                    rows=select(data,canonical)
                    if not isinstance(rows,list):raise ValueError('preview wrapper does not resolve to a real array')
                    p['rows_key']=canonical;p['array_path_resolution']={'requested':requested,'actual':canonical,'scope':'full source array, not prompt sample'}
                if not isinstance(rows,list) or not rows:
                    raise ValueError('rows_key is not a nonempty array')
                measured_values=[]
                for index, item in enumerate(rows):
                    try:
                        measured_values.append(float(select(item, p['value_key'])))
                    except (KeyError, TypeError, ValueError, IndexError) as exc:
                        raise ValueError(f"distribution needs a numeric value in every row; field {p['value_key']!r} "
                                         f"is missing/non-numeric in row {index}. Do not plot exception text or "
                                         "mixed event schemas as a numeric distribution; choose a supported field "
                                         "or a real code_excerpt instead") from exc
                if len(set(measured_values)) < 2:
                    raise ValueError('distribution requires at least two distinct measured values')
                if len(measured_values) < 3:
                    raise ValueError('distribution requires at least three measured rows')
            if kind=='grouped_comparison':
                # (2026-10-30 P1b/P0c) 分组对比图（内外部误差对比）校验：
                # CSV（group,series,value 列）或根数组 JSON；>=2 组、>=2 系列、
                # 数值有限。value_key 缺失时从表头按语义自动补参。
                _rows = None
                if source.suffix.lower() == '.csv':
                    _rows = csv_data(source)
                else:
                    _payload = json_data(source)
                    _rows = _payload if isinstance(_payload, list) else [_payload]
                if not _rows or not isinstance(_rows[0], dict):
                    raise ValueError('grouped_comparison needs CSV rows or a root JSON array of records')
                _gkey = str(p.get('group_key') or 'age_group')
                _skey = str(p.get('series_key') or 'source_type')
                _cols = [str(c) for c in _rows[0]]
                _lcols = [c.lower() for c in _cols]
                if _gkey.lower() not in _lcols:
                    raise ValueError(f'grouped_comparison group column {_gkey!r} missing; columns={_cols}')
                if _skey.lower() not in _lcols:
                    raise ValueError(f'grouped_comparison series column {_skey!r} missing; columns={_cols}')
                _vkey = str(p.get('value_key') or '')
                if not _vkey or _vkey.lower() not in _lcols:
                    _metric = next((c for c in _cols if any(m in c.lower() for m in
                                 ('mae_corrected', 'rmse_corrected', 'mae', 'rmse', 'error'))), None)
                    if not _metric:
                        raise ValueError(f'grouped_comparison needs a numeric metric column; columns={_cols}')
                    p['value_key'] = _metric
                    p['auto_key_fill'] = True
                    _vkey = _metric
                _groups = {}
                for _row in _rows:
                    _g = str(_row[_gkey]); _s = str(_row[_skey]); _v = float(_row[_vkey])
                    if not __import__('math').isfinite(_v):
                        raise ValueError('grouped_comparison values must be finite')
                    _groups.setdefault(_g, {}).setdefault(_s, _v)
                if len(_groups) < 2:
                    raise ValueError('grouped_comparison requires at least two groups')
                if len({s for g in _groups.values() for s in g}) < 2:
                    raise ValueError('grouped_comparison requires at least two series (e.g. internal/external)')
            if kind=='scalar_bar':
                if source.suffix.lower() not in {'.json', '.jsonl'}:
                    raise ValueError('scalar_bar requires one JSON source')
                if not isinstance(values,dict) or not 2<=len(values)<=6:
                    raise ValueError('scalar_bar requires 2–6 labeled numeric selectors')
                data=json_data(source)
                for selector in values.values():
                    number=float(select(data,selector))
                    if not __import__('math').isfinite(number):
                        raise ValueError('scalar_bar selector is not finite')
            if kind=='molecule_grid':
                data=json_data(source); requested=p.get('rows_key','candidates')
                try:
                    rows=select(data,requested)
                except (KeyError,ValueError,TypeError,IndexError):
                    canonical='.'.join(x for x in str(requested).split('.')
                                       if x not in {'items_preview','tail_preview'})
                    if canonical==requested:raise
                    rows=select(data,canonical)
                    if not isinstance(rows,list):
                        raise ValueError('preview wrapper does not resolve to a real molecule array')
                    p['rows_key']=canonical
                    p['array_path_resolution']={
                        'requested':requested,'actual':canonical,
                        'scope':'full source array, not prompt sample'}
                for i in p.get('indices',[0]):rows[int(i)][p.get('smiles_key','canonical_smiles')]
            if kind=='test_matrix':
                if len(p['source_refs']) != 2:
                    raise ValueError('test_matrix requires exactly two JSON test receipts (baseline and candidate)')
                payloads=[]
                for raw in p['source_refs']:
                    rpath=Path(raw)
                    if rpath.suffix.lower() not in {'.json'}:
                        raise ValueError(f'test_matrix requires JSON receipt files, not {rpath.suffix or "no extension"}')
                    try:
                        payloads.append(json.loads(rpath.read_text()))
                    except ValueError as exc:
                        raise ValueError(f'test_matrix source {rpath.name} is not valid JSON: {exc}') from exc
                if any(not d.get('executed') or d.get('timed_out') for d in payloads):
                    raise ValueError('test execution not complete')
                base_cases=[(r.get('class'),r.get('name')) for r in payloads[0].get('cases',[])]
                if not base_cases:
                    raise ValueError('test_matrix baseline receipt has no cases')
                for d in payloads[1:]:
                    other=[(r.get('class'),r.get('name')) for r in d.get('cases',[])]
                    if other!=base_cases:
                        raise ValueError('test sets differ between receipts')
            if kind=='video_frame':float(p['timestamp'])
            if kind=='code_excerpt' and 'start_line' not in p:raise ValueError('code excerpt needs actual start_line/end_line')
            if kind=='existing_image' and source.suffix.lower() not in {'.png','.jpg','.jpeg','.webp','.svg'}:
                raise ValueError('existing_image requires a real image file, not a JSON/CSV summary')
            if kind=='mechanism_diagram':
                # (2026-11-05) 机制图只接受"来源中已陈述的环节+关系"：节点与边
                # 必须自洽（边端点都必须是已列节点），标签长度受限以保证
                # 渲染后框内不溢出，节点数上限避免把整篇报告压成一张图。
                nodes=p.get('nodes') or [];edges=p.get('edges') or []
                if not isinstance(nodes,list) or not isinstance(edges,list):
                    raise ValueError('mechanism_diagram nodes/edges must be arrays')
                if not 3<=len(nodes)<=12:raise ValueError('mechanism_diagram needs 3–12 nodes')
                ids=[str(n.get('id') or '').strip() for n in nodes if isinstance(n,dict)]
                if len(ids)!=len(nodes):raise ValueError('each node must be an object')
                if len(set(ids))!=len(ids) or any(not i for i in ids):
                    raise ValueError('node ids must be unique and non-empty')
                for n in nodes:
                    label=str(n.get('label') or '').strip()
                    if not label:raise ValueError('node label required')
                    if len(label)>20:raise ValueError('node label max 20 chars: '+label)
                if not 2<=len(edges)<=24:raise ValueError('mechanism_diagram needs 2–24 edges')
                for e in edges:
                    if not isinstance(e,dict):raise ValueError('each edge must be an object')
                    if str(e.get('from')) not in ids or str(e.get('to')) not in ids:
                        raise ValueError('edge endpoints must be existing node ids')
                    if len(str(e.get('label') or ''))>16:raise ValueError('edge label max 16 chars')
            normalized.append(p)
        except (KeyError,TypeError,ValueError,IndexError,OSError) as exc:errors.append(f"{value.get('id','?')}: {exc}")
    if len({p.get('id') for p in plans})!=len(plans):errors.append('figure IDs must be unique')
    return normalized,errors


def source_catalog(sources):
    """Expose actual array paths and fields, never display-preview wrapper paths."""
    catalog=[]
    for source in sources:
        path=Path(source['path'])
        if not source.get('exists') or not path.is_file():continue
        row={'source_id':source.get('evidence_id'),'filename':path.name,'format':path.suffix}
        try:
            if path.suffix in {'.json','.jsonl'} and path.stat().st_size<=10_000_000:
                arrays=[]
                def walk(value,key='',depth=0):
                    if depth>5 or len(arrays)>=12:return
                    if isinstance(value,list):
                        sample=value[:8]
                        fields=sorted({k for item in sample if isinstance(item,dict) for k in item})
                        numeric=sorted({k for item in sample if isinstance(item,dict) for k,v in item.items() if isinstance(v,(int,float)) and not isinstance(v,bool)})
                        arrays.append({'rows_key':key,'count':len(value),'fields':fields[:20],'numeric_fields':numeric[:12]})
                    elif isinstance(value,dict):
                        for k,v in value.items():walk(v,f'{key}.{k}' if key else k,depth+1)
                walk(json_data(path));row['actual_arrays']=arrays
            elif path.suffix in {'.py','.txt','.md','.log','.raw'}:
                row['actual_line_count']=len(path.read_text(errors='replace').splitlines())
                if path.suffix=='.py':
                    import ast
                    try:
                        row['function_ranges']=[{'name':node.name,'start_line':node.lineno,'end_line':node.end_lineno} for node in ast.walk(ast.parse(path.read_text())) if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef))][:40]
                    except SyntaxError:pass
            elif path.suffix=='.csv':
                values=csv_data(path);row.update(columns=list(values[0]),rows=len(values))
        except (OSError,ValueError,TypeError) as exc:
            row['read_error']=str(exc)[:120]
        catalog.append(row)
    return catalog


def executable_choices(sources):
    """Offer source-bound executable selectors; the model chooses relevance."""
    choices = []
    for row in source_catalog(sources):
        candidates = []
        if row.get('format') in {'.json', '.jsonl'}:
            source = next((s for s in sources if s.get('evidence_id') == row['source_id']), {})
            try:
                data = json_data(source.get('path', ''))
            except (OSError, ValueError, TypeError):
                data = {}
            if isinstance(data, dict):
                numeric = {str(k):v for k,v in data.items()
                           if isinstance(v,(int,float)) and not isinstance(v,bool)}
                pairs = []
                for key in numeric:
                    if key.startswith('baseline_'):
                        suffix=key[len('baseline_'):]
                        peer='candidate_'+suffix
                        own_peer = ''
                        if peer in numeric:
                            pairs.append((key,peer))
                        # Candidate result records commonly store their own
                        # metric as ``test_rmse`` beside ``baseline_rmse``.
                        # Accept that shape only when the same record carries
                        # concrete candidate-role evidence.
                        else:
                            own_peer = next((name for name in (suffix, 'test_'+suffix)
                                             if name in numeric), '')
                        if not any(pair[0] == key for pair in pairs) and own_peer and (
                            str(data.get('role') or data.get('model_role') or '').lower() == 'candidate'
                            or (isinstance(data.get('features'), list)
                                and len(data.get('features')) >= 2)):
                            pairs.append((key,own_peer))
                for baseline,candidate in pairs[:2]:
                    suffix=baseline[len('baseline_'):]
                    candidates.append({'kind':'scalar_bar','source_refs':[row['source_id']],
                        'values':{'Baseline':baseline,'Candidate':candidate},
                        'y_label':('RMSE' if suffix.lower()=='rmse' else suffix)+'（原数据单位）'})
        for array in row.get('actual_arrays', []):
            for field in array.get('numeric_fields', []):
                if array.get('count', 0) < 5 or any(token in field.lower() for token in (
                        'byte','confidence','token','hash','exit_code','duration_ms')):
                    continue
                candidates.append({'kind':'distribution', 'source_refs':[row['source_id']],
                                   'rows_key':array['rows_key'], 'value_key':field,
                                   'x_label':field + '（原数据单位）'})
        # (2026-10-30 P1b/P0c) 分组对比候选：CSV 含组列 + 系列列（source_type/
        # internal/external）+ 数值指标列 → 直接给 grouped_comparison 计划，
        # 优先于把同一文件降级成 distribution 直方图。
        if row.get('columns') and row.get('rows', 0) >= 4:
            _cols = [str(c) for c in row['columns']]
            _lcols = [c.lower() for c in _cols]
            _gcol = next((c for c in _cols if any(g in c.lower() for g in
                        ('age_group', '年龄段', 'group', 'dataset'))), None)
            _scol = next((c for c in _cols if any(s in c.lower() for s in
                        ('source_type', 'split', 'internal', 'external', 'domain'))), None)
            _mcol = next((c for c in _cols if any(m in c.lower() for m in
                        ('mae_corrected', 'rmse_corrected', 'mae', 'rmse', 'error'))), None)
            if _gcol and _scol and _mcol and _mcol.lower() not in _lcols[:1]:
                candidates.append({'kind':'grouped_comparison',
                                   'source_refs':[row['source_id']],
                                   'group_key':_gcol, 'series_key':_scol,
                                   'value_key':_mcol,
                                   'y_label':_mcol + '（原数据单位）'})
        for function in row.get('function_ranges', [])[:5]:
            candidates.append({'kind':'code_excerpt', 'source_refs':[row['source_id']],
                               'start_line':function['start_line'],
                               'end_line':min(function['end_line'], function['start_line']+23),
                               'function':function['name']})
        kept = 0
        for candidate in candidates:
            candidate.update(id='V'+str(len(choices)+1).zfill(2), required=True)
            valid, errors = validate([candidate], sources)
            if errors: continue
            choices.append({'option_id':candidate['id'], 'filename':row['filename'], 'plan':valid[0]})
            kept += 1
            if kept >= 5: break
    # Put direct outcome comparisons ahead of source-code excerpts and generic
    # distributions.  Otherwise a source-rich learning run can consume the
    # bounded option list before the actual baseline/candidate evidence is
    # even offered to the report planner.
    def priority(choice):
        plan=choice.get('plan') or {}; name=str(choice.get('filename') or '').lower()
        metric=str(plan.get('value_key') or '').lower()
        result_name=any(token in name for token in ('comparison','result','evidence','metrics'))
        return (0 if plan.get('kind')=='scalar_bar' else
                1 if result_name and ('delta' in metric or 'rmse' in metric) else
                2 if result_name else
                3 if plan.get('kind')=='distribution' else 4,
                name, str(choice.get('option_id') or ''))
    return sorted(choices,key=priority)[:50]
