"""reports — presentation layer (split 2026-12-10)."""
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
from .drafting import (_learning_material_fallback)

def report_outline(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    raw, usage = call_model(ctx, purpose="report_outline", prompt=(
        "为中文 PDF 设计报告结构。像人做文档总结一样：先看清这次实际做了什么、有什么真实材料，再决定怎么组织才讲得清楚——没有固定模板，结构由内容决定。\n"
        "第一步：判断这是什么类型的交付（项目调研/科研分析/修复变更/问答说明/自进化审计…）。\n"
        "第二步：据此选择最合适的结构。示例（可自由变化，不必照抄）：\n"
        "  - 项目调研类：项目定位与目标 → 技术路线/核心管线 → 亮点与数据支撑 → 与我们的关系/可借鉴点 → 局限\n"
        "  - 科研分析类：研究问题 → 方法与冻结协议 → 结果与关键图 → 证据强度与局限 → 下一步\n"
        "  - 修复变更类：问题现象 → 根因 → 改动内容 → 验证结果 → 影响范围\n"
        "  - 问答说明类：直接回答 → 关键依据 → 需要注意的点\n"
        "第三步：为每个章节写一句话说明它要讲清什么，并标出需要什么图（只有真实存在或真实生成的图才能列）。\n"
        "标题必须直接点出对象和结论（如‘tom 项目管线调研与可借鉴点’‘IL33 窗口敏感性分析结果’），禁止‘项目证据报告’‘运行报告’等通用标题。"
        "不要把 Event 数、文件字节、置信度、哈希当结果。这是简短提纲：4–7节、每节一句话，总体不超过1200汉字。"
        "只输出 JSON：{\"title\":\"\",\"structure_type\":\"调研/科研/修复/问答/其他\",\"structure_reason\":\"为什么这样组织（一句话）\",\"sections\":[{\"title\":\"\",\"purpose\":\"本节要讲清什么\"}],\"visuals\":[],\"claims_to_verify\":[]}。\n"
        + "原始目标=" + str((params.get('intent_contract') or {}).get('original_request') or params.get('request') or '')[:2500]
        + "\n来源=" + _report_source_context((params.get('flow_outputs') or {}).get('sources', {}), budget=12000)
        + _learning_material_fallback(params)
    ))
    value = json_object(raw)
    return {"ok": True, "status": "completed", "semantic_output": value,
            "summary": str(value.get("title") or "报告结构已形成"), "token_usage": usage}

def report_decide(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """呈现档位决策（机制而非强制模板）。

    - force / milestone / final + 有证据 → 必须生成 PDF，并请 LLM 判一个
      呈现档位（depth=simple|standard|deep；simple 不画图、消息简短；
      deep 完整章节+图+解读）。
    - 其余 → 不生成 PDF，只发消息（档位 standard，消息简述）。
    LLM 只做"选档位"这一个轻决策，不产出内容；判据是任务本身的复杂度
    （输入规模、证据数、是否有图数据），简单任务自然落在 simple。
    """
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    kind = str(params.get("notification_kind") or contract.get("notification_kind") or "routine")
    evidence = list(params.get("evidence_refs") or contract.get("evidence_refs") or [])
    force = bool(params.get("force") or contract.get("force"))
    needed = bool(force or kind in {"milestone", "final"}) and bool(evidence)
    if not needed:
        return {"ok": True, "status": "completed",
                "semantic_output": {"generate": False, "depth": "standard",
                                    "with_visuals": False, "message_style": "brief",
                                    "reason": "非里程碑或缺少证据，仅发消息"},
                "summary": "本轮无需生成 PDF，仅发消息"}
    _req = str(contract.get("original_request") or params.get("request") or "")[:1200]
    _n_ev = len(evidence)
    _has_chart_data = "csv" in str(contract.get("evidence_refs") or "").lower() \
        or "predictions" in _req.lower() or "指标" in _req or "对比" in _req
    raw, usage = call_model(ctx, purpose="report_decide", prompt=(
        "为本次交付选择呈现档位。只输出一个 JSON 决策，不要写内容。\n"
        "档位含义（按任务实际复杂度自选，不是模板，任务简单就该选 simple）：\n"
        "  simple   → 一两段话就能讲完的结果（如简单问答/小修复），PDF 极简，无需图。\n"
        "  standard → 中等分析/实验，需要章节正文+1张关键图或表格讲清楚。\n"
        "  deep     → 科研分析/多轮迭代/对比研究，需要完整叙事：摘要段+方法/结果章节+"
        "多张有信息量的图+图注解读+局限与下一步。\n"
        "判断依据：原始任务的复杂度、证据数量、是否存在可画图的数据（预测CSV/指标/对比）。\n"
        "输出JSON：{\"depth\":\"simple|standard|deep\",\"with_visuals\":true|false,"
        "\"message_style\":\"brief|narrative|structured\",\"reason\":\"一句话理由\"}\n"
        "原始任务=" + _req + f"\n证据文件数={_n_ev} 存在图数据线索={_has_chart_data}"
    ))
    value = json_object(raw)
    depth = str(value.get("depth") or "standard")
    if depth not in {"simple", "standard", "deep"}:
        depth = "standard"
    return {"ok": True, "status": "completed",
            "semantic_output": {"generate": True, "depth": depth,
                                "with_visuals": bool(value.get("with_visuals", depth != "simple")),
                                "message_style": str(value.get("message_style") or
                                                     ("brief" if depth == "simple" else "narrative")),
                                "reason": str(value.get("reason") or "")[:200]},
            "summary": f"生成 {depth} 档 PDF", "token_usage": usage}

def report_materialize(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """确定性材料汇总（0 LLM）：收集并核验报告证据源 + 生成运行/结果总结产物。

    合并原 sources 收集与 summaries 两个节点：两者都是确定性代码，无 LLM
    调用。档位（depth/with_visuals）从 decide 输出透传，供 draft 使用。
    """
    depth = (((params.get("flow_outputs") or {}).get("decide", {}).get("semantic_output") or {})
             .get("depth") or "standard")
    with_visuals = (((params.get("flow_outputs") or {}).get("decide", {}).get("semantic_output") or {})
                    .get("with_visuals", depth != "simple"))
    src = report_sources_collect(ctx, params)
    summary_files = []
    try:
        run = run_summary_collect(ctx, params)
        if isinstance(run, dict) and run.get("ok"):
            summary_files = list(run.get("files") or [])
    except Exception:
        summary_files = []
    sources = ((src.get("semantic_output") or {}) if isinstance(src, dict) else {}).get("sources", [])
    return {"ok": True, "status": "completed",
            "semantic_output": {"sources": sources, "depth": depth,
                                "with_visuals": with_visuals, "summary_files": summary_files},
            "files": summary_files,
            "summary": str(src.get("summary") or f"已汇总 {len(sources)} 个证据源")}

def report_finalize(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """收尾（LLM 1 次）：质量自检 + 消息文案 + 挑消息图。

    输入：呈现档位 + 报告草稿全文 + 真实图清单。一次调用完成三件事，
    替代原 quality / compose / message_critic 三次 LLM：
    - 质量自检：核心结论/关键章节是否齐、with_visuals 时图是否被引用；
      只记录 issues，不阻断渲染（草稿已有硬过滤兜底）。
    - 消息文案：按档位生成人话消息（deep=结构化分段、standard=段落、
      simple=一句话），带图消息时附一句图解读。
    - 消息图：从真实图清单挑 1-2 张信息量最大的（deep/standard 档）。
    """
    outputs = params.get("flow_outputs") or {}
    decide = (outputs.get("decide") or {}).get("semantic_output") or {}
    depth = str(decide.get("depth") or "standard")
    with_visuals = bool(decide.get("with_visuals", depth != "simple"))
    draft = outputs.get("draft") or {}
    content = str(draft.get("content") or "")
    draft_path = str(draft.get("path") or "")
    # 真实图清单（visuals 节点产出的 figure_manifest images）
    figure_rows = []
    visuals_out = outputs.get("visuals") or {}
    manifest = (visuals_out.get("semantic_output") or {}).get("images") or []
    for item in manifest:
        if isinstance(item, dict) and item.get("path"):
            figure_rows.append({"path": item["path"], "id": item.get("id") or "",
                                "caption": item.get("caption") or ""})
    ev_count = len(((outputs.get("materialize") or {}).get("semantic_output") or {}).get("sources") or [])
    _req = str((params.get("intent_contract") or {}).get("original_request") or params.get("request") or "")[:1200]
    _quality_hint = ""
    if with_visuals and figure_rows and not re.search(r'\[\[figure:[\w-]+\]\]', content):
        _quality_hint = "\n注意：图已生成但正文未引用任何 [[figure:ID]]，请在消息中提示用户图见 PDF 内对应位置。"
    # A1（2026-10-31）：收尾消息的数字同样绑定数字事实表——草稿可能由 LLM
    # 自由发挥数字，收尾消息必须以事实表为准，命中表外数字即回炉。
    _fact_block, _fact_table = _number_fact_inject(ctx, params)
    # (2026-11-01 A15C 实证) md 确定性重建必须放在 LLM 调用之前：finalize 的
    # 收尾消息 LLM 在本轮实测连续超时重试（530s/398s），重建若在 LLM 之后会随
    # 超时一并跳过，PDF 正文仍错位。检测 draft md 中组名：凡不在事实表
    # group_labels → 用确定性数据正文重建 md 写回（render 消费重写后文件），
    # LLM 超时也不影响 PDF 正文安全。留痕经 _md_rebuild_note 并入 issues。
    _md_rebuild_note = ""
    _md_bad: list[str] = []
    if _fact_table.get("numbers") and draft_path and content:
        try:
            _legal = set(_fact_table.get("group_labels") or [])
            _md_groups = re.findall(r'(?<!\d)((?:1[1-9]|[2-9]\d)(?:-(?:1[1-9]|[2-9]\d)|\+))(?!\d)', content)
            _md_bad = [g for g in _md_groups if g not in _legal]
        except Exception:  # noqa: BLE001 —— 组名检测失败不阻断
            _md_bad = []
    if _md_bad and draft_path:
        try:
            _evs = [str(r.get("path")) for r in (((outputs.get("materialize") or {}).get("semantic_output") or {}).get("sources") or []) if r.get("path")]
            _gm = next((p for p in _evs if "grouped_metrics" in str(p) and str(p).endswith(".json")), None)
            if _gm is None:
                _ws2 = getattr(ctx, "workspace", None)
                if _ws2:
                    import glob as _gl
                    _pr = None
                    for _req in [str((params.get("intent_contract") or {}).get("original_request") or params.get("request") or "")]:
                        _m2 = re.search(r'(/mnt/e/work/projects/[A-Za-z0-9_\-.]+)', _req)
                        if _m2:
                            _pr = _m2.group(1)
                            break
                    if _pr:
                        _cand = sorted(_gl.glob(_pr + "/grouped_metrics*.json"))
                        if _cand:
                            _gm = _cand[0]
            _rows: list[dict] = []
            if _gm:
                try:
                    with open(_gm, encoding="utf-8") as _fh:
                        _gdata = json.load(_fh)
                    if isinstance(_gdata, list):
                        _rows = [g for g in _gdata if isinstance(g, dict)]
                except (OSError, ValueError, TypeError):
                    _rows = []
            _det_lines = ["# 项目进展报告（确定性数据版）\n",
                          "> 生成说明：草稿 LLM 文本含事实表外组名（" + "、".join(_md_bad[:6]) + "），"
                          "为保证数字与组名一致，本版正文由业务证据文件确定性拼装。\n",
                          "\n## 核心结论\n"]
            if _rows:
                _det_lines.append("分组误差统计（来源 grouped_metrics.json，确定性读取）：\n")
                _det_lines.append("| 年龄段 | 数据类型 | 样本量 | bias | MAE |")
                _det_lines.append("|---|---|---|---|---|")
                for _r in _rows:
                    try:
                        _bias = float(_r.get("bias") or 0)
                        _mae = float(_r.get("mae") or 0)
                    except (TypeError, ValueError):
                        _bias = 0.0
                        _mae = 0.0
                    _det_lines.append("| %s | %s | %s | %.2f | %.2f |" % (
                        str(_r.get("age_group") or ""), str(_r.get("source_type") or ""),
                        str(_r.get("sample_count") or ""), _bias, _mae))
            else:
                for _f in _fact_table.get("facts") or []:
                    _det_lines.append("- %s = %s" % (_f.get("label"), _f.get("value")))
            if _evs:
                _det_lines.append("\n## 本轮业务证据\n")
                _det_lines.extend("- " + x for x in _evs[:10])
            Path(draft_path).write_text("\n".join(_det_lines), encoding="utf-8")
            content = "\n".join(_det_lines)
            _md_rebuild_note = ("PDF 正文检测到表外组名 %s；已用确定性数据正文替换草稿（render 将消费替换后 md）"
                                % "、".join(_md_bad[:6]))
        except Exception as _det_exc:  # noqa: BLE001 —— 重建失败不阻断，审计留痕
            _md_rebuild_note = ("PDF 正文检测到表外组名 %s；确定性重建失败：%s"
                                % ("、".join(_md_bad[:6]), str(_det_exc)[:120]))
    prompt_text = (
        "对刚写好的中文报告做收尾：质量自检、写一条发给用户的网页消息、挑消息配图。一次完成，只输出 JSON。\n"
        "一、质量自检（只看真实存在的草稿，禁止臆测）：核心结论是否明确、"
        "（deep/standard 档）关键章节是否讲清、数字是否来自草稿本身。输出 issues 列表，每条一句话；"
        "没问题就 issues=[]。\n"
        "二、消息文案（关键，用户只看这条消息决定要不要点开 PDF）："
        "像人汇报工作一样写，不要机器腔、不要编号列表堆砌。"
        "按档位：\n"
        "  deep      → 分段：这轮做了什么 → 关键发现（带真实数字） → 结论/下一步，最后一句总括；"
        "能讲清楚时用一两句自然语言，不必每段都有标题。\n"
        "  standard  → 一个连贯段落：做了什么+发现+结论，2-4 句。\n"
        "  simple    → 一句话带结论。\n"
        "消息里只放真实存在的事实（来自草稿）；PDF 已生成就写明附件是 PDF。"
        "禁止写'已收到''开始执行'这类受理话术，这是最终交付消息。\n"
        "三、消息配图：从下方真实图清单里挑 1-2 张最能说明结论的（没有就不挑，数组留空）。"
        "选图标准：读者不看正文只看这张图+一句话就能 get 关键结论。\n"
        f"档位={depth} 证据源数={ev_count}\n"
        f"原始任务={_req}\n"
        f"草稿标题/首行={(content.strip().splitlines() or [''])[0][:120]}\n"
        f"草稿字数={len(content)}\n"
        "真实图清单=" + json.dumps(figure_rows, ensure_ascii=False)[:4000] + _quality_hint +
        "\n输出JSON：{\"quality\":{\"ok\":true,\"issues\":[]},\"message\":\"...\","
        "\"message_images\":[\"/abs/path.png\"]}"
        + _fact_block
    )
    # (2026-11-01 A15C 实证) finalize 收尾消息 LLM 会因输出截断连续失败
    # （finish_reason=length，3 次尝试后 RuntimeError → 节点 failed → 补救链
    # 失败、PDF 不投递）。md 确定性重建已前置完成，消息是最后一道依赖 LLM
    # 的环节——失败时必须确定性降级：消息由数字事实表拼装（必然通过数字/
    # 组名断言），节点以 completed 返回，保住 PDF 投递（A2 三条件）。
    _llm_failed = ""
    try:
        raw, usage, _finalize_timing = _timed_call(ctx, "report_finalize", prompt_text, "report_finalize")
        value = json_object(raw)
    except Exception as _fin_exc:  # noqa: BLE001 —— LLM 收尾失败走确定性降级
        _llm_failed = str(_fin_exc)[:200]
        _finalize_timing = {"ok": False, "node": "report_finalize", "purpose": "report_finalize",
                            "error": _llm_failed}
        value = {}
        usage = {}
    q = value.get("quality") if isinstance(value.get("quality"), dict) else {}
    issues = [str(x) for x in (q.get("issues") or [])]
    if _llm_failed:
        issues.insert(0, "收尾消息 LLM 失败（%s）；消息改用确定性数据拼装，PDF 正文已确定性重建" % _llm_failed)
    if _md_rebuild_note:
        issues.append(_md_rebuild_note)
    msg = str(value.get("message") or "")
    if not msg.strip():
        _det_facts = _fact_table.get("facts") or []
        if _det_facts:
            msg = "报告已完成" + (f"（{draft_path}）" if draft_path else "") + "。关键数据："
            msg += "；".join("%s=%s" % (_f.get("label"), _f.get("value")) for _f in _det_facts[:10])
        else:
            msg = (f"报告已完成：{draft_path}。更多内容见 PDF。" if draft_path else "报告已完成。")
    imgs = [str(x) for x in (value.get("message_images") or []) if str(x).strip()]
    imgs = [p for p in imgs if Path(p).is_file()][:2]
    ok = bool(q.get("ok", True))
    # A1 数字一致性断言：收尾消息命中事实表外数字 → 重写一次（带打回清单）。
    _num_check = {"ok": True, "reason": "no_fact_table"}
    if _fact_table.get("numbers"):
        _num_check = _number_consistency_check(msg, _fact_table)
        if not _num_check["ok"]:
            try:
                # (2026-10-31 A15 实机) 组名打回必须与数字打回同带：此前只打回
                # 表外数字、漏了 unmatched_groups，LLM 重写后仍写"18-25 岁组"
                # （错位）→ 断言 ok 仍 False → 首稿原样投递，错位进用户消息。
                _group_reject = ""
                _ug = _num_check.get("unmatched_groups") or []
                if _ug:
                    _group_reject = ("\n【组名一致性打回】上一稿消息出现不在事实表内的组名："
                                     + "、".join(str(x) for x in _ug[:6])
                                     + "。事实表合法组名为：" + "、".join(
                                         str(x) for x in (_fact_table.get("group_labels") or []))
                                     + "。重写时必须使用事实表组名，不得沿用用户请求里的旧组名。")
                _raw2, _usage2 = call_model(ctx, purpose="report_finalize", prompt=(
                    prompt_text
                    + "\n【数字一致性打回】上一稿消息出现不在【数字事实表】内的数字："
                    + "、".join(str(x) for x in _num_check["unmatched"][:8])
                    + "。重写：消息只能引用事实表内数字，删除或替换这些表外数字，其余保持。"
                    + _group_reject))
                _v2 = json_object(_raw2)
                _msg2 = str(_v2.get("message") or "") if isinstance(_v2, dict) else ""
                if _msg2.strip():
                    _check2 = _number_consistency_check(_msg2, _fact_table)
                    if _check2["ok"]:
                        msg = _msg2
                        usage = _usage2
                        _num_check = _check2
                        if isinstance(_v2, dict) and isinstance(_v2.get("message_images"), list):
                            _imgs2 = [str(x) for x in _v2["message_images"] if str(x).strip()]
                            _imgs2 = [p for p in _imgs2 if Path(p).is_file()][:2]
                            if _imgs2:
                                imgs = _imgs2
            except Exception:  # noqa: BLE001 —— 重写失败不阻断，审计留痕
                pass
    if not _num_check.get("ok"):
        issues.append("数字/组名一致性未闭合（详见 number_consistency）")
    return {"ok": True, "status": "completed", "path": draft_path,
            "semantic_output": {
                "quality": {"ok": ok, "issues": issues},
                "message": msg, "message_images": imgs, "depth": depth,
                "number_consistency": _num_check,
                "timing": _finalize_timing},
            "files": imgs, "summary": f"收尾完成：{len(issues)} 条自检记录，消息已生成",
            "token_usage": usage}

def run_summary_collect(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Create concise result/run artifacts from one authoritative source Job.

    This is deliberately an Event rather than an operator-side report helper:
    downstream report and delivery Events consume the files and the generated
    message, while the source Job remains immutable.
    """
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    source_job_id = str(contract.get("source_job_id") or "")
    if not source_job_id:
        return {"ok": True, "status": "completed", "files": [],
                "semantic_output": {"source_job_id": "", "generated": False},
                "summary": "本报告没有绑定源 Job，不生成运行总结"}
    from partner.presentation.run_trace import trace_overview, event_detail
    trace = trace_overview(ctx.workspace, source_job_id, limit=500)
    if not trace.get("available"):
        return {"ok": False, "status": "failed", "error": "source Job run trace unavailable"}
    narrative_path = Path(ctx.workspace) / 'state' / 'cycles' / source_job_id / 'run_narrative.json'
    narrative = {}
    if narrative_path.is_file():
        try:
            narrative = json.loads(narrative_path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            narrative = {}
    final_state_hash = str(narrative.get('final_state_hash') or
                           contract.get('final_state_hash') or '')

    final_rows: dict[str, dict[str, Any]] = {}
    for row in trace.get("events") or []:
        if row.get("phase") == "finished":
            final_rows[str(row.get("event_id") or "")] = row

    def outputs_for(event_type: str) -> list[dict[str, Any]]:
        values = []
        for event_id, row in final_rows.items():
            if str(row.get("event_type") or "") != event_type:
                continue
            try:
                lifecycle = event_detail(ctx.workspace, source_job_id, event_id).get("lifecycle") or []
                finished = next((item for item in reversed(lifecycle)
                                 if item.get("phase") == "finished"), {})
                values.append(finished.get("output") or {})
            except (OSError, ValueError, FileNotFoundError):
                continue
        return values

    execute = outputs_for("project.action_execute")
    verify = outputs_for("project.outcome_verify")
    settlement = outputs_for("core.settlement")
    execution_ok = bool(execute) and all(bool(row.get("ok")) for row in execute)
    verified = bool(verify) and all(bool(row.get("ok")) for row in verify)
    outcome = trace.get("outcome") if isinstance(trace.get("outcome"), dict) else {}
    project = outcome.get("project") if isinstance(outcome.get("project"), dict) else {}
    learning = outcome.get("learning") if isinstance(outcome.get("learning"), dict) else {}
    baseline, candidate, effect = (project.get("baseline"), project.get("candidate"),
                                   project.get("effect"))
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    goal = str(narrative.get('research_question') or contract.get("goal") or
               "完成本轮项目研究并形成可复核结论").strip()
    if narrative:
        n_project = narrative.get('project') or {}
        n_learning = narrative.get('active_learning') or {}
        n_evolution = narrative.get('self_evolution') or {}
        result_lines = [
            '# 项目结果总结', '', '## 研究问题', '', goal, '', '## 核心结论', '',
            str(n_project.get('conclusion') or narrative.get('headline') or '尚无可验证结论'), '',
            '## 逐轮证据', '',
            '| 轮次 | 假设/目标 | 执行 | 已核验证据 | 新认识 | 决策 |',
            '|---:|---|---|---|---|---|',
        ]
        for row in n_project.get('rounds') or []:
            ev = row.get('evidence') or []
            result_lines.append('| {round} | {goal} | {status} | {evidence} | {gain} | {route} |'.format(
                round=row.get('round_number',''), goal=str(row.get('hypothesis') or row.get('round_goal') or '')[:90],
                status=row.get('execution_status') or '', evidence=('；'.join(Path(str(x)).name for x in ev[:3]) or '无'),
                gain=str(row.get('information_gain') or '')[:100], route=row.get('route') or ''))
        result_lines += ['', '## 主动学习', '',
            f"- 状态：{n_learning.get('status') or 'not_executed'}。",
            f"- 实际来源数：{len(n_learning.get('sources') or [])}。",
            f"- Handoff 被消费：{'是' if n_learning.get('handoff_consumed') else '否'}。",
            f"- 下游改善得到匹配证明：{'是' if n_learning.get('downstream_improved') else '否'}。",
            '', '## Partner 自进化', '',
            f"- 审计问题数：{n_evolution.get('audit_issue_count',0)}。",
            f"- 裁决：{n_evolution.get('decision') or 'no_candidate'}。",
            f"- 生产生效：{'是' if n_evolution.get('production_effective') else '否'}。",
            '', '## 局限与下一步', '']
        result_lines += [f'- {item}' for item in n_project.get('limitations') or ['尚需更多真实证据']]
        if final_state_hash:
            result_lines += ['', f'- 最终事实版本：`{final_state_hash}`']
    else:
        result_lines = []
    legacy_result_lines = [
        "# 项目结果总结", "", "## 研究问题", "", goal, "", "## 核心结论", "",
        str(outcome.get("headline") or "本轮尚未形成可验证的定量结论") + "。",
        "", "## 关键测量", "",
        f"- Baseline {project.get('metric') or 'metric'}：{baseline if baseline is not None else '未记录'}。",
        f"- Candidate {project.get('metric') or 'metric'}：{candidate if candidate is not None else '未记录'}。",
        f"- 绝对改善：{effect if effect is not None else '未记录'}。",
        f"- 冻结 split 复用：{'是' if project.get('split_reused') is True else '未确认'}。",
        f"- 泄漏检查：{project.get('leakage_check') or '未记录'}。",
        "", "## 主动学习的实际影响", "",
        f"- Handoff 被后续轮次消费：{'是' if learning.get('consumed') is True else '否或未确认'}。",
        f"- 采用机制：{learning.get('mechanism') or '未记录'}。",
        f"- 来源：{learning.get('source_url') or '未记录'}。",
        "", "## 执行与核验", "",
        f"- 项目动作执行：{'完成' if execution_ok else '存在失败或未完成'}。",
        f"- 产物核验：{'完成' if verified else '存在失败或未完成'}。",
    ]
    if not result_lines:
        result_lines = legacy_result_lines
        completed_rounds = ((outcome.get("completion") or {}).get("project_rounds")
                            or project.get("rounds") or 0)
        result_lines += [
            f"- 实际项目轮次：{completed_rounds}。",
            "- 比较依据：冻结输入、同一模型预算和确定性 downstream matched comparison。",
            f"- 证据入口：{learning.get('handoff_path') or '逐 Job Event 日志与产物索引'}。",
            "", "## 结论边界", "",
            "失败 Event 与未验证改善均保留为负证据；父 Job 完成不代表所有子步骤成功。",
        ]

    completion = trace.get("completion") or {}
    counts = trace.get("counts") or {}
    terminal = str(completion.get("status") or "") in {"completed", "failed", "cancelled"}
    run_lines = ["# 运行总结" if terminal else "# 报告生成时的运行快照", "",
                 (f"本摘要依据权威 Job 与终态 Event 生成；最终状态为 {completion.get('status')}。"
                  if terminal else
                  "本摘要在 PDF Flow 内生成，记录报告生成当时的状态；最终 Job 终态以之后的终态 Event 和渠道回执为准。"), "",
                 f"- 业务 Event：{counts.get('business_events', 0)} 个。",
                 f"- 通知与渠道 Event：{counts.get('infrastructure_events', 0)} 个。",
                 f"- 已规划 Flow：{len(trace.get('flows') or [])} 个。"]
    for flow in trace.get("flows") or []:
        run_lines.append(f"- {flow.get('flow_type')}：{flow.get('status')}（{flow.get('flow_id')}）。")
    run_lines += ["", "## 报告生成时的结果链", ""]
    for item in (trace.get("chains") or {}).values():
        run_lines.append(
            f"- {item.get('name')}：{item.get('events', 0)} Events，"
            f"完成 {item.get('completed', 0)}，失败 {item.get('failed', 0)}；"
            f"{item.get('last_summary') or '本轮未触发'}")
    run_lines += ["", "## 状态边界", "",
                  ("- 本总结读取终态 Job、Flow 与渠道回执；历史失败和恢复记录仍保留在 Event Explorer。"
                   if terminal else
                   "- PDF、最终消息、自进化与渠道 ACK 可能在本快照之后完成；不得把这里的运行中状态写成最终失败。")]

    output_dir = Path(ctx.working_dir) / "summaries"
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path = output_dir / "结果总结.md"
    run_path = output_dir / "运行总结.md"
    result_path.write_text("\n".join(result_lines).strip() + "\n", encoding="utf-8")
    run_path.write_text("\n".join(run_lines).strip() + "\n", encoding="utf-8")
    from partner.index.artifact_repository import init as artifact_repository
    repo = artifact_repository(Path(ctx.workspace))
    for path, kind in ((result_path, "result_summary"), (run_path, "run_summary")):
        repo.register(path=str(path), kind=kind, purpose="web_final_delivery",
                      job_id=str(getattr(ctx, "job_id", "")),
                      flow_id=str(params.get("flow_id") or ""),
                      producer_event=str(params.get("event_id") or ""),
                      media_type="text/markdown")
    delivery_message = (str(narrative.get('milestone_message') or '').strip() +
                        '\n结果总结、运行总结和完整证据报告见 PDF 附件.') if narrative else (
        f"结果总结：{outcome.get('headline') or '尚无定量结论'}；"
        f"冻结 split {'已复用' if project.get('split_reused') is True else '未确认'}，"
        f"主动学习 handoff {'已消费' if learning.get('consumed') is True else '未确认消费'}。\n"
        f"运行快照：{counts.get('business_events', 0)} 个业务 Event、"
        f"{len(trace.get('flows') or [])} 个 Flow；最终状态以后续终态 Event 为准。\n"
        "结果总结、运行总结和完整证据报告见 PDF 附件。")
    return {"ok": True, "status": "completed",
            "files": [str(result_path), str(run_path)],
            "evidence_refs": [str(result_path), str(run_path)],
            "semantic_output": {"source_job_id": source_job_id, "generated": True,
                                "final_state_hash": final_state_hash,
                                "result_summary_path": str(result_path),
                                "run_summary_path": str(run_path),
                                "delivery_message": delivery_message,
                                "execution_ok": execution_ok, "verified": verified},
            "summary": "结果总结和运行总结已由 Event 生成"}

def report_sources_collect(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    prior = params.get("previous") if isinstance(params.get("previous"), dict) else {}
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), dict) else {}
    candidates = [
        *(params.get("evidence_refs") or []),
        *(prior.get("evidence_refs") or prior.get("files") or []),
        *(contract.get("evidence_refs") or []),
    ]
    for output in (params.get('flow_outputs') or {}).values():
        if isinstance(output, dict):
            candidates.extend(output.get('files') or output.get('evidence_refs') or [])
    if contract.get('figure_manifest'):
        manifest=json.loads(Path(contract['figure_manifest']).read_text())
        candidates=list(candidates)+[s['path'] for a in manifest.get('images',[]) for s in a['sources']]
    context_refs = contract.get("context_refs") or []
    candidates = list(dict.fromkeys(list(candidates) + list(context_refs)))
    # (2026-10-25, 问题83m) 主 job 工作目录的真实 execute 图产物补进 sources：
    # execute 常直接产出文献风格图（scatter_actual_vs_predicted.png、
    # stratified_error_comparison.png 等），若 report_sources_collect 不收集它们，
    # visual_plan 拿不到现有图 → actual_visual_assets 为空 → 草稿写了图也被 claims
    # 打回、降级稿无图。确定性扫描 flow 工作目录与 .execution/ 下的 *.png。
    # (2026-10-29 阶段0 呈现重构) 再补两类真实材料：
    #   A. execute 的真实数值产物（metrics.json / final_report_summary.md / 分组
    #      csv）——只扫 execute/ 审计子目录，排除 checkpoint/flow 状态文件，
    #      draft 才能引用本轮真实数字、visual_plan 才能拿图数据源；
    #   B. 用户原始请求/契约中显式给出的数据文件路径（如 lodo_plus_predictions.csv），
    #      execute 是"直接读本地文件"模式时这些文件不在 evidence_refs 里，
    #      不补上 visual_plan 就报 unknown source、无图可画。
    try:
        _sid = str(contract.get('source_job_id') or '')
        if _sid:
            _wroot = Path(str(getattr(_ctx, 'workspace', '') or getattr(_ctx, 'workspace_root', '')))
            _wroot = _wroot / 'state' / 'event_runtime' / 'work'
            _known_paths = {str(Path(p).resolve()) for p in candidates}
            # source_job_id 可能带 "job_" 前缀也可能不带——两种都试，避免双前缀 glob 空。
            _jdirs = []
            for _cand in (f'job_{_sid}' if not _sid.startswith('job_') else _sid,
                          _sid if not _sid.startswith('job_') else f'job_{_sid}'):
                _jdirs += list(_wroot.glob(_cand))
            for _jdir in _jdirs[:2]:
                for _flow in list(_jdir.glob('flow_*'))[:8]:
                    for _png in list(_flow.rglob('*.png'))[:20]:
                        _abs = str(_png.resolve())
                        if _abs not in _known_paths:
                            candidates.append(_abs)
                            _known_paths.add(_abs)
                    # A. execute 审计目录内的真实数值产物（json/md/csv）
                    for _xf in list((_flow / 'execute').rglob('*'))[:30]:
                        if not _xf.is_file() or _xf.suffix.lower() not in {'.json', '.md', '.csv', '.tsv'}:
                            continue
                        if _xf.name in {'checkpoint.json', 'tokens.json'} or 'api_call' in _xf.name:
                            continue
                        _abs = str(_xf.resolve())
                        if _abs not in _known_paths:
                            candidates.append(_abs)
                            _known_paths.add(_abs)
                for _png in list(_jdir.glob('.execution/*.png'))[:20]:
                    _abs = str(_png.resolve())
                    if _abs not in _known_paths:
                        candidates.append(_abs)
                        _known_paths.add(_abs)
    except Exception:
        pass
    # B. 显式数据文件：契约 data_files + 原始请求中出现的显式数据路径
    try:
        _explicit = list(contract.get('data_files') or [])
        _req_text = str(contract.get('original_request') or params.get('request') or '')
        for _m in re.finditer(r'[A-Za-z]:/(?:[\w\-.]+/)*[\w\-.]+\.(?:csv|tsv|json|xlsx?)', _req_text):
            _p = _m.group(0)
            if Path(_p).is_file():
                _explicit.append(_p)
        for _p in _explicit:
            _abs = str(Path(str(_p)).resolve())
            if _abs not in {str(Path(p).resolve()) for p in candidates}:
                candidates.append(_abs)
    except Exception:
        pass
    provided_paths={str(Path(p).resolve()) for p in candidates}
    from partner.presentation.sources import expand
    if contract.get('expand_evidence_refs', True):
        candidates=expand(candidates,str(contract.get('original_request') or params.get('request') or ''))
    paths = [Path(str(value)).resolve() for value in candidates
             if str(value).strip() and not str(value).endswith("执行结果.md")
             and not any(t in Path(str(value)).name for t in ('审查降级稿', '降级稿'))]
    rows = []
    inherited_ids = contract.get('evidence_ids') or {}
    next_id = max([int(v[1:]) for v in inherited_ids.values() if re.fullmatch(r'E\d+', str(v))] or [0]) + 1
    for path in paths:
        evidence_id = inherited_ids.get(str(path))
        if not evidence_id:
            evidence_id = f'E{next_id:02d}'; next_id += 1
        operational = (path.name in {'运行总结.md', 'flow_graph.json', 'flow_graph.svg', 'flow_graph.png'}
                       or 'run_logs' in path.parts or 'event_flows' in path.parts)
        result_summary = path.name == '结果总结.md'
        lowered='/'.join(path.parts).lower()
        delivery=('receipt' in lowered or path.name in {'text_ack.json','report_ack.json','final_ack.json'})
        self_evolution=('evolution' in lowered or 'partner_audit' in lowered)
        learning=('learning' in lowered or '主动学习' in path.name)
        research_result=(result_summary or any(token in path.name.lower() for token in
                         ('metric','result','comparison','prediction','assessment')))
        row = {"evidence_id":evidence_id, "path": str(path), "exists": path.exists(), "size": 0, "excerpt": "",
               "role":("operational_trace" if operational else "delivery_receipt" if delivery
                       else "self_evolution" if self_evolution else "learning_source" if learning
                       else "research_result" if research_result else "research_method" if path.suffix.lower() in {'.py','.yaml','.yml','.toml'}
                       else "research_method" if str(path) in context_refs else "research_primary")}
        if path.exists() and path.is_file():
            row["size"] = path.stat().st_size
            if path.suffix.lower() in {".md", ".txt", ".log", ".json", ".jsonl", ".csv", ".py", ".smi", ".patch"}:
                # (2026-10-30) excerpt 裁剪：12000→1500 字符。120 源 × 12000 曾使
                # flow 状态文件膨胀到 32.7MB（内存/IO 压力源）。visual_plan/draft
                # 的正文注入走 _evidence_content_block，excerpt 只用于源目录摘要。
                if path.suffix.lower() == '.json' and row['size'] <= 10_000_000:
                    try:
                        row['excerpt'] = json.dumps(_data_preview(json.loads(path.read_text())), ensure_ascii=False)[:2000]
                    except ValueError:
                        row['excerpt'] = path.read_text(errors='replace')[:1500]
                else:
                    with path.open(encoding='utf-8', errors='replace') as handle:
                        row['excerpt'] = handle.read(1500)
            elif path.suffix.lower() == '.raw':
                # Tool-produced source excerpts may be text without a .txt
                # suffix. Inspect bytes rather than silently hiding evidence.
                with path.open('rb') as handle:
                    raw = handle.read(4000)
                if b'\x00' not in raw:
                    try:
                        excerpt = raw.decode('utf-8')
                    except UnicodeDecodeError:
                        excerpt = ''
                    if re.search(r'<(?:html|div|section|dt|dd)\b', excerpt, re.I):
                        from partner.runtime.source_evidence import TextParser
                        parser = TextParser(); parser.feed(excerpt)
                        excerpt = '\n'.join(parser.parts)
                    row['excerpt'] = excerpt[:1500]
        rows.append(row)
    # 即使没产物也不让 sources 失败；生成"项目未推进"报告。
    ok = True
    return {"ok": ok, "status": "completed",
            "semantic_output": {"sources": rows},
            "summary": f"已核验 {sum(1 for row in rows if row['exists'])}/{len(rows)} 个报告证据源"}

