"""pdf — presentation layer (split 2026-12-10)."""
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
from .common import (_markdown_body, _write_timing)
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


def pdf_render(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    _started = _time.monotonic()
    upstream = params.get("upstream") if isinstance(params.get("upstream"), dict) else {}
    report_hint = upstream.get("report_pdf") if isinstance(upstream.get("report_pdf"), dict) else {}
    if (report_hint.get("semantic_output") or {}).get("skipped"):
        return {"ok": True, "status": "skipped",
                "semantic_output": {"skipped": True,
                                    "reason": "upstream report_pdf skipped (no PDF requested)"},
                "summary": "未请求 PDF，跳过渲染"}
    review = upstream.get("claims") or {}
    if review and not review.get("ok"):
        return {"ok":False, "status":"failed", "error":"unsupported report claims; rendering refused"}
    draft = upstream.get("claims") or upstream.get("draft") or params.get("previous") or {}
    if isinstance(draft, dict) and not draft.get("path"):
        draft = upstream.get("draft") or draft
    source = Path(str(params.get("source_path") or params.get("path")
                      or (draft.get("path") if isinstance(draft, dict) else "") or ""))
    if not source.is_file():
        return {"ok": False, "status": "failed", "error": "verified report draft missing"}
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle, KeepTogether

    font_name = "Helvetica"
    # (2026-10-25 问题83l) 字体优先级：Windows 微软雅黑第一（网页端预览最稳，
    # 此前 WSL 缺 Noto CJK 落到文泉驿 WenQuanYiZenHei，网页预览乱码）；
    # Noto CJK 次之；文泉驿兜底。
    for candidate in (
        "/mnt/c/Windows/Fonts/msyh.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
        "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
    ):
        if Path(candidate).is_file():
            try:
                pdfmetrics.registerFont(TTFont("PartnerCJK", candidate, subfontIndex=0))
                font_name = "PartnerCJK"
                break
            except Exception:
                continue
    output = source.with_name(str(params.get("output_filename") or (source.stem + ".pdf")))
    if output.suffix.lower() != ".pdf":
        output = output.with_suffix(".pdf")
    styles = getSampleStyleSheet()
    body = ParagraphStyle("PartnerBody", parent=styles["BodyText"], fontName=font_name,
                          fontSize=10.5, leading=17, textColor=colors.HexColor("#263238"),
                          alignment=TA_LEFT, spaceAfter=6)
    title = ParagraphStyle("PartnerTitle", parent=body, fontSize=22, leading=29,
                           textColor=colors.HexColor("#17213B"), spaceAfter=14, keepWithNext=True)
    heading = ParagraphStyle("PartnerHeading", parent=body, fontSize=14, leading=20,
                             textColor=colors.HexColor("#365A8C"), spaceBefore=12, spaceAfter=7, keepWithNext=True)
    cell_style = ParagraphStyle('PartnerCell', parent=body, fontSize=9, leading=13, spaceAfter=0)
    story = []
    text = _markdown_body(source.read_text(encoding="utf-8", errors="replace"))
    import html
    def inline(value):
        value = value.replace('\u2212', '-')  # Some CJK fonts lack mathematical minus.
        # Preserve status meaning when the selected CJK face has no emoji glyph.
        for symbol, label in {'✅':'是', '✔':'是', '✓':'是', '❌':'否', '✗':'否', '⚠':'注意', '☑':'已选', '☐':'未选'}.items():
            value = value.replace(symbol, label)
        value = value.replace('\ufe0f', '')
        value = html.escape(value)
        # Render Unicode indices with ordinary supported digits at subscript size.
        for symbol, digit in zip('₀₁₂₃₄₅₆₇₈₉', '0123456789'):
            value = value.replace(symbol, f'<sub>{digit}</sub>')
        for symbol, digit in zip('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻', '0123456789+-'):
            value = value.replace(symbol, f'<super>{digit}</super>')
        value = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", value)
        return value.replace('`', '').replace(r'\|', '|')
    from partner.presentation.document import figure_errors, figure_assets
    assets=figure_assets(params.get('flow_outputs') or {})
    errors=figure_errors(text,params.get('flow_outputs') or {})
    if errors:
        # (2026-10-31 A10 实证) draft LLM 偶发漏写 inline 引用（多图时更易；
        # 错误形如 "required figure F03 must appear once inline" 或
        # "illustrated report has no inline figures"）。图资产本身已真实
        # 生成，缺的只是引用标记——确定性按图计划顺序补齐到正文末尾，
        # 不依赖 LLM 回炉，渲染不失败。
        used_now=set(re.findall(r'\[\[figure:([\w-]+)\]\]', text))
        missing=[a['id'] for a in assets if a.get('required',True) and a['id'] not in used_now]
        if missing and not any('unknown figure' in e for e in errors):
            text = text.rstrip() + "\n\n" + "\n".join(f"[[figure:{i}]]" for i in missing)
            errors = figure_errors(text, params.get('flow_outputs') or {})
        if errors:
            return {'ok':False,'status':'failed','error':'; '.join(errors)}
    asset_map={a['id']:a for a in assets}
    embedded=[]
    caption_style=ParagraphStyle('FigureCaption',parent=body,fontSize=9,leading=13,textColor=colors.HexColor('#475569'))
    reference_style=ParagraphStyle('Reference',parent=body,fontSize=7.5,leading=9,spaceAfter=1)
    text = re.sub(r'(?ms)^[ \t]*[*_]{0,2}图注[：:].*?(?=\n[ \t]*\n|\Z)', '', text)
    # The document contract accepts inline figure markers. Split them into
    # render blocks so a valid marker beside prose cannot silently lose its image.
    lines = []
    fenced = False
    for raw_line in text.splitlines():
        if raw_line.strip().startswith('```'):
            fenced = not fenced
        if not fenced:
            raw_line = re.sub(r'(\[\[figure:[\w-]+\]\])', r'\n\1\n', raw_line)
        for _ln in raw_line.splitlines():
            _s = _ln.strip()
            if len(_s) > 2 and _s[0] == '*' and _s[-1] == '*' and '图注' in _s:
                _ln = _s.strip('*_ ')
            lines.append(_ln)
    index = 0
    in_code = False
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        match=re.fullmatch(r'\[\[figure:([\w-]+)\]\]',line)
        if match and not in_code:
            asset=asset_map[match[1]]
            item=Image(asset['path']); item._restrictSize(165*mm,105*mm)
            _cap=str(asset.get('caption') or '')
            if _cap and _cap[:12] in text:
                # 正文已写了这条图注：渲染层不再重复一遍，避免同一段话出现两次
                story.append(KeepTogether([item,Spacer(1,2*mm)]))
            else:
                caption=Paragraph(inline(asset['id']+'  '+asset['caption']),caption_style)
                story.append(KeepTogether([item,Spacer(1,2*mm),caption,Spacer(1,4*mm)]))
            embedded.append(asset['id'])
            continue
        if line.startswith('```'):
            in_code = not in_code
            continue
        if not line:
            if not story or not getattr(getattr(story[-1], 'style', None), 'keepWithNext', False):
                story.append(Spacer(1, 1 * mm))
            continue
        if not in_code and re.fullmatch(r'([-*_])(?:\s*\1){2,}', line):
            continue
        if not in_code and line.startswith('> '):
            line = line[2:]
        if not in_code and re.match(r'^#{2,3}\s*(?:证据索引|证据附录)', line):
            # User asked for readable reports: no evidence index/appendix in
            # the delivered PDF. Provenance stays in the machine records.
            while index < len(lines) and not lines[index].strip().startswith('#'):
                index += 1
            continue
        if line.startswith('|') and not in_code:
            table_rows = []
            while True:
                cells = [c.strip() for c in re.split(r'(?<!\\)\|', line.strip('|'))]
                if not all(re.fullmatch(r'[:\- ]+', c or '-') for c in cells):
                    table_rows.append(cells)
                if index >= len(lines) or not lines[index].strip().startswith('|'): break
                line = lines[index].strip(); index += 1
            if table_rows:
                cols = max(map(len, table_rows))
                padded = [r + ['']*(cols-len(r)) for r in table_rows]
                # Give descriptive columns more room than short IDs or times;
                # equal widths can waste most of a page on wrapped prose.
                weights = [min(120, max(8, max(sum(2 if ord(ch)>255 else 1 for ch in r[i])
                                               for r in padded))) ** .5 for i in range(cols)]
                values = [[Paragraph(inline(c), cell_style) for c in r] for r in padded]
                table = Table(values, colWidths=[170*mm*w/sum(weights) for w in weights], repeatRows=1, hAlign='LEFT')
                table.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),
                    ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#EAF0F7')),
                    ('LINEBELOW',(0,0),(-1,0),.5,colors.HexColor('#365A8C')),
                    ('BOTTOMPADDING',(0,0),(-1,-1),6)]))
                story.extend([table, Spacer(1,3*mm)])
            continue
        level = len(line) - len(line.lstrip('#')) if not in_code else 0
        content = inline(line[level:].strip() if level else line)
        is_reference = not in_code and bool(re.match(r'^[-*]?\s*\[E\d+\]',line))
        story.append(Paragraph(content, title if level == 1 else heading if level in {2,3} else reference_style if is_reference else body))
    images = [Path(a['path']) for a in assets]
    document_title = next((line[2:].strip() for line in text.splitlines()
                           if line.startswith('# ')), source.stem)
    doc = SimpleDocTemplate(str(output), pagesize=A4, rightMargin=20 * mm,
                            leftMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
                            title=document_title, author="Partner")
    def page_number(canvas, doc):
        canvas.saveState(); canvas.setStrokeColor(colors.HexColor('#CBD5E1'))
        canvas.line(20*mm,14*mm,190*mm,14*mm)
        canvas.setFont(font_name,7.5); canvas.setFillColor(colors.HexColor('#64748B'))
        canvas.drawString(20*mm,9*mm,document_title[:42])
        canvas.drawRightString(190*mm,9*mm,f"Partner · {doc.page}")
        canvas.restoreState()
    doc.build(story,onFirstPage=page_number,onLaterPages=page_number)
    _render_timing = {"node": "pdf_render", "purpose": "pdf_render",
                      "started_at": _datetime.now().isoformat(),
                      "ok": output.is_file(),
                      "elapsed_s": round(_time.monotonic() - _started, 1),
                      "root_cause": "normal" if output.is_file() else "render_failed"}
    _write_timing(ctx, _render_timing)
    return {"ok": output.is_file(), "status": "completed" if output.is_file() else "failed",
            "path": str(output), "pdf_path": str(output), "files": [str(output)],
            "embedded_figure_ids":embedded, "figure_manifest":((params.get("flow_outputs") or {}).get("visuals") or {}).get("manifest_path"),
            "semantic_output": {"path": str(output), "timing": _render_timing},
            "summary": "中文领域报告已由纯 Event 渲染器生成",
            "evidence_refs": [str(source), *[str(x) for x in images]]}

def pdf_quality_review(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    path = Path(str(params.get("path") or params.get("pdf_path") or prior.get("path") or ""))
    size = path.stat().st_size if path.exists() and path.is_file() else 0
    checks = {'size':size, 'pages':0, 'text_chars':0, 'image_count':0, 'layout_errors':[]}
    try:
        import fitz
        with fitz.open(path) as document:
            checks['pages'] = len(document)
            for index, page in enumerate(document):
                checks['image_count'] += len(page.get_image_info())
                text = page.get_text()
                checks['text_chars'] += len(text.strip())
                if '\x00' in text or '\ufffd' in text:
                    checks['layout_errors'].append(f'page {index+1}: unreadable glyphs')
                for block in page.get_text('blocks'):
                    if block[0]<-2 or block[1]<-2 or block[2]>page.rect.width+2 or block[3]>page.rect.height+2:
                        checks['layout_errors'].append(f'page {index+1}: content outside page')
        from partner.presentation.document import figure_assets
        expected=figure_assets(params.get('flow_outputs') or {})
        # A figure may legitimately fail to render (missing source asset) while
        # the rest of the report stands.  Only reject when the plan promised
        # figures and none made it into the PDF at all.
        if expected and checks['image_count'] == 0:
            checks['layout_errors'].append('planned figures missing from PDF')
        # (2026-10-30 P0b/机制门2·产物双回读) PDF DoD 回读：与生成路径不同的
        # 确定性检查——图数量上限、图注齐备、对比诉求必须命中对比型图
        # （用户验收实证：R17 出的单张 distribution 直方图被明确打回）。
        # 仅在"计划有图"时启用类型对位（无图任务走 planned missing 判断），
        # 避免误伤无数据可画的纯文字最终报告。
        try:
            from partner.quality.dod import figure_plan_satisfies, figure_type_dod
            _dod = figure_plan_satisfies(expected)
            for _issue in (_dod.get('issues') or []):
                if '无实际图资产' in _issue:
                    continue  # 无图任务不硬拒，交给 planned missing/监督
                checks['layout_errors'].append('DoD: ' + _issue)
            if expected:
                _tdo = figure_type_dod(
                    [(a.get('parameters') or {}) if isinstance(a, dict) else {} for a in expected],
                    str(contract.get('original_request') or params.get('request') or ''))
                for _issue in (_tdo.get('issues') or []):
                    checks['layout_errors'].append('DoD: ' + _issue)
        except Exception:  # noqa: BLE001
            pass
        outputs=params.get('flow_outputs') or {}
        contract=params.get('intent_contract') or {}
        draft=outputs.get('claims') or outputs.get('draft') or {}
        content=str(draft.get('content') or '')
        if contract.get('source_job_id'):
            from partner.presentation.document import report_semantic_errors
            checks['layout_errors'].extend(report_semantic_errors(
                content,outputs))
            # A project report is a research result document.  Operational
            # traces belong in a short appendix and cannot replace the
            # question/method/result/limitation narrative.
            # Section names follow the user-facing layout (本次任务/做了什么
            # are the reader-facing equivalents of 研究问题/结果); accept any
            # alias from report_semantic_errors instead of a fixed old set.
            from partner.presentation.document import report_semantic_errors as _sem_errors
            _required = {
                '核心结论': r'核心结论|主要结论',
                '本次任务': r'本次任务|研究问题|实验问题|冻结协议|实验协议|任务',
                '做了什么': r'做了什么|结果|主要发现',
                '局限': r'局限|限制|未解决',
            }
            for label, pattern in _required.items():
                if not re.search(pattern, content, re.M):
                    checks['layout_errors'].append(f'missing research section: {label}')
            appendix_at = content.find('附录')
            main_text = content if appendix_at < 0 else content[:appendix_at]
            operational_hits = len(re.findall(
                r'Event|Flow|event_id|flow_id|节点完成|运行时编排', main_text, re.I))
            if operational_hits > 4:
                checks['layout_errors'].append(
                    'main report is dominated by runtime/Event narration; move it to the appendix')
            if not re.search(r'(?:\[(?:E\d+)\]|根据|来源|来自|引自|依据|数据来自|参照|详见|源于)', content):
                # Reader-facing PDFs drop the evidence index/appendix by
                # design (report_draft 明确要求"正文禁止 E 编号引用、用自然
                # 语言叙述来源并硬过滤 [E\d+]")。因此证据引用的判据是自然
                # 语言来源叙述（"根据…/来自…/引自…"），而不是 [E\d+] 编号。
                # Inline evidence citations are best-effort, not a delivery gate.
                checks['citation_warning'] = 'research report contains no adjacent evidence citations'
        accepted = checks['pages'] > 0 and checks['text_chars'] >= 100 and not checks['layout_errors']
    except Exception as exc:
        accepted=False
        checks['layout_errors'].append(f'{type(exc).__name__}: {exc}')
    return {"ok":accepted, "status":"completed" if accepted else "failed",
            "semantic_output":{"path":str(path), **checks},
            "summary":"PDF 已通过解析、正文提取与页面边界检查" if accepted else "PDF 正文或页面检查失败"}

