"""drafting — presentation layer (split 2026-12-10)."""
from __future__ import annotations
from pathlib import Path
from typing import Any
import json
import re
import time as _time
from datetime import datetime as _datetime
from partner.event_fabric.catalog import EventDefinition
from partner.runtime.action_execution import write_json
from partner.events._llm import call_model, json_object, event_facts
from partner.events._llm import number_fact_table as _number_fact_table
from partner.events._llm import number_consistency_check as _number_consistency_check
from partner.presentation.evidence_digest import (
    append_missing_numbers,
    build_evidence_digest,
    digest_prompt_block,
    missing_facts,
)
from partner.presentation.document import visual_context, localize_prose
from partner.presentation.critic_guard import (  # noqa: F401 - re-exported
    critic_downgrade_rejected as _critic_downgrade_rejected,
    evidence_derived_message as _evidence_derived_message,
    guard_evidence_denial,
    has_execution_evidence as _has_execution_evidence,
)
from partner.presentation.claim_audit import normalize_unsupported_claims as _normalize_unsupported_claims  # noqa: E402,F401
from partner.presentation.outbound_dedupe import (  # noqa: E402,F401 - re-exported
    dedupe_message_tail as _dedupe_message_tail,
    dedupe_outbound as _dedupe_outbound,
)
from .common import (_data_preview, _flatten_json, _markdown_body, _number_fact_inject, _pdf_dod_inject, _report_source_context, _timed_call, _write_timing)

def _learning_material(flow_outputs: dict, budget: int = 12000) -> str:
    """Aggregate genuinely retrieved/read/synthesized content for link-reading
    flows (content_read_reply). Downstream events call this as a fallback so
    reports and messages describe what was actually read instead of guessing."""
    parts = []
    budget = max(2000, int(budget))
    syn = (flow_outputs.get('synthesize') or {}).get('semantic_output') or {}
    findings = syn.get('findings') or []
    if findings:
        parts.append('【核心发现】' + json.dumps(findings, ensure_ascii=False)[:max(800, budget // 2)])
    read = (flow_outputs.get('read') or {}).get('semantic_output') or {}
    cards = read.get('borrowable_cards') or []
    if cards:
        concise = [{'source_title': c.get('source_title'),
                    'core_idea': c.get('core_idea'),
                    'key_method': c.get('key_method'),
                    'model_usage': c.get('model_usage'),
                    'transfer_points': c.get('transfer_points')}
                   for c in cards if isinstance(c, dict)]
        parts.append('【资料要点】' + json.dumps(concise, ensure_ascii=False)[:max(800, budget // 2)])
    retr = (flow_outputs.get('retrieve') or {}).get('semantic_output') or {}
    srcs = retr.get('sources') or []
    if srcs:
        parts.append('【已抓取来源】' + json.dumps(
            [{k: s.get(k) for k in ('url', 'final_url', 'content_type', 'bytes', 'text_chars', 'source_kind')}
             for s in srcs if isinstance(s, dict)], ensure_ascii=False)[:1500])
    return '\n'.join(parts)

def _evidence_content_block(evidence_paths, budget: int = 6000) -> str:
    """(2026-10-27 问题84c-6) Deterministically extract the actual content of
    key business artifacts so the report LLM sees real numbers instead of only
    file paths. JSON -> flattened key/value lines (metric rows kept verbatim);
    CSV -> header + up to 15 data rows; MD/TXT -> trimmed prose; oversized or
    binary files are skipped with a note."""
    import csv
    parts = []
    used = 0

    def _business(path: str) -> bool:
        """execute 的真实业务产物（数值/结论/数据），优先且保量注入：
        draft 必须看到真实数字与分组指标，而不是被 round_plan/prior 等
        机制文件挤掉预算。"""
        name = Path(path).name.lower()
        if any(t in name for t in ('metric', 'result', 'summary', 'predict', '结论', '调研')):
            return True
        return '/execute/' in path.replace('\\', '/')

    paths = [str(x) for x in evidence_paths if isinstance(x, str) and x.strip()]
    # 业务产物排最前：它们才是报告要讲的真数字
    paths.sort(key=lambda x: (0 if _business(x) else 1, len(x)))
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        p = Path(raw)
        if not p.is_file():
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size <= 0 or size > 300_000:
            continue
        name = p.name
        try:
            if p.suffix.lower() == '.json':
                data = json.loads(p.read_text(encoding='utf-8', errors='replace'))
                lines = _flatten_json(data, depth=5, max_items=80 if _business(raw) else 40)
                block = f"[{name}]\n" + '\n'.join(lines)
            elif p.suffix.lower() == '.csv':
                rows = []
                with open(p, encoding='utf-8', errors='replace', newline='') as fh:
                    rd = csv.reader(fh)
                    for i, row in enumerate(rd):
                        if i >= 16:
                            break
                        rows.append(','.join(row))
                block = f"[{name}]（前 {len(rows)} 行）\n" + '\n'.join(rows)
            elif p.suffix.lower() in ('.md', '.txt', '.rst'):
                txt = p.read_text(encoding='utf-8', errors='replace')
                block = f"[{name}]\n" + txt[:2000]
            else:
                continue
        except (OSError, ValueError):
            continue
        piece = block[:3000 if _business(raw) else 2500]
        if used + len(piece) > budget:
            piece = piece[: max(0, budget - used)]
        if not piece:
            break
        parts.append(piece)
        used += len(piece)
        if used >= budget:
            break
    return '\n\n'.join(parts)

def _learning_material_fallback(params: dict) -> str:
    """Empty-safe append of learning material; returns '' when the flow did not
    produce any retrieved content (so other flows are unaffected)."""
    flow_outputs = params.get("flow_outputs") or {}
    has_sources = bool((flow_outputs.get('retrieve') or {}).get('semantic_output')
                       or (flow_outputs.get('read') or {}).get('semantic_output')
                       or (flow_outputs.get('synthesize') or {}).get('semantic_output'))
    if not has_sources:
        return ''
    material = _learning_material(flow_outputs, budget=12000)
    return ('\n\n【已读取资料汇总】\n' + material) if material else ''

def _report_iteration_context(ctx: Any, params: dict[str, Any]) -> str:
    """Assemble the report's iteration-history and active-learning material
    from the SOURCE job's real cycle records (round_evidence_table.json /
    learning_summary.json) and its suspended child flows' learned cards.

    The report job runs in a separate flow, so these records are not in this
    job's own flow_outputs; read them from the source job's durable state.
    Returns an empty string when no source records exist (report falls back
    to the existing evidence-based content)."""
    source_job = str((params.get('intent_contract') or {}).get('source_job_id') or '')
    if not source_job:
        return ''
    cycle_dir = Path(ctx.workspace) / 'state/cycles' / source_job
    chunks = []
    # 1) iteration rounds
    try:
        table = json.loads((cycle_dir / 'round_evidence_table.json').read_text(encoding='utf-8'))
        rounds = table.get('rounds') if isinstance(table, dict) else None
        if isinstance(rounds, list) and rounds:
            rows = []
            for idx, r in enumerate(rounds, 1):
                if not isinstance(r, dict):
                    continue
                rows.append({
                    'round': idx,
                    'hypothesis': str(r.get('hypothesis') or r.get('assumption') or '')[:200],
                    'action': str(r.get('action') or r.get('experiment') or '')[:260],
                    'status': str(r.get('status') or r.get('execution_status') or ''),
                    'evidence': str(r.get('evidence') or r.get('metric') or r.get('result') or '')[:200],
                    'learned': str(r.get('learning') or r.get('insight') or r.get('finding') or '')[:260],
                    'decision': str(r.get('decision') or r.get('reason') or '')[:160],
                })
            if rows:
                chunks.append('【迭代历程】源任务真实轮次记录（round_evidence_table.json），逐轮如实写入报告表格，不得漏轮：\n'
                              + json.dumps(rows, ensure_ascii=False)[:16000])
    except (OSError, ValueError):
        pass
    # 2) active-learning summary
    try:
        ls = json.loads((cycle_dir / 'learning_summary.json').read_text(encoding='utf-8'))
        if isinstance(ls, dict):
            runs = ls.get('runs') if isinstance(ls.get('runs'), list) else []
            urls = [str(u) for u in (ls.get('source_urls') or []) if str(u).strip()]
            chunks.append('【主动学习资料】learning_summary.json：run_count='
                          + str(ls.get('run_count') or 0)
                          + ('，状态=' + str(ls.get('status') or '') if ls.get('status') else '')
                          + '，consumed=' + str(bool(ls.get('consumed')))
                          + '，improved=' + str(bool(ls.get('improved'))))
            if runs:
                chunks.append('各次学习记录：\n' + json.dumps(runs, ensure_ascii=False)[:14000])
            elif urls:
                chunks.append('来源链接：' + '、'.join(urls[:8]))
    except (OSError, ValueError):
        pass
    # 3) suspended child flows' learned cards (active_learning sub-flow)
    try:
        from partner.index.job_repository import init as job_init
        from partner.event_fabric.flows import EventFlowStore
        repo = job_init(ctx.workspace)
        record = repo.get_record(source_job)
        children = (record.get('suspended_flows') or []) if isinstance(record, dict) else []
        store = EventFlowStore(ctx.workspace)
        cards = []
        for child_id in children:
            child = store.load(str(child_id))
            outputs = (child.get('node_outputs') or {}) if isinstance(child, dict) else {}
            for event, node in outputs.items():
                if isinstance(node, dict):
                    for key in ('borrowable_cards', 'cards'):
                        batch = node.get(key)
                        if isinstance(batch, list):
                            for card in batch:
                                if not isinstance(card, dict):
                                    continue
                                idea = str(card.get('core_idea') or card.get('key_idea') or card.get('claim') or '')[:220]
                                method = str(card.get('key_method') or card.get('method') or '')[:220]
                                url = str(card.get('url') or card.get('source_url') or '')
                                if idea or method:
                                    cards.append({'source': url[:160] or '（未记录来源）',
                                                  'idea': idea or method})
                    report = node.get('learning_report')
                    if isinstance(report, str) and report.strip():
                        cards.append({'source': '学习小结', 'idea': report[:600]})
        if cards:
            chunks.append('【子流程学习卡片】主动学习子流程沉淀的资料与核心观点（未加工、可直接引用）：\n'
                          + json.dumps(cards, ensure_ascii=False)[:12000])
    except Exception:
        pass
    return '\n\n'.join(chunks)

def _fallback_learning_line(ctx: Any, outputs: dict) -> str:
    """Fallback-report '做了什么' learning line, sourced from REAL learning
    records (learning_summary.json / learning_after_*.json) instead of guessing
    from uncertainty keywords.  Never claims learning that did not happen."""
    lines: list[str] = []
    try:
        ls = read(folder(ctx) / 'learning_summary.json') or {}
        if isinstance(ls, dict):
            run_count = int(ls.get('run_count') or 0)
            urls = [str(u) for u in (ls.get('source_urls') or []) if str(u).strip()]
            claims = ls.get('claims') or []
            if isinstance(claims, list):
                claims = [str(c) for c in claims if str(c).strip()]
            elif isinstance(claims, str):
                claims = [claims]
            if run_count > 0:
                parts = []
                if urls:
                    parts.append('查阅了 ' + '、'.join(urls[:3]))
                if claims:
                    parts.append('，学习了「' + claims[0][:120] + '」')
                head = '本轮进行了主动学习：' + ''.join(parts) + '。'
                consumed = bool(ls.get('consumed'))
                improved = bool(ls.get('improved'))
                if improved:
                    head += '学习成果已被后续环节采用并形成可验证的改善。'
                elif consumed:
                    head += '学习成果已被后续环节使用；是否形成指标改善由下游验证确认。'
                else:
                    head += '学习成果尚未被后续环节使用，暂不声称已产生改善。'
                lines.append(head)
            else:
                lines.append('本轮未执行主动学习（run_count=0），未形成可验证的改善。')
        else:
            lines.append('本轮未执行主动学习，未形成可验证的改善。')
    except Exception:
        lines = lines or ['本轮未执行主动学习，未形成可验证的改善。']
    return '\n'.join(lines)

def report_draft(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    contract = params.get('intent_contract') or {}
    revision_context = ''
    if contract.get('revision_source') or contract.get('reissue_source'):
        prior = Path(contract.get('revision_source') or contract['reissue_source'])
        if not prior.is_file():
            raise ValueError('report revision requires an existing draft')
        revision_context = ('\n【修订】保留原稿已正确的主张，按反馈修正关联表述；可以重新组织和精简，不必保留旧章节或冗长修订说明。'
            '不要扩写或另造实验。标题保留更正版。证据ID必须采用本轮来源表，禁止沿用与本轮不对应的旧编号。审查意见属于外部反馈，仍须对照来源查证。\n【审查意见】'
            + str(contract.get('review_feedback') or '')[:8000]
            + '\n【原稿】' + prior.read_text(encoding='utf-8')[:30000])
    # 先抽取项目真实证据（业务产物），没产物就显式写"项目未推进"，禁止编。
    evs = [str(x) for x in (params.get("evidence_refs") or (params.get("intent_contract") or {}).get("evidence_refs") or []) if str(x).strip()]
    if not evs:
        # (2026-10-29 阶段0 呈现重构) 新 pdf flow 的证据源由 materialize 节点
        # 提供（含 execute 真实数值产物）；旧 flow 的 evidence_refs 可能为空。
        _m = ((params.get("flow_outputs") or {}).get("materialize", {}).get("semantic_output") or {}).get("sources") or []
        if _m:
            evs = [str(r.get("path")) for r in _m if r.get("path")][:40]
    if not evs:
        # content_read_reply: the genuinely retrieved & synthesized material IS
        # the business substance of this job; do not degrade into 未推进.
        material = _learning_material(params.get("flow_outputs") or {}, budget=8000)
        if material:
            evs = ["已真实读取并提炼以下资料（本项目本轮的业务产物）：\n" + material]
    evs_block = "\n".join(f"- {x}" for x in evs[:20]) if evs else "（无任何业务产物文件）"
    # (2026-10-27 问题84c-6) 只给文件路径时 LLM 看不到数值（84q PDF 通篇
    # "截断处未给出数值"、核心指标全缺失）。这里对关键业务产物做**确定性
    # 内容抽取**并注入：JSON 提关键数值行、CSV 提表头+前若干行、MD 提正文
    # 片段。总量有预算上限，避免撑爆上下文。
    evs_content = _evidence_content_block(evs, budget=4500)
    _decide = ((params.get("flow_outputs") or {}).get("decide", {}).get("semantic_output")) or {}
    _depth = str(_decide.get("depth") or "standard")
    _with_visuals = bool(_decide.get("with_visuals", _depth != "simple"))
    _depth_guide = {
        "simple": "本次是简单交付：报告保持极简，500-1000 汉字，直接给结论和必要依据，不铺章节。",
        "standard": "本次是标准交付：报告 1200-2200 汉字，按内容自然组织章节（无需固定栏目名），含必要表格与关键图。",
        "deep": "本次是深度交付：报告 2000-4000 汉字，完整叙事——开头一段摘要（做了什么/怎么做的/结果/结论），"
                "随后按内容组织章节（方法/结果/关键图/预期对照/局限与下一步），每张图旁要有图注和一两句正文解读，"
                "结论段讲清'为什么'和'边界'。像给人讲清楚一个研究一样写，不是罗列。",
    }[_depth]
    _prompt_draft = (
        "撰写中文图文项目报告 Markdown。读者应只看这份报告就理解研究问题、实际做法、结果和边界。首页先给核心结论，随即放最重要的结果图；以后围绕发现组织图文。\n"
        + _pdf_dod_inject()
        + "【呈现档位（由本轮任务复杂度决定，请按此把握详略；结构仍由内容决定，无固定模板）】"
        + _depth_guide
        + f"（with_visuals={_with_visuals}，为 False 时禁止引用任何图，用文字和表格讲清楚）\n"
        "【硬规则】\n"
        "证据纪律（claims 质量门会逐条核验，先想清楚每条主张的证据再下笔）："
        "只能陈述来源摘录实际支持的事实；算法优劣、数据质量问题若未核验统一样本集合/预处理/预算/随机种子，"
        "只能写成\"在未核验统一口径前为倾向性观察\"，禁止\"明显优于/显著改善/证明/归因于\"这类定性断言；"
        "\"本轮重算/复核/写入工作目录/下载\"这类动作声明，仅当来源摘录中真实出现对应脚本、文件或记录时才写；"
        "没做\"去掉某组后重算\"就不能写\"被该组显著拉高/该组为最大误差组\"；"
        "对截断的摘录不要断言其完整内容；跨 job 产物是否同一评价口径未知就明确写\"待核验\"；"
        "数值比较必须同源（同一 job、同一测试切分），不同源数值只能并列展示不能直接比较；"
        "图只引用【实际图文件】真实存在的图；没有图就纯文字和表格讲清楚。\n"
        "指标口径纪律：实验结果同时含 in-distribution（自身/内部）与 OOD（外部数据集）指标时，"
        "核心结论必须先报模型自身能力（如'内部数据平均误差约 6 岁'），再报外部数据集泛化掉点（如'换到外部数据误差升到 20–70 岁，跨数据集不可用'）；"
        "禁止把跨数据集混合的'整体/ALL'口径数字当作模型精度放在首位；若必须提混合口径，明确标注'这是多个数据集合并后的口径，不代表模型本身精度'。\n"
        "以原始用户问题和最新有效产物为主线，遵循提纲。早期试跑/失败只用于解释方法选择和局限，不机械罗列每轮历史指标。"
        "提纲和图计划只是建议，不是已核实事实。每张必需图必须在相关段落附近单独一行用 [[figure:F01]] 引用，F01替换成实际图ID。禁止把图全放附录或末尾。不要改写资产图题。未生成的图不能列为现有图。"
        "**实际图文件为空时（【实际图文件】为 [] 或空）禁止使用 [[figure:]] 引用、禁止写'见图/配图/下图'——本次没有任何可嵌入的图；此时用文字与表格把结果讲清楚。只有【实际图文件】里真实存在的图 ID 才允许引用。**\n"
        "1) 先写本项目实际问题和最重要发现，紧接关键图，再展开方法和局限。读者不是在看运行日志：正文和表头用中文，禁止哈希、实验长编号以及exit_code/production_effective等内部字段；必要API名称和真正代码节选可保留。把测试状态写成通过/失败、隔离验证与生产生效分开，不能把历史标识解释成当前开关。"
        "引用来源一律用自然语言叙述（如'根据 arXiv 论文《标题》'），正文内直接写清查了什么资料、资料的核心观点；正文禁止出现E编号引用（如[E01]）、禁止文件名清单、禁止任何'证据索引'小节。内部术语必须用户化：转移映射写作学习成果、handoff写作交接记录、准入写作允许范围、consumed写作使用、物理哈希/sha256写作内容指纹。\n"
        "正文小节完全遵循提纲决定的结构（structure_type 与 sections），没有固定模板；唯一标准是把事情讲清楚——读者只看这份报告就能理解问题、实际做法、结果和边界。可以按内容需要自由组织小节与顺序，不必套用固定栏目名。主动学习如果有实质内容（真实查阅的来源与核心观点）并入相应小节说明；如果未执行或未被消费，明确写没有形成可验证改善，禁止只说已生成交接文件。"
        "若来源含 round_evidence_table.json，结果部分必须用表格逐轮列出：假设、实际动作、执行状态、领域证据、获得的认识、停止或继续理由；重复的同类失败可合并但要写次数。"
        "若来源含 learning_summary.json，只能按其中的 run_count、claims、source_urls、consumed、improved 描述主动学习；run_count=0 时明确写‘未执行’，不得写‘已完成主动学习’。"
        "若注入【迭代历程】，必须用表格逐轮列出：轮次、这轮实际做了什么、真实产物/指标、验证结论、获得的认知、停止或继续理由；"
        "不得漏轮，也不得把没有真实产物的一轮写成推进。"
        "若注入【主动学习资料】，必须单独一节写清：查了哪些资料（标题/来源）、每份资料的核心观点与方法、采纳或暂不采纳及理由、"
        "学习结果是否被后续轮次实际使用（consumed/improved 如实写，不能只写已生成交接文件）。"
        "Event 完成只代表编排节点结束；只有 verified=true 且存在领域证据才可写项目取得实质进展。执行失败时报告标题和核心结论应突出具体阻塞，不得只写‘流程完成’。"
        "正文控制在1000至1800汉字加必要表格，图题由系统加入，正文不重复图题。禁止逐项抄 Event 日志；不生成附录章节（含 Event/Flow 执行图与运行摘要附录）。不要夸张标题、名人身份铺陈或流水账。\n"
        "禁止输出任何 LaTeX/数学标记（$$、\\left、\\right、上标下标等），正文一律纯文本 Markdown。"
        "禁止内部文档代号（如 ADR 0112、0112-effect-bearing、Expected Effect 第X版、机制文档文件名），涉及内部机制文档统一写“既有机制文档”。"
        "本报告本身就是本次交付物：禁止写“报告生成/网页投递/即时通讯投递 未在本轮实现、尚未启动、未执行”等自我否定表述；交付状态由投递环节负责，报告只写研究内容。"
        "JSON 数据文件（*.json）禁止整段原文节选；需要引用时用一句话概括其内容（如'第1轮基线快照：冻结的初始状态与假设'）。"
        "只有直接支撑核心结论的源代码（*.py）才可节选（如核心算法关键判断），且附一句简短说明；工具类、校验类、哈希计算、路径处理类代码一律禁止节选。"
        "2) 若【业务证据文件】为空，报告必须以 # 项目未推进 为标题，主体 200 字内说明："
        "本项目迭代 N 轮未产生任何可核验的业务文件，未推进、未决策、未达成任何结果。"
        "禁止虚构产物、虚构数字、虚构结论。\n"
        "3) 若有证据文件，按真实事实组织叙事，回答问题/过程/证据/真实结果/局限/下一步，"
        "每项重要主张紧邻 evidence_ref。外部审查/背景材料不是本轮的新实验；items_preview 只是带总数量标注的样本，不得当作完整数据。\n"
        "监督者要求改正不等于原方案文件已经改正；若本报告采用纠正意见，写成本报告的修正，不声称原方案已删除错误，除非最新原文件确实如此。"
        "未逐项核验候选集合、配体制备、受体、搜索预算和随机种子的一致性，不得声称唯一差异或因果提升；软件 CLI 缺失不等于其 Python API 不可用。"
        "不要自行引入通用命中阈值；几何近邻不能称为氢键、亲和力或抑制活性。\n"
        "【原始目标】" + str((params.get('intent_contract') or {}).get('original_request') or params.get('request') or '')[:2500]
        + "\n【实际图文件】" + json.dumps(visual_context(params.get('flow_outputs') or {}), ensure_ascii=False)
        + ("\n这是已交付报告的更正版，标题标注更正版，按审查资料纠正错误。" if (params.get('intent_contract') or {}).get('supersedes_report') else '')
        + "\n【提纲】" + json.dumps((params.get('flow_outputs') or {}).get('outline', {}).get('semantic_output', {}), ensure_ascii=False)
        + "\n"
        f"【业务证据文件】\n{evs_block}\n"
        "【业务证据内容】（下面是关键业务产物文件的实际内容摘录，数值必须取自这里，"
        "禁止说'截断处未给出数值'；未覆盖的文件仍以路径为准）\n" + (evs_content or "（无）") + "\n"
        "【真实来源内容】\n" + _report_source_context((params.get("flow_outputs") or {}).get("sources", {}), budget=10000)
        + _learning_material_fallback(params)
        + _report_iteration_context(ctx, params)
        + revision_context
        + "\n只写有来源支撑的阶段结论，不把计算候选说成已经证实有效的药物。"
    )
    try:
        raw, usage, _draft_timing = _timed_call(ctx, "report_draft", _prompt_draft, "report_draft")
    except Exception as _draft_exc:  # noqa: BLE001
        # B3（2026-10-31）：draft LLM 超时/失败不再让 PDF 必达断链（A2 三条件）。
        # 用已确定性抽取的业务证据内容直出草稿文本，保证 PDF 可生成、可投递；
        # 卡点根因仍写入 timing.jsonl（root_cause=draft_fallback_after_failure）。
        # 2026-10-31 A6 实机触发补丁：降级块必须同步定义 usage/_draft_timing，
        # 否则下方 return 评估 token_usage 时抛 UnboundLocalError，草稿虽已写盘
        # 但节点输出丢失、finalize/render 连锁拿不到内容（render: draft missing）。
        _draft_timing = {"node": "report_draft", "purpose": "report_draft",
                         "ok": False, "elapsed_s": -1,
                         "root_cause": "draft_fallback_after_failure",
                         "error": str(_draft_exc)[:200]}
        _write_timing(ctx, _draft_timing)
        usage = {}
        raw = ("# 项目进展报告（草稿降级版）\n\n"
               "> 生成说明：本次 LLM 草稿生成超时（根因已记入 timing.jsonl），"
               "以下内容由本轮确定性业务证据直接拼装，数字与文件均来自实际产物。\n\n"
               "## 本轮业务证据\n\n" + (evs_block or "（无业务产物）") + "\n\n"
               "## 关键内容摘录\n\n" + (evs_content or "（无）"))
    working = Path(str(getattr(ctx, "working_dir", "") or getattr(ctx, "project_dir", "") or "."))
    raw = _markdown_body(raw)
    raw = re.sub(r'\$\$.+?\$\$', '', raw, flags=re.DOTALL)
    raw = re.sub(r'\$+', '', raw)
    raw = re.sub(r'\\(?:left|right|[a-zA-Z]{1,12})', '', raw)
    # Hard post-filters so the delivered report stays user-readable even when
    # the model drifts: no evidence-id index, no machine-path code excerpts,
    # no internal jargon.
    # The report is itself the delivered artifact; never claim delivery is missing.
    raw = re.sub(r'[^。；\n]*?(?:报告生成|即时通讯投递|网页投递|PDF\s*报告)[^。；\n]*?(?:未在本轮实现|尚未启动|未实现|未启动)[^。；\n]*[。；]?',
                 '本报告即为本次交付物，已在网页工作台展示。', raw)
    raw = re.sub(r'(?i)^\s*#+\s*证据索引.*?(?=^#|\Z)', '', raw, flags=re.S)
    raw = re.sub(r'\[E\d+\]', '', raw)
    raw = re.sub(r'(?i)^\s*#+\s*(?:实际代码节选|代码节选).*?(?=^#|\Z)', '', raw, flags=re.S)
    raw = re.sub(r'(?m)^```(?:python|bash|sh|json)?$', '', raw)
    for src, dst in (('转移映射','学习成果'), ('handoff','交接记录'), ('Handoff','交接记录'),
                     ('HANDOFF','交接记录'), ('准入','允许范围'), ('consumed','使用'),
                     ('consume','使用'), ('机制性空转','无效重复'), ('空转','无效重复'),
                     ('物理哈希','内容指纹'), ('sha256','内容指纹'), ('SHA256','内容指纹'),
                     ('证据链','项目记录'), ('benchmark','基准测试'), ('Benchmark','基准测试')):
        raw = re.sub(src, dst, raw, flags=re.I)
    raw = localize_prose(raw,params.get("flow_outputs") or {})
    working.mkdir(parents=True, exist_ok=True)
    # (2026-10-25 问题83c) 标题与文件名直接来自提纲的真实 title（"直接点出
    # 对象和结论"），不再统一叫"项目进展报告"。清洗掉文件系统非法字符并限长。
    outline = ((params.get('flow_outputs') or {}).get('outline', {}).get('semantic_output') or {})
    outline_title = str(outline.get('title') or '') if isinstance(outline, dict) else ''
    title = str(params.get("chinese_filename") or outline_title or "项目进展报告").removesuffix(".md")
    safe_title = re.sub(r'[<>:"/\\|?*\u0000-\u001f]', '', title).strip().strip('.')
    if not safe_title:
        safe_title = '项目进展报告'
    safe_title = safe_title[:60]
    if (params.get('intent_contract') or {}).get('supersedes_report'):
        safe_title += '_更正版'
    # Force the document H1 to the chosen title so the rendered PDF page header
    # and book title match the deliverable name (user-visible consistency).
    if safe_title:
        raw = re.sub(r'^#\s+.*$', f'# {safe_title}', raw, count=1, flags=re.M)
    path = working / f"{safe_title}.md"
    path.write_text(raw.strip() + "\n", encoding="utf-8")
    return {"ok": True, "status": "completed", "path": str(path), "files": [str(path)],
            "content": raw, "summary": "领域化中文报告草稿已形成", "token_usage": usage,
            "timing": _draft_timing}

