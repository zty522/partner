"""Presentation Events package (split 2026-12-10).

The former single module is now one module per concern; every historical
top-level name is re-exported so existing imports keep working.
"""
from __future__ import annotations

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

from . import claims, common, drafting, messages, pdf, reports, visuals

_EXPORT_NAMES = [
    "_markdown_body",
    "_verified_benchmark_fallback",
    "_verified_project_benchmark_fallback",
    "notification_decide",
    "_humanize_internal_terms",
    "_message_dod_inject",
    "_pdf_dod_inject",
    "_number_fact_inject",
    "_write_timing",
    "_timed_call",
    "message_compose",
    "_fallback_result_message",
    "message_critic",
    "_recent_assistant_messages",
    "_sentence_overlap",
    "message_deduplicate",
    "_learning_material",
    "_evidence_content_block",
    "_flatten_json",
    "_learning_material_fallback",
    "report_outline",
    "report_decide",
    "report_materialize",
    "report_finalize",
    "run_summary_collect",
    "_data_preview",
    "_report_source_context",
    "report_sources_collect",
    "flow_graph_build",
    "flow_graph_render",
    "flow_graph_verify",
    "summary_message_compose",
    "_flatten_report_items",
    "visual_plan",
    "_img_caption",
    "_auto_project_figures",
    "_cycle_visual_plan",
    "visual_generate",
    "_report_iteration_context",
    "_fallback_learning_line",
    "report_draft",
    "_citation_errors",
    "_regression_evidence_report",
    "claim_verify",
    "pdf_render",
    "pdf_quality_review",
    "_message_compose_impl",
    "_message_critic_impl",
    "_summary_message_compose_impl",
    "DEFINITIONS",
]

for _name in _EXPORT_NAMES:
    for _module in (common, messages, reports, drafting, claims, visuals, pdf):
        if hasattr(_module, _name):
            globals()[_name] = getattr(_module, _name)
            break

DEFINITIONS = [
    EventDefinition("presentation.notification_decide", "presentation", "判断是否形成用户可见里程碑", notification_decide),
    EventDefinition("presentation.message_compose", "presentation", "根据真实 Summary 形成自然消息", message_compose, execution_method="llm", timeout_seconds=60),
    EventDefinition("presentation.message_critic", "presentation", "独立审查消息清晰度和重复", message_critic, execution_method="llm", timeout_seconds=900),
    EventDefinition("presentation.message_deduplicate", "presentation", "抑制同一结论的重复用户消息", message_deduplicate),
    EventDefinition("presentation.report_outline", "presentation", "按项目领域设计报告叙事和真实可视化", report_outline, execution_method="llm"),
    EventDefinition("presentation.report_decide", "presentation", "按任务复杂度决策呈现档位与是否生成报告", report_decide, execution_method="llm"),
    EventDefinition("presentation.report_materialize", "presentation", "确定性汇总报告证据源与运行总结", report_materialize, reads_existing_artifact=True),
    EventDefinition("presentation.report_finalize", "presentation", "收尾：质量自检+消息文案+挑消息图", report_finalize, execution_method="llm"),
    EventDefinition("presentation.run_summary_collect", "presentation", "从源 Job 生成结果总结和运行总结产物", run_summary_collect, produces_artifact=True),
    EventDefinition("presentation.flow_graph_project", "presentation", "从真实运行日志构建 Event/Flow 图数据", flow_graph_build, produces_artifact=True),
    EventDefinition("visualization.flow_graph_render", "visualization", "将真实 Event/Flow 图数据渲染为附录图片", flow_graph_render, produces_artifact=True),
    EventDefinition("visualization.flow_graph_verify", "visualization", "核验运行图节点和渲染产物", flow_graph_verify, reads_existing_artifact=True),
    EventDefinition("presentation.summary_message_compose", "presentation", "从总结产物形成最终交付消息", summary_message_compose),
    EventDefinition("presentation.report_sources_collect", "presentation", "收集并核验报告真实证据源", report_sources_collect, reads_existing_artifact=True),
    EventDefinition("presentation.visual_plan", "presentation", "规划领域相关而非装饰性的可视化", visual_plan, execution_method="llm"),
    EventDefinition("presentation.visual_generate", "presentation", "接纳领域 Event 真实生成的图片", visual_generate, reads_existing_artifact=True),
    EventDefinition("presentation.report_draft", "presentation", "撰写非模板化中文领域报告", report_draft, execution_method="llm", produces_artifact=True),
    EventDefinition("presentation.claim_verify", "presentation", "逐条核验报告主张和证据", claim_verify, execution_method="llm", timeout_seconds=150),
    EventDefinition("presentation.pdf_render", "presentation", "以中文字体和领域图片渲染 PDF", pdf_render, produces_artifact=True),
    EventDefinition("presentation.pdf_quality_review", "presentation", "交付前检查 PDF 文件和排版证据", pdf_quality_review, reads_existing_artifact=True),
]
