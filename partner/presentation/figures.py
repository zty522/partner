"""Reproducible plotting capabilities. No model-generated pixels or instance dispatch.

Plans use verified source paths and explicit selectors. Every asset is content
addressed by source bytes, renderer version and parameters; retries reuse only
verified assets. A failed required plot never becomes an empty successful report.
"""
from __future__ import annotations
import csv
import hashlib
import json
import math
from pathlib import Path
import subprocess
import threading

RENDERER_VERSION = '1'
RENDERER_SOURCE = Path(__file__).read_bytes()
RENDERER_SHA256 = hashlib.sha256(RENDERER_SOURCE).hexdigest()
PLOT_LOCK = threading.Lock()  # matplotlib global state is not thread safe
KINDS = {
    'video_frame': 'source_refs:[video], timestamp: seconds (choose meaningful moments from transcript)',
    'csv_line': 'source_refs:[CSV,...], x: column, y: column, labels:[], x_label, y_label; optional subtract_initial:true',
    'convergence': 'source_refs:[CSV,...], time_column, energy_column; measured step vs max relative energy error, dimensionless unless source says otherwise',
    'pdb_structure': 'source_refs:[PDB], residues:[integers] OR residue_source:E-ID of pocket JSON with residues_key:target_residue_set (use whole set); chain, local:false for whole protein or true for pocket, optional pose_path (MODEL 1 only); coordinates in angstrom',
    'molecular_diversity': 'source_refs:[candidate JSON or JSONL], rows_key:candidates (JSONL root array uses empty string), smiles_key:canonical_smiles; compute actual Morgan r=2 2048-bit similarities and Murcko scaffold counts',
    'molecule_grid': 'source_refs:[JSON or JSONL], rows_key:candidates (JSONL root array uses empty string), smiles_key:canonical_smiles, id_key:candidate_id, indices:[0,...] (max 6)',
    'distribution': 'source_refs:[JSON or JSONL], rows_key: dot-separated array key (JSONL root uses empty string), value_key: numeric field, x_label with evidenced units',
    'grouped_comparison': 'source_refs:[CSV or root-array JSON], group_key: group column (e.g. age_group), series_key: series column (e.g. source_type), value_key: numeric column, labels:{series: 中文名}, x_label, y_label; grouped bar chart answering 内外部/分组对比',
    'scalar_bar': 'source_refs:[JSON], values:{中文标签: dot-separated numeric field}, y_label; compare 2–6 scalar measurements from one real record',
    'prediction_scatter': 'source_refs:[CSV with per-sample rows], true_key: ground-truth column, pred_key: predicted column, id_key optional sample-id column; scatter y_true vs y_pred with y=x identity line, R²/MAE annotated from the actual values',
    'metric_progress': 'source_refs:[JSON or CSV per round, 2–6 records], metric_path: dot-separated numeric metric (JSON) or metric column (CSV), labels:[中文 per round], y_label; line/bar across iteration rounds showing trend of one measured metric',
    'experiment_timeline': 'source_refs:[JSON] containing groups.*.future_state_timeline and func_ticks; separate clocks explicitly shown',
    'test_matrix': 'source_refs:[baseline_receipt.json,candidate_receipt.json], labels:[baseline,candidate]; exact same testcase identity required',
    'code_excerpt': 'source_refs:[text/code], start_line, end_line (max 24); actual source only',
    'mechanism_diagram': 'source_refs:[报告大纲/材料/代码文本], nodes:[{id,label,group}](6–12个,label≤20字), edges:[{from,to,label}](2–24条,label≤16字,endpoints必须是节点id), groups:[阶段名,最多5个]; 用于讲清多阶段流程/模块数据流/因果链/状态迁移，一组一列从左到右，渲染器自动布局并标注示意',
    'existing_image': 'source_refs:[PNG/JPEG/WebP/SVG], caption based on evidence; SVG converted to PNG',
}


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''): h.update(block)
    return h.hexdigest()


def select(data, key):
    parts = [part for part in str(key or '').split('.') if part]
    for index, part in enumerate(parts):
        if isinstance(data, list):
            if part == 'length':
                if index != len(parts) - 1:
                    raise ValueError('length selector must be the last path segment')
                data = len(data)
                break
            try:
                data = data[int(part)]
            except ValueError:
                raise ValueError(f'selector segment {part!r} is not a valid list index') from None
        else:
            data = data[part]
    return data


def json_data(path):
    path = Path(path)
    if path.suffix.lower() == '.jsonl':
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return json.loads(path.read_text())


def csv_data(path):
    with Path(path).open() as f: rows = list(csv.DictReader(f))
    if len(rows) < 2: raise ValueError('plot requires at least two measured rows')
    return rows


def verify_asset(asset):
    from PIL import Image
    path = Path(asset['path'])
    if digest(path) != asset['sha256']: raise ValueError('figure bytes changed')
    for row in asset['sources']:
        if digest(row['path']) != row['sha256']: raise ValueError('figure source changed')
    with Image.open(path) as im:
        im.verify()
    with Image.open(path) as im:
        if min(im.size) < 240: raise ValueError('figure resolution too small')
    return True


def render(plan, directory, allowed_paths):
    from partner.runtime.action_execution import write_json
    kind = plan.get('kind')
    if kind not in KINDS: raise ValueError(f'unsupported real plotting capability: {kind}')
    paths = [Path(p).resolve() for p in plan.get('source_refs', [])]
    if plan.get('residue_source'): paths.append(Path(plan['residue_source']).resolve())
    if plan.get('pose_path'): paths.append(Path(plan['pose_path']).resolve())
    allowed = {str(Path(p).resolve()) for p in allowed_paths}
    if not paths or any(str(p) not in allowed or not p.is_file() for p in paths):
        raise ValueError('all figure inputs must be collected evidence files')
    sources = [{'path':str(p), 'sha256':digest(p)} for p in paths]
    fingerprint = hashlib.sha256(json.dumps({'plan':plan,'sources':sources,'renderer':RENDERER_VERSION,
        'script_sha256':RENDERER_SHA256}, sort_keys=True).encode()).hexdigest()
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    script_snapshot=directory/('renderer_'+RENDERER_SHA256[:20]+'.py')
    if not script_snapshot.exists(): script_snapshot.write_bytes(RENDERER_SOURCE)
    receipt = directory / (fingerprint[:20]+'.json')
    if receipt.is_file():
        old = json.loads(receipt.read_text())
        try:
            verify_asset(old)
            return old
        except (OSError, ValueError): pass
    target = directory/(fingerprint[:20]+'.png')
    measured = {}
    with PLOT_LOCK:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
        for font in ('/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc', '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc'):
            if Path(font).exists():
                font_manager.fontManager.addfont(font)
                plt.rcParams['font.family'] = font_manager.FontProperties(fname=font).get_name()
                break
        plt.rcParams.update({'font.size':12, 'axes.unicode_minus':False, 'axes.spines.top':False,'axes.spines.right':False})
        fig, ax = plt.subplots(figsize=(10,5.8), layout='constrained')
        try:
            if kind == 'video_frame':
                t = float(plan['timestamp'])
                probe = json.loads(subprocess.run(['ffprobe','-v','error','-show_format','-of','json',str(paths[0])], capture_output=True,text=True,check=True,timeout=20).stdout)
                if not 0 <= t < float(probe['format']['duration']): raise ValueError('timestamp outside actual video')
                # Decode by timestamps, rather than fabricate or label a montage as a frame.
                subprocess.run(['ffmpeg','-v','error','-ss',str(t),'-i',str(paths[0]),'-frames:v','1','-y',str(target)],check=True,capture_output=True,timeout=45)
                measured = {'requested_timestamp_seconds':t, 'video_duration_seconds':float(probe['format']['duration']),
                            'selection':'ffmpeg timestamp seek; frame at or immediately after requested time'}
            elif kind == 'existing_image':
                from PIL import Image, ImageOps
                if paths[0].suffix.lower() == '.svg':
                    import cairosvg
                    cairosvg.svg2png(url=str(paths[0]), write_to=str(target), output_width=1600)
                else:
                    with Image.open(paths[0]) as im: ImageOps.exif_transpose(im).convert('RGB').save(target)
            elif kind == 'csv_line':
                measured['series'] = []
                for i, path in enumerate(paths):
                    rows = csv_data(path)
                    x = [float(r[plan['x']]) for r in rows]; y = [float(r[plan['y']]) for r in rows]
                    if not all(math.isfinite(v) for v in x+y): raise ValueError('non-finite measured values')
                    if plan.get('subtract_initial'): y = [v-y[0] for v in y]
                    label = (plan.get('labels') or [p.stem for p in paths])[i]
                    ax.plot(x,y,label=label,linewidth=1.6)
                    measured['series'].append({'source':str(path),'rows':len(rows),'x_min':min(x),'x_max':max(x),'y_min':min(y),'y_max':max(y)})
                ax.set(xlabel=plan.get('x_label',plan['x']),ylabel=plan.get('y_label',plan['y']))
                ax.legend(); ax.grid(alpha=.18)
            elif kind == 'convergence':
                points = []
                for path in paths:
                    rows = csv_data(path); times = [float(r[plan.get('time_column','time')]) for r in rows]
                    energy = [float(r[plan.get('energy_column','energy')]) for r in rows]
                    steps = [b-a for a,b in zip(times,times[1:])]
                    dt = sum(steps)/len(steps)
                    if dt<=0 or max(abs(s-dt) for s in steps)>max(1e-9,dt*1e-4): raise ValueError('nonuniform time steps')
                    if energy[0] == 0: raise ValueError('relative error undefined for zero initial energy')
                    error = max(abs(e-energy[0])/abs(energy[0]) for e in energy)
                    if error<=0: raise ValueError('zero error cannot be fitted on log axes')
                    points.append({'step':dt,'error':error,'start':times[0],'end':times[-1]})
                if len(points)<2 or max(p['end'] for p in points)-min(p['end'] for p in points)>1e-8: raise ValueError('convergence requires matched end times')
                import numpy as np
                slope = float(np.polyfit(np.log([p['step'] for p in points]),np.log([p['error'] for p in points]),1)[0])
                points.sort(key=lambda p:p['step'])
                ax.loglog([p['step'] for p in points],[p['error'] for p in points],'o-',label=f'实测拟合斜率 {slope:.4f}')
                ax.set(xlabel='步长 dt（对数坐标；使用原数据时间单位）',ylabel='最大相对能量误差（对数坐标）'); ax.legend(); ax.grid(alpha=.2)
                measured={'points':points,'log_log_slope':slope,'metric_definition':'maximum absolute relative energy deviation across ALL sampled rows in the full interval; NOT endpoint error'}
            elif kind == 'scalar_bar':
                data = json_data(paths[0])
                values = plan.get('values') or {}
                if not isinstance(values, dict) or not 2 <= len(values) <= 6:
                    raise ValueError('scalar_bar needs 2–6 labeled selectors')
                labels = list(values)
                numbers = [float(select(data, values[label])) for label in labels]
                if not all(math.isfinite(value) for value in numbers):
                    raise ValueError('scalar_bar values must be finite')
                # (2026-10-25) 无信息量图拒绝：全零 / 全相等（无差异）的柱状图
                # 不渲染——"命中 0 篇、已总结 0 篇" 这类图对读者无意义，PDF 里
                # 不应出现占位装饰图。返回 None 由调用方降级为文字说明。
                if all(v == 0 for v in numbers) or (max(numbers) - min(numbers) == 0):
                    raise ValueError('scalar_bar values carry no information (all equal or zero)')
                bars = ax.bar(labels, numbers, color=['#547AA5', '#D97745', '#6B9F78', '#8B6FA8', '#B99A45', '#5B8C85'][:len(labels)])
                ax.bar_label(bars, fmt='%.4g', padding=3)
                ax.set(ylabel=plan.get('y_label', '原数据单位'))
                ax.grid(axis='y', alpha=.18)
                measured = {'values': dict(zip(labels, numbers)),
                            'selectors': values, 'source': str(paths[0])}
            elif kind == 'pdb_structure':
                import numpy as np
                atoms = _atoms(paths[0]); chain = plan.get('chain'); selected = set(map(int,plan.get('residues',[])))
                if plan.get('residue_source'):
                    selected=set(map(int,select(json.loads(Path(plan['residue_source']).read_text()),plan.get('residues_key','target_residue_set'))))
                atoms = [a for a in atoms if not chain or a['chain']==chain]
                ca = [a for a in atoms if a['name']=='CA']
                if not ca: raise ValueError('no protein alpha carbons in supplied PDB')
                highlight = [a for a in atoms if a['residue'] in selected]
                if selected and selected-set(a['residue'] for a in highlight): raise ValueError('requested residues absent')
                fig.clear(); ax=fig.add_subplot(111,projection='3d')
                for ch in sorted(set(a['chain'] for a in ca)):
                    xyz=np.array([a['xyz'] for a in ca if a['chain']==ch]); ax.plot(*xyz.T,color='#7297b5',alpha=.6,linewidth=1.8)
                if highlight:
                    xyz=np.array([a['xyz'] for a in highlight]); ax.scatter(*xyz.T,c='#d58a2e',s=10,alpha=.65,label='指定残基重原子')
                    if plan.get('local'):
                        center=xyz.mean(axis=0); radius=max(np.ptp(xyz,axis=0).max()/2+5,8)
                        ax.set(xlim=(center[0]-radius,center[0]+radius),ylim=(center[1]-radius,center[1]+radius),zlim=(center[2]-radius,center[2]+radius))
                if plan.get('pose_path'):
                    pose=_atoms(paths[-1]); xyz=np.array([a['xyz'] for a in pose]); ax.scatter(*xyz.T,c='#b63364',s=28,label='配体 MODEL 1 重原子')
                    measured['pose_atoms']=len(pose)
                ax.set(xlabel='X (Å)',ylabel='Y (Å)',zlabel='Z (Å)'); ax.view_init(elev=25,azim=-55)
                if highlight: ax.legend(loc='upper left',fontsize=10)
                measured.update({'model':1,'representation':'CA trace and selected heavy atoms; not molecular surface','chain':chain,'residues':sorted(selected),'coordinate_unit':'angstrom','atoms':len(atoms)})
            elif kind == 'molecular_diversity':
                from rdkit import Chem,DataStructs
                from rdkit.Chem import rdFingerprintGenerator
                from rdkit.Chem.Scaffolds import MurckoScaffold
                from collections import Counter
                rows=select(json_data(paths[0]),plan.get('rows_key','candidates'))
                mols=[Chem.MolFromSmiles(r[plan.get('smiles_key','canonical_smiles')]) for r in rows]
                if len(mols)<2 or any(m is None for m in mols):raise ValueError('diversity needs at least two valid actual molecules')
                generator=rdFingerprintGenerator.GetMorganGenerator(radius=2,fpSize=2048)
                fps=[generator.GetFingerprint(m) for m in mols]
                similarities=[DataStructs.TanimotoSimilarity(fps[i],fps[j]) for i in range(len(fps)) for j in range(i)]
                scaffolds=Counter(Chem.MolToSmiles(MurckoScaffold.GetScaffoldForMol(m)) for m in mols)
                fig.clear();left,right=fig.subplots(1,2)
                left.hist(similarities,bins=12,color='#416d91',edgecolor='white');left.set(xlabel='Morgan 指纹 Tanimoto 相似度',ylabel='候选对数',title='集合内两两结构相似度')
                frequencies=Counter(scaffolds.values());right.bar(list(frequencies),list(frequencies.values()),color='#c58b38');right.set(xlabel='每种骨架包含的候选数',ylabel='骨架种类数',title=f'{len(scaffolds)} 种 Murcko 骨架')
                measured={'molecule_count':len(mols),'pair_count':len(similarities),'mean_tanimoto':sum(similarities)/len(similarities),'scaffold_count':len(scaffolds),'scaffold_frequency_counts':dict(frequencies),'radius':2,'bits':2048}
            elif kind == 'molecule_grid':
                from rdkit import Chem
                from rdkit.Chem import Draw
                rows=select(json_data(paths[0]),plan.get('rows_key','candidates'))
                indices=plan.get('indices',list(range(min(6,len(rows)))))
                if not 1<=len(indices)<=6: raise ValueError('select 1–6 readable molecules')
                chosen=[rows[int(i)] for i in indices]; smiles=[r[plan.get('smiles_key','canonical_smiles')] for r in chosen]
                mols=[Chem.MolFromSmiles(s) for s in smiles]
                if any(m is None for m in mols): raise ValueError('invalid SMILES')
                Draw.MolsToGridImage(mols,molsPerRow=2,subImgSize=(650,400),legends=[str(r.get(plan.get('id_key','candidate_id'),'')) for r in chosen]).save(target)
                measured={'indices':indices,'smiles':smiles}
            elif kind == 'distribution':
                # (2026-10-30 第16轮实证) LLM/auto 的 distribution 计划源是
                # 分组误差 CSV（error_comparison_plot_data.csv），render 仍走
                # json_data → CSV 文本 JSONDecodeError → required 图失败 → PDF 中断。
                # CSV 源用 DictReader 行列表（每行 dict 可直接 select 列）。
                if Path(paths[0]).suffix.lower() == '.csv':
                    data = csv_data(paths[0])
                else:
                    data = json_data(paths[0])
                rows=select(data,plan.get('rows_key',''))
                values=[float(select(r,plan['value_key'])) for r in rows]
                if not values or not all(math.isfinite(v) for v in values): raise ValueError('no finite measured values')
                ax.hist(values,bins=min(12,max(3,int(math.sqrt(len(values))))),color='#416d91',edgecolor='white')
                ax.set(xlabel=plan.get('x_label',plan['value_key']),ylabel='候选数量')
                measured={'count':len(values),'min':min(values),'max':max(values),'mean':sum(values)/len(values)}
            elif kind == 'grouped_comparison':
                # (2026-10-30 P1b) 分组对比图：x=组（年龄段），每组建数=系列数
                # （internal/external），直接回答"年龄段×内外部误差对比"诉求，
                # 取代把分组误差 CSV 降级成单张分布直方图的做法。
                # 数据源：CSV（age_group,source_type,mae_corrected,...）或根数组
                # JSON（[{age_group,source_type,mae_corrected}, ...]）。
                _src = paths[0]
                if _src.suffix.lower() == '.csv':
                    _rows = csv_data(_src)
                else:
                    _payload = json_data(_src)
                    _rows = _payload if isinstance(_payload, list) else [_payload]
                _gkey = str(plan.get('group_key') or 'age_group')
                _skey = str(plan.get('series_key') or 'source_type')
                _vkey = str(plan.get('value_key') or '')
                if not _rows or _gkey not in _rows[0] or _skey not in _rows[0] or not _vkey:
                    raise ValueError('grouped_comparison needs group/series/value columns present in data')
                if _vkey not in _rows[0]:
                    raise ValueError(f'grouped_comparison value column {_vkey!r} missing; columns={list(_rows[0])}')
                import collections as _co
                _data = _co.OrderedDict()
                for _row in _rows:
                    _g = str(_row[_gkey]); _s = str(_row[_skey])
                    _v = float(_row[_vkey])
                    if not math.isfinite(_v):
                        raise ValueError('grouped_comparison values must be finite')
                    _data.setdefault(_g, {})[_s] = _v
                if len(_data) < 2:
                    raise ValueError('grouped_comparison requires at least two groups')
                _groups = list(_data)
                _series = list(dict.fromkeys(str(r[_skey]) for r in _rows))
                if len(_series) < 2:
                    raise ValueError('grouped_comparison requires at least two series (e.g. internal/external)')
                _labels = plan.get('labels') or {s: s for s in _series}
                import numpy as _np
                _x = _np.arange(len(_groups))
                _width = 0.8 / len(_series)
                _palette = ['#547AA5', '#D97745', '#6B9F78', '#8B6FA8', '#B99A45', '#5B8C85']
                for _i, _s in enumerate(_series):
                    _vals = [_data[_g].get(_s, float('nan')) for _g in _groups]
                    _bars = ax.bar(_x + (_i - (len(_series) - 1) / 2) * _width, _vals,
                                   _width, label=str(_labels.get(_s, _s)),
                                   color=_palette[_i % len(_palette)], edgecolor='white', linewidth=.4)
                    for _bx, _bv in zip(_bars, _vals):
                        if math.isfinite(_bv):
                            ax.annotate(f'{_bv:.3g}', (_bx.get_x() + _bx.get_width() / 2, _bv),
                                        textcoords='offset points', xytext=(0, 4),
                                        ha='center', fontsize=9, color='#263238')
                ax.set_xticks(_x, _groups)
                ax.set(xlabel=plan.get('x_label', _gkey), ylabel=plan.get('y_label', _vkey + '（原数据单位）'))
                ax.legend(); ax.grid(axis='y', alpha=.18)
                measured = {'groups': _groups, 'series': _series,
                            'values': {g: {s: (None if not math.isfinite(_data[g].get(s, float('nan')))
                                              else round(_data[g].get(s, float('nan')), 5))
                                           for s in _series}
                                       for g in _groups},
                            'source': str(_src)}
            elif kind == 'prediction_scatter':
                # 文献风格：真实 vs 预测散点 + y=x 理想线，标注 R²/MAE（从
                # 实际逐样本数值现算）。适合预测类任务的"模型到底准不准"结论图。
                rows = csv_data(paths[0])
                true_key = str(plan.get('true_key') or 'y_true')
                pred_key = str(plan.get('pred_key') or 'y_pred')
                if true_key not in rows[0] or pred_key not in rows[0]:
                    raise ValueError('prediction_scatter needs true_key/pred_key columns in CSV')
                y_true = [float(r[true_key]) for r in rows]
                y_pred = [float(r[pred_key]) for r in rows]
                if len(y_true) < 3 or not all(math.isfinite(v) for v in y_true + y_pred):
                    raise ValueError('prediction_scatter needs >=3 finite per-sample rows')
                import numpy as np
                yt = np.asarray(y_true); yp = np.asarray(y_pred)
                ss_res = float(((yt - yp) ** 2).sum())
                ss_tot = float(((yt - yt.mean()) ** 2).sum())
                r2 = 1 - ss_res / ss_tot if ss_tot > 0 else float('nan')
                mae = float(np.abs(yt - yp).mean())
                ax.scatter(yt, yp, s=22, alpha=.55, edgecolors='white', linewidths=.4, color='#416d91', label='样本')
                lo, hi = min(yt.min(), yp.min()), max(yt.max(), yp.max())
                pad = (hi - lo) * .06 or 1.0
                ax.plot([lo - pad, hi + pad], [lo - pad, hi + pad], '--', color='#b63364', linewidth=1.4, label='理想（预测=真实）')
                ax.set(xlabel=plan.get('x_label', '真实值'), ylabel=plan.get('y_label', '预测值'))
                ax.set_xlim(lo - pad, hi + pad); ax.set_ylim(lo - pad, hi + pad)
                ax.legend(loc='lower right'); ax.grid(alpha=.15)
                ax.text(.97, .04, f'R² = {r2:.3f}   MAE = {mae:.3g}', transform=ax.transAxes,
                        ha='right', va='bottom', fontsize=11, color='#263238',
                        bbox=dict(boxstyle='round,pad=.35', facecolor='#F1F5F9', edgecolor='#CBD5E1'))
                measured = {'samples': len(y_true), 'r2': (None if not math.isfinite(r2) else round(r2, 4)),
                            'mae': round(mae, 4),
                            'true_min': float(yt.min()), 'true_max': float(yt.max()),
                            'pred_min': float(yp.min()), 'pred_max': float(yp.max()), 'source': str(paths[0])}
            elif kind == 'metric_progress':
                # 文献风格：跨迭代轮次追踪一个实测指标（R²/MAE/损失等），
                # 直接回答"迭代有没有在变好"；每个点标注实际数值。
                if not 2 <= len(paths) <= 6:
                    raise ValueError('metric_progress needs 2–6 round records')
                import numpy as np
                metric_path = str(plan.get('metric_path') or '')
                metric_col = str(plan.get('metric_column') or '')
                labels = plan.get('labels') or [p.stem for p in paths]
                if len(labels) != len(paths):
                    raise ValueError('metric_progress labels must match records count')
                values = []
                for path in paths:
                    if path.suffix.lower() == '.csv':
                        rows = csv_data(path)
                        if not metric_col or metric_col not in rows[0]:
                            raise ValueError('metric_progress CSV needs metric_column')
                        values.append(float(rows[-1][metric_col]))
                    else:
                        data = json_data(path)
                        if not metric_path:
                            raise ValueError('metric_progress JSON needs metric_path')
                        values.append(float(select(data, metric_path)))
                    if not math.isfinite(values[-1]):
                        raise ValueError('metric_progress values must be finite')
                xs = list(range(1, len(values) + 1))
                ax.plot(xs, values, 'o-', color='#416d91', linewidth=1.8, markersize=6, label='实测指标')
                for x, v in zip(xs, values):
                    ax.annotate(f'{v:.3g}', (x, v), textcoords='offset points', xytext=(0, 7),
                                ha='center', fontsize=9.5, color='#263238')
                ax.set_xticks(xs, [str(l) for l in labels])
                ax.set(xlabel=plan.get('x_label', '迭代轮次'), ylabel=plan.get('y_label', '指标值'))
                ax.grid(alpha=.18)
                measured = {'rounds': len(values), 'values': {str(labels[i]): round(values[i], 5) for i in range(len(values))},
                            'metric_path': metric_path or metric_col, 'source': [str(p) for p in paths]}
            elif kind == 'experiment_timeline':
                data=json.loads(paths[0].read_text()); measured['groups']={}
                ticklabels=[]
                for i,(name,g) in enumerate(data['groups'].items()):
                    events=g['future_state_timeline']; ticks=g['func_ticks']
                    ax.scatter([e['t_ms'] for e in events],[2*i]*len(events),marker='|',s=220,color='#416d91')
                    ax.scatter([e['t_ms_local'] for e in ticks],[2*i+1]*len(ticks),marker='|',s=150,color='#cd862c')
                    timeout=next(e for e in events if e.get('exception_type')=='TimeoutError')
                    ax.annotate(f"等待结束；cancelled={timeout['inner_cancelled']}",(timeout['t_ms'],2*i),xytext=(0,-24),textcoords='offset points',fontsize=10)
                    ticklabels += [name+' / Future',name+' / 函数']
                    measured['groups'][name]={'future_events':events,'function_return':[e for e in ticks if e.get('phase')=='func_return'],'function_tick_count':sum(e.get('phase')=='tick' for e in ticks),'return_record_count':sum(e.get('phase')=='func_return' for e in ticks),'total_record_count':len(ticks)}
                ax.set_yticks(range(len(ticklabels)),ticklabels); ax.set_xlabel('毫秒；Future 使用组时钟，函数使用本地时钟（不可当成同步绝对时间）'); ax.grid(axis='x',alpha=.2)
            elif kind == 'test_matrix':
                data=[json.loads(p.read_text()) for p in paths]
                if any(not d.get('executed') or d.get('timed_out') for d in data): raise ValueError('test execution not complete')
                names=[(r['class'],r['name']) for r in data[0]['cases']]
                if any([(r['class'],r['name']) for r in d['cases']]!=names for d in data): raise ValueError('test sets differ')
                values=[[0 if r.get('failed') or r.get('error') else .5 if r.get('skipped') else 1 for r in d['cases']] for d in data]
                ax.imshow(values,vmin=0,vmax=1,cmap='RdYlGn',aspect='auto')
                for y,row in enumerate(values):
                    for x,v in enumerate(row): ax.text(x,y,{0:'失败',.5:'跳过',1:'通过'}[v],ha='center',va='center',fontsize=18)
                ax.set_xticks(range(len(names)),[f'用例 {i+1}' for i in range(len(names))]); ax.set_yticks(range(len(data)),plan.get('labels',[p.stem for p in paths]))
                measured={'test_cases':names,'outcomes':values,'performance_not_measured':True}
            elif kind == 'mechanism_diagram':
                # (2026-11-05) 机制图：LLM 只给"环节+关系"，坐标/配色/换行由
                # 渲染器确定性决定——不让模型直接吐 SVG（非法标记、越界、字体
                # 缺失都会坏图），同一计划重渲染必须得到同一张图。
                # 跨 2 列以上的边统一走顶部通道（节点框之上），避免直线穿过
                # 中间列的节点框；相邻列/同列才走直连。
                from matplotlib.patches import FancyBboxPatch
                nodes = [dict(n) for n in (plan.get('nodes') or []) if isinstance(n, dict)]
                edges = [dict(e) for e in (plan.get('edges') or []) if isinstance(e, dict)]
                ids = [str(n.get('id') or '').strip() for n in nodes]
                if not 3 <= len(nodes) <= 12:
                    raise ValueError('mechanism diagram needs 3-12 nodes')
                if len(set(ids)) != len(ids) or any(not i for i in ids):
                    raise ValueError('node ids must be unique and non-empty')
                groups = [str(g).strip() for g in (plan.get('groups') or []) if str(g).strip()]
                for n in nodes:
                    g = str(n.get('group') or '').strip()
                    if g and g not in groups:
                        groups.append(g)
                if not groups:
                    groups = ['流程']
                by_group = {}
                for n in nodes:
                    g = str(n.get('group') or '').strip() or groups[0]
                    by_group.setdefault(g, []).append(n)
                columns = [g for g in groups if by_group.get(g)]
                ncol = len(columns)
                max_rows = max(len(by_group[g]) for g in columns)
                y_top, y_bottom = 0.74, 0.26
                box_w = min(0.18, 0.66 / ncol)
                box_h = min(0.15, ((y_top - y_bottom) / max_rows) * 0.78)
                lanes = [0.86, 0.90, 0.94]
                palette = ['#3b6b8f', '#2f6f5e', '#8a5a2f', '#5d5470', '#7a3f45']
                fig.set_size_inches(10.4, 2.7 + 0.95 * max_rows)
                ax.axis('off')
                ax.set_xlim(0, 1)
                ax.set_ylim(0, 1)
                positions, col_of = {}, {}
                for ci, gname in enumerate(columns):
                    x = (ci + 0.5) / ncol
                    ax.text(x, 0.975, gname, ha='center', va='center', fontsize=10.5,
                            color='#37474f', fontweight='bold')
                    rows = by_group[gname]
                    step = (y_top - y_bottom) / max(1, len(rows))
                    for ri, node in enumerate(rows):
                        y = y_top - (ri + 0.5) * step
                        positions[str(node['id'])] = (x, y)
                        col_of[str(node['id'])] = ci
                for node in nodes:
                    nid = str(node['id'])
                    x, y = positions[nid]
                    gname = str(node.get('group') or '').strip() or columns[0]
                    color = palette[columns.index(gname) % len(palette)]
                    ax.add_patch(FancyBboxPatch((x - box_w / 2, y - box_h / 2), box_w, box_h,
                                                boxstyle='round,pad=0.006,rounding_size=0.018',
                                                linewidth=1.1, edgecolor=color, facecolor='#ffffff', zorder=2))
                    ax.text(x, y, chr(10).join(_wrap_cjk(str(node.get('label') or '').strip(), 9)),
                            ha='center', va='center', fontsize=9.5, color='#1f2933', zorder=3,
                            linespacing=1.25)
                arrow = {'arrowstyle': '-|>', 'color': '#546e7a', 'lw': 1.15, 'shrinkA': 0, 'shrinkB': 0}
                cross_n = 0
                for edge in edges:
                    a, b = str(edge.get('from')), str(edge.get('to'))
                    if a not in positions or b not in positions:
                        raise ValueError('edge endpoint is not a listed node: ' + a + '->' + b)
                    x1, y1 = positions[a]
                    x2, y2 = positions[b]
                    c1, c2 = col_of[a], col_of[b]
                    if c1 == c2 and abs(y2 - y1) > 0.02:
                        top = a if y1 < y2 else b
                        bot = b if top == a else a
                        xa, ya = positions[top]
                        xb, yb = positions[bot]
                        ax.annotate('', xy=(xb, yb + box_h / 2), xytext=(xa, ya - box_h / 2),
                                    arrowprops=dict(arrow), zorder=1)
                        lx, ly, ha, va = xa + 0.012, (ya - box_h / 2 + yb + box_h / 2) / 2, 'left', 'center'
                    elif abs(c2 - c1) == 1:
                        s = 1 if x2 > x1 else -1
                        x1e, x2e = x1 + s * box_w / 2, x2 - s * box_w / 2
                        ax.annotate('', xy=(x2e, y2), xytext=(x1e, y1), arrowprops=dict(arrow), zorder=1)
                        lx, ly, ha, va = (x1e + x2e) / 2, (y1 + y2) / 2 + 0.028, 'center', 'bottom'
                    else:
                        lane = lanes[cross_n % len(lanes)]
                        cross_n += 1
                        ax.plot([x1, x1, x2, x2], [y1 + box_h / 2, lane, lane, y2 + box_h / 2],
                                color='#546e7a', lw=1.05, zorder=1, solid_capstyle='butt')
                        ax.annotate('', xy=(x2, y2 + box_h / 2), xytext=(x2, lane),
                                    arrowprops=dict(arrow), zorder=1)
                        lx, ly, ha, va = (x1 + x2) / 2, lane + 0.006, 'center', 'bottom'
                    elabel = str(edge.get('label') or '').strip()
                    if elabel:
                        ax.text(lx, ly, elabel, ha=ha, va=va, fontsize=8, color='#455a64', zorder=4,
                                bbox={'facecolor': 'white', 'edgecolor': 'none', 'alpha': 0.92, 'pad': 1.6})
                fig.text(0.5, 0.012, '示意：仅呈现来源中已陈述的环节与关系；位置与箭头方向不代表精确时序或比例',
                         ha='center', va='bottom', fontsize=9, color='#607d8b')
                measured = {'nodes': len(nodes), 'edges': len(edges), 'groups': columns,
                            'schematic': True, 'layout': 'one column per stage, overhead lanes'}
            elif kind == 'code_excerpt':
                lines=paths[0].read_text().splitlines(); start=int(plan.get('start_line',1)); end=int(plan.get('end_line',min(start+15,len(lines))))
                if not 1<=start<=end<=len(lines) or end-start>=24: raise ValueError('invalid readable source range')
                fig.set_size_inches(10, max(1.8, 1.0 + (end-start+1)*.23))
                ax.axis('off'); ax.text(0,1,'\n'.join(f'{n:>4}  {lines[n-1]}' for n in range(start,end+1)),va='top',transform=ax.transAxes,fontsize=10)
                measured={'start_line':start,'end_line':end,'verbatim':True}
            if not target.exists():
                ax.set_title({'csv_line':f"{plan.get('y','')} / {plan.get('x','')}",'convergence':'实测步长与能量误差','pdb_structure':'PDB 结构与所选重原子','distribution':'原始记录分布','grouped_comparison':'分组对比','prediction_scatter':'预测 vs 真实','metric_progress':'跨轮指标趋势','experiment_timeline':'外层状态与后台函数记录','test_matrix':'同组测试前后状态','code_excerpt':'实际代码节选','mechanism_diagram':''}.get(kind,''),loc='left',pad=18,fontweight='bold')
                fig.savefig(target,dpi=180,facecolor='white')
        finally: plt.close(fig)
    asset={'id':str(plan['id']),'path':str(target),'sha256':digest(target),'sources':sources,'parameters':plan,
           'caption':observed_caption(kind,plan,measured,paths),'proposed_caption':str(plan.get('caption') or ''),'finding_proposal':str(plan.get('why') or ''),
           'required':plan.get('required',True),'renderer_version':RENDERER_VERSION,'script':str(script_snapshot),
           'script_sha256':RENDERER_SHA256,'measured':measured,'verified':True}
    verify_asset(asset); write_json(receipt,asset)
    return asset


def _wrap_cjk(text, width):
    """CJK 文本按显示宽度折行：全角计 2、半角计 1，避免框内溢出。"""
    rows, line, cur = [], '', 0
    for ch in str(text or ''):
        w = 2 if ord(ch) > 0x2E80 else 1
        if cur + w > width * 2 and line:
            rows.append(line)
            line, cur = '', 0
        line += ch
        cur += w
    if line:
        rows.append(line)
    return rows[:3] or ['']
def _atoms(path):
    atoms=[]
    for line in Path(path).read_text().splitlines():
        if line.startswith('ENDMDL'): break
        if line.startswith(('ATOM  ','HETATM')):
            name=line[12:16].strip()
            if name.startswith('H'): continue
            atoms.append({'name':name,'residue':int(line[22:26]),'chain':line[21:22].strip(),
                          'xyz':[float(line[30:38]),float(line[38:46]),float(line[46:54])]})
    return atoms


def observed_caption(kind,plan,measured,paths):
    """Describe only pixels actually rendered; proposed interpretation is separate."""
    source='来源：'+ '、'.join(p.name for p in paths[:3])+'。'
    if kind=='mechanism_diagram':
        return (f"按来源陈述整理 {measured.get('nodes', 0)} 个环节、{measured.get('edges', 0)} 条关系；"
                "布局为示意，位置与箭头方向不代表精确时序或比例，也不代表已证明因果。"+source)
    if kind=='video_frame':
        t=measured['requested_timestamp_seconds'];return f'原视频 {int(t//60):02d}:{t%60:04.1f} 附近的实际画面。画面与字幕内容仍以原视频为准。'+source
    if kind=='pdb_structure':
        selection=f"链 {measured.get('chain') or '全部'}；所选残基编号："+','.join(map(str,measured['residues']))+'。'
        pose='粉色为配体 MODEL 1 重原子；未绘制化学键或氢键。' if measured.get('pose_atoms') else ''
        return '蓝色为蛋白 Cα 轨迹，橙色为所选残基重原子；坐标单位 Å。'+selection+pose+source
    if kind=='csv_line':
        transform='减去各组初值后的 ' if plan.get('subtract_initial') else ''
        return f"原始数据列 {plan['x']} 与{transform}{plan['y']} 的关系；仅展示文件覆盖范围。"+source
    if kind=='convergence':return f"从各 CSV 重算最大相对能量误差。对 {len(measured['points'])} 个实测点作对数拟合，斜率 {measured['log_log_slope']:.4f}；不能据此证明长期稳定性或一般收敛阶。"+source
    if kind=='molecular_diversity':return f"由 {measured['molecule_count']} 个实际候选重算 {measured['pair_count']} 对 Morgan 指纹相似度及 {measured['scaffold_count']} 种 Murcko 骨架；这是集合结构差异，不是药效或跨批次改善证明。"+source
    if kind=='molecule_grid':return '按原始 SMILES 绘制的所选候选二维结构；下方标出原候选编号，不表示已证实结合或抑制活性。'+source
    if kind=='distribution':return f"数据字段 {plan['value_key']} 的分布，共 {measured['count']} 个实际记录；没有绘制跨批次因果比较。"+source
    if kind=='scalar_bar':
        values=measured.get('values') or {}
        shown='，'.join(f'{label}={value:.6g}' for label,value in values.items())
        return f"同一证据记录中的预先指定指标对比：{shown}；柱高按原始数值绘制。"+source
    if kind=='prediction_scatter':
        m=measured
        return (f"逐样本预测与真实值对比，共 {m['samples']} 个样本；R²={m['r2']:.3f}、MAE={m['mae']:.3g} "
                f"按这些实际数值现算（理想线 y=x）。真实值范围 {m['true_min']:.3g}–{m['true_max']:.3g}，"
                f"预测值范围 {m['pred_min']:.3g}–{m['pred_max']:.3g}。"+source)
    if kind=='metric_progress':
        vals=measured.get('values') or {}
        shown=' → '.join(f"{k}={v:.5g}" for k,v in vals.items())
        return f"跨 {measured['rounds']} 轮实测指标变化：{shown}；每点来自对应轮的真实记录。"+source
    if kind=='experiment_timeline':return '蓝色为 Future 状态采样，橙色为后台函数记录。两条轨道使用各自记录的时钟；位置不能直接解释为同步绝对时间。'+source
    if kind=='test_matrix':return '同一组测试的实际状态对照，绿为通过、红为失败；横轴编号对应报告中的用例说明。没有性能测量。'+source
    if kind=='code_excerpt':return f"原始代码第 {measured['start_line']}–{measured['end_line']} 行的原文节选。"+source
    return '原始图像转为可嵌入格式；未改写图像内容。'+source
