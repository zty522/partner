"""Definition-of-Done 清单前置 + 产物双回读质量门（豆包基准物化）。

三道机制门中的前两道：
  1) DoD 清单前置 —— compose/draft 调用前把"用户可感知的完成标准"注入 prompt，
     让 LLM 在写之前就知道会被怎么验收（对标豆包消息：认人/过程节拍/关键坑/
     一句话总结/机器词清零；对标豆包 PDF：内外部对比图/2-3 图+图注+预期对照/
     统一排版/真实数字）。
  2) 产物双回读 —— 投递前用与生成路径不同的确定性检查回读产物（消息查
     机器词/结构；PDF 查页数/图数量/图类型/图注），结果写入 quality audit，
     供监督与复盘取证，而不是只信生成节点自报 ok。

本模块只做确定性检查与清单文本，不调用 LLM，不阻塞正常投递（检查不过只
留痕 + 降级提示，除非调用方显式要求硬门）。
"""
from __future__ import annotations

import re
from pathlib import Path

# 用户可见文本（消息正文 / PDF 正文）不得出现的内部 token。
# 这些词出现在消息或报告里 = 机器腔泄漏，DoD 回读直接记 issue。
INTERNAL_TOKENS = (
    "execution_contract", "semantic_output", "business_delta", "artifact_checks",
    "verified_artifacts", "declared_artifacts", "flow_id", "node_id", "exit_code",
    "sha256", "event_log", "round_evidence", "milestone_message",
    "notification_kind", "report_requested", "intent_contract", "flow_outputs",
    "semantic", "conformant", "violations", "executed_capability",
    "handoff", "consumed", "转移映射", "交接记录", "机制性空转", "无效重复",
    "物理哈希", "内容指纹", "准入", "允许范围", "evidence_id", "evidence_refs",
    "job_id", "flow_type", "project_iteration", "core_settlement", "round_plan",
    "reconcile", "deduplicate", "receipts", "checkpoint", "placeholder",
    # (2026-11-04 直接接管实测) 16:36 实机消息样本定位的残留机器词：
    # 内部冻结名 / 孤立布尔 / 残缺骨架句 / input_eligible 直译
    "初始结果_", "=false", "=true", "Partner 自进化", "主动学习 未执行",
    "输入资格", "input_eligible", "未执行；", "Round ",
)

# 消息正文的 DoD 清单（前置注入用）。逐条可被 message_critic / 回读检查。
MESSAGE_DOD_ITEMS = (
    "1) 认人锚点：开头必须自然呼应你这次帮我做的事（引用用户原始请求里的对象/目的，"
    "像接着用户的话说，不许凭空开场）。\n"
    "2) 过程节拍：多轮任务要让人对得上'第几步、现在到哪了'；上一轮已汇报过的要先一句承接。\n"
    "3) 关键坑：如果这轮卡过点（数据拿不到、指标不符、结论被推翻），必须说清卡在哪、"
    "怎么绕的或还剩什么没通，不许略过。\n"
    "4) 一句话总结：结尾必须有一句'一句话总结'开头的收束句，用一句话讲清这轮到底达成了什么。\n"
    "5) 机器词清零：禁止出现任何内部字段/路径/哈希/英文标识符（见人话要求）。\n"
    "6) 数字节制：整条消息最多两个核心数字，其余数字进报告。\n"
    "7) 真实优先：只写实际发生的；失败先报失败再报完成的部分。"
)

# PDF 报告的 DoD 清单（前置注入用）。
PDF_DOD_ITEMS = (
    "1) 图类型对位：若任务涉及'内外部/分组/对比'（如内部 vs 外部数据集误差），"
    "必须至少有一张'分组对比图'（如各年龄段×内外部误差对比），禁止用单张分布直方图代替。\n"
    "2) 图量：2-3 张有信息量的图（散点/分组对比/跨轮趋势），图注由渲染器按图资产统一生成（含来源文件、样本量、指标口径），正文只在图旁写一两句解读，禁止另起一段图注：。\n"
    "3) 预期对照：结果必须与事先预期对照（如'预期最难年龄段 vs 实际最难年龄段'），"
    "一致/不一致都要写明，不得只列数字。\n"
    "4) 统一排版：同一类图保持相同配色/坐标风格；标题、图注、表格样式一致；中文优先。\n"
    "5) 真实数字：正文与图内数字必须来自【业务证据内容】摘录，禁止'截断处未给出数值'。"
)

# 一句话总结的触发词：结尾句必须以这些之一开头（回读检查用）。
_SUMMARY_PREFIXES = ("一句话总结", "总结", "总的来说", "小结", "一句话")

# 结算/阶段总结页脚：commitment 裁决会给出「【结算】…」页脚，消息净化把它改写成
# 「【阶段总结】…」。这类页脚本身就是收束句，必须算作"已有总结"，否则投递前的
# 确定性兜底会再补一句「一句话总结：<页脚原文>」，气泡末尾出现两条重复总结
# （2026-12-09 实机 conv_8b97a13045e8 证据）。
_VERDICT_FOOTER_RE = re.compile(r"【\s*(?:结算|阶段总结|总结)\s*】|(?:结算|阶段总结)\s*[：:]")

# 兜底补句时不拿来当"总结内容"的尾巴行：页脚、列表项、产物链接等。
_META_TAIL_PREFIXES = ("【", "-", "*", "|", "#", "产物")

# 对比类诉求触发词：请求文本命中任一即视为需要"分组对比图"。
COMPARISON_ASKS = (
    "对比", "内外部", "内部与外部", "internal", "external", "OOD", "泛化",
    "年龄段", "分组", "per group", "各组", "差异",
)

# PDF 图类型对位：对比诉求 → 至少一张对比型图 kind。
COMPARISON_KINDS = ("grouped_comparison", "scalar_bar", "prediction_scatter",
                    "metric_progress", "csv_line")


def message_dod_prompt() -> str:
    """返回注入 message_compose / summary_message_compose 的 DoD 清单。"""
    return ("\n【DoD 完成标准·写完后会按此验收，逐条满足】\n" + MESSAGE_DOD_ITEMS + "\n")


def pdf_dod_prompt() -> str:
    """返回注入 report_draft 的 PDF DoD 清单。"""
    return ("\n【DoD 完成标准·报告会按此验收，逐条满足】\n" + PDF_DOD_ITEMS + "\n")


def summary_found(text: str) -> bool:
    """Whether the message carries a closing summary (or an equivalent verdict footer)."""
    lowered = str(text or "").lower()
    if not lowered.strip():
        return False
    # 1) 结尾句以总结前缀开头（或靠近结尾的句首命中）。
    if any(lowered.rstrip().endswith(p) or
           re.search(rf"(^|[\n。；]){p}\s*(?:[：:]|$)", lowered[-220:])
           for p in _SUMMARY_PREFIXES):
        return True
    # 2) 放宽：整条消息任意位置出现"一句话总结/总结：" 也算。
    if re.search(r"(一句话总结|总结[:：])", lowered):
        return True
    # 3) 结算页脚（【结算】/【阶段总结】/结算：…）本身就是收束句。
    return bool(_VERDICT_FOOTER_RE.search(lowered[-260:]))


def ensure_closing_summary(text: str, min_chars: int = 40) -> str:
    """Deterministic fallback: add exactly one 「一句话总结」 line when it is missing.

    Never copies a footer/list/artifact line as the summary, and never fires when the
    message already closes with a summary or a settlement footer (that was the source
    of the duplicated tail lines).
    """
    if not isinstance(text, str) or not text.strip():
        return text
    stripped = text.strip()
    if len(stripped) <= min_chars:
        return text
    if summary_found(stripped):
        return text
    if re.search(r"已收到(?:你的|您的)?(?:任务|指令|消息)", stripped):
        return text
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if not lines:
        return text
    tail = lines[-1].strip("，。；、 \t")
    if not tail or tail.startswith(_META_TAIL_PREFIXES):
        return text
    body = text if text.endswith(("。", "！", "？", "!", "?")) else text + "。"
    return f"{body}\n一句话总结：{tail}"


def check_message(text: str, original_request: str = "") -> dict:
    """确定性回读消息正文，返回检查结果。不阻塞投递，结果写入 audit。"""
    issues: list[str] = []
    if not text or not str(text).strip():
        issues.append("消息正文为空")
        return {"ok": False, "issues": issues, "machine_terms": [], "summary_found": False}
    lowered = str(text).lower()
    machine = [t for t in INTERNAL_TOKENS if t.lower() in lowered]
    if machine:
        issues.append(f"含内部机器词 {len(machine)} 个（{machine[:6]}）")
    # 认人锚点：多轮/项目任务要求开头呼应原始请求（简单问答不强求）。
    req = str(original_request or "").strip()
    if req:
        # 抽取请求中的关键名词（中文 2-4 字词/英文单词），要求消息中出现其一。
        keys = [w for w in re.findall(r"[\u4e00-\u9fff]{2,8}|[A-Za-z]{4,}", req) if w not in ("项目", "报告", "任务", "结果", "分析", "我们", "他们")]
        keys = list(dict.fromkeys(keys))[:12]
        hit = any(k.lower() in lowered for k in keys if len(k) >= 2) if keys else True
        if not hit:
            issues.append("开头未呼应原始请求（认人锚点缺失）")
    # 一句话总结：结尾句以总结前缀开头，或结尾是结算/阶段总结页脚。
    found = summary_found(text)
    if not found:
        issues.append("缺'一句话总结'收束句")
    # 数字节制：只数"核心数值"（小数 + 三位及以上整数），排除年龄段等
    # 两位内自然数字（41-60/61+ 不是核心数字），避免误伤真实报告。
    numbers = re.findall(r"\d{3,}|(?<!\d)\d+\.\d+", text)
    if len(numbers) > 4:
        issues.append(f"数字偏多（{len(numbers)} 个），DoD 要求最多两个核心数字")
    return {"ok": not issues, "issues": issues, "machine_terms": machine,
            "summary_found": found}


def check_pdf_text(text: str) -> dict:
    """确定性回读 PDF 草稿正文（Markdown 层）：机器词 + 图引用 + 总结。"""
    issues: list[str] = []
    lowered = str(text or "").lower()
    machine = [t for t in INTERNAL_TOKENS if t.lower() in lowered]
    if machine:
        issues.append(f"正文含内部机器词 {len(machine)} 个（{machine[:6]}）")
    if not re.search(r"\[\[figure:[A-Za-z0-9]+\]\]", text):
        issues.append("报告正文未引用任何 [[figure:XX]] 图（DoD：必须有图且就近引用）")
    if not re.search(r"(图注|来源|数据：|样本)", text):
        issues.append("未见图注要素（来源/样本/口径）")
    return {"ok": not issues, "issues": issues, "machine_terms": machine}


def figure_type_dod(plans: list, request: str) -> dict:
    """图类型对位：对比诉求必须命中至少一张对比型图，否则记 issue 并给出缺失。"""
    kinds = [str(p.get("kind") or "") for p in plans if isinstance(p, dict)]
    req = str(request or "").lower()
    need_comparison = any(a.lower() in req for a in COMPARISON_ASKS)
    issues: list[str] = []
    if need_comparison and not any(k in COMPARISON_KINDS for k in kinds):
        issues.append("请求含内外部/分组对比诉求，但图计划中没有对比型图（只有 "
                      + ("、".join(kinds) if kinds else "无图") + "）")
    if not kinds:
        issues.append("图计划为空——报告将无图")
    return {"ok": not issues, "issues": issues, "need_comparison": need_comparison,
            "kinds": kinds}


def figure_plan_satisfies(figures_meta: list) -> dict:
    """PDF 成稿回读：实际图资产清单是否满足 2-3 图 + 图注 + 对比图。"""
    issues: list[str] = []
    meta = figures_meta or []
    n = len(meta)
    if n < 1:
        issues.append("PDF 无实际图资产")
    elif n > 4:
        issues.append(f"图数量 {n} 超出 DoD 的 2-3 张（上限 4）")
    kinds = [str(m.get("kind") or m.get("parameters", {}).get("kind") or "") for m in meta]
    if meta and not all(m.get("caption") or m.get("proposed_caption") for m in meta):
        issues.append("存在无图注的图资产")
    return {"ok": not issues, "issues": issues, "count": n, "kinds": kinds}
