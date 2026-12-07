"""Canonical flows for user work and the three distinct learning lines."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from partner.event_fabric.flows import EventFlowDefinition as Flow, FlowNode as Node


INTENT_FLOW = Flow("intent", "1.0.0", (
    Node("observe", "interaction.intent_observe"),
    Node("counter_read", "interaction.intent_counter_read", ("observe",)),
    Node("synthesize", "interaction.intent_synthesize", ("counter_read",)),
), "Three-pass intent understanding; route, dispatch_target and warm_reply live in synthesize output.")

#: The previous topology, kept resolvable for requests already pinned to 1.0.0.
DIRECT_ANSWER_V1 = Flow("direct_answer", "1.0.0", (
    Node("understand_1", "interaction.intent_observe"),
    Node("understand_2", "interaction.intent_counter_read", ("understand_1",)),
    Node("understand_3", "interaction.intent_synthesize", ("understand_2",)),
    Node("answer", "interaction.direct_answer", ("understand_3",)),
    Node("compose", "presentation.message_compose", ("answer",)),
    Node("critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("critic",)),
    Node("send", "delivery.send_text", ("deduplicate",)),
    Node("verify", "delivery.verify", ("send",)),
), "Simple answer with three-pass understanding and verified delivery.")

# 1.1.0 adds one node: once the message is understood, the commitment kernel
# records a BetRecord for it.  It is record-only -- no action, no LLM, no project
# work -- so the flow still answers the message exactly as before.
DIRECT_ANSWER_V1_1 = Flow("direct_answer", "1.1.0", (
    Node("understand_1", "interaction.intent_observe"),
    Node("understand_2", "interaction.intent_counter_read", ("understand_1",)),
    Node("understand_3", "interaction.intent_synthesize", ("understand_2",)),
    Node("commitment", "commitment.bet_record", ("understand_3",)),
    Node("answer", "interaction.direct_answer", ("understand_3",)),
    Node("compose", "presentation.message_compose", ("answer",)),
    Node("critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("critic",)),
    Node("send", "delivery.send_text", ("deduplicate",)),
    Node("verify", "delivery.verify", ("send",)),
), "Answer plus a recorded commitment BetRecord for the triggering message.")

# 1.2.0 adds the execution half: the recorded bet is run to a terminal state with a
# bounded, deterministic action, an independently measured baseline and a machine
# settlement.  Still no project work and no LLM.
CONTENT_READ_REPLY = Flow("content_read_reply", "1.1.0", (
    Node("recall", "notes.recall"),
    Node("retrieve", "active_learning.source_retrieve", ("recall",)),
    Node("read", "active_learning.source_read", ("retrieve",)),
    Node("synthesize", "active_learning.synthesize", ("read",)),
    Node("judge", "notes.judge", ("synthesize",)),
    Node("report", "presentation.report_outline", ("judge",)),
    Node("draft", "presentation.report_draft", ("report",)),
    Node("render", "presentation.pdf_render", ("draft",)),
    Node("quality", "presentation.pdf_quality_review", ("render",)),
    Node("compose", "presentation.message_compose", ("judge",)),
    Node("critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("critic",)),
    Node("send", "delivery.send_text", ("deduplicate",)),
    Node("verify", "delivery.verify", ("send",)),
    Node("send_pdf", "delivery.send_pdf", ("quality",)),
    Node("pdf_settle", "cycle.delivery_settle", ("send_pdf",)),
    Node("promote", "notes.promote", ("pdf_settle",), optional=True,
         parameters={"evidence_sources": ["synthesize", "verify", "judge"]}),
), "Read a user-supplied external link, answer the user about its content, "
   "attach a user-readable PDF report, record learnable points into the "
   "unified note store (judge: act-now / record / dismiss), and promote "
   "open notes against this round's evidence. "
   "Soft-orchestrated: the LLM may adjust the remaining graph at runtime "
   "against the shared Event pool.",
   soft_orchestrated=True)

DIRECT_ANSWER = Flow("direct_answer", "1.2.0", (
    Node("understand_1", "interaction.intent_observe"),
    Node("understand_2", "interaction.intent_counter_read", ("understand_1",)),
    Node("understand_3", "interaction.intent_synthesize", ("understand_2",)),
    # The recall node runs before the bet is frozen: same-class past settlements become a
    # prior the record node is obliged to consume.  The reconcile node runs before the
    # send: the settlement, not the draft prose, is the source of truth for the reply.
    Node("experience_prior", "commitment.prior_recall", ("understand_3",)),
    Node("commitment", "commitment.bet_record", ("experience_prior",)),
    Node("commitment_execute", "commitment.bet_execute", ("commitment",)),
    Node("answer", "interaction.direct_answer", ("understand_3",)),
    Node("compose", "presentation.message_compose", ("answer",)),
    Node("critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("critic",)),
    Node("commitment_reconcile", "commitment.reply_reconcile", ("deduplicate",)),
    Node("send", "delivery.send_text", ("commitment_reconcile",)),
    Node("verify", "delivery.verify", ("send",)),
), "Answer plus a recorded and machine-settled commitment bet for the message.")

# 1.3.0 意图审议合并（2026-10-19）：understand_1/2/3 三遍 → 单节点（同 project_iteration v3.3.0）。
_da33_nodes: list[Any] = []
for _node in DIRECT_ANSWER.nodes:
    if _node.node_id == 'understand_1':
        _da33_nodes.append(Node('understand', 'interaction.intent_synthesize'))
    elif _node.node_id in ('understand_2', 'understand_3'):
        continue
    else:
        _deps = tuple(
            ('understand' if d in ('understand_1', 'understand_2', 'understand_3') else d)
            for d in _node.depends_on)
        _da33_nodes.append(replace(_node, depends_on=_deps)
                          if _deps != _node.depends_on else _node)
DIRECT_ANSWER = replace(
    DIRECT_ANSWER, version="1.3.0", nodes=tuple(_da33_nodes),
    description="Answer plus a recorded and machine-settled commitment bet for the message. "
                "v1.3.0: understand_1/2/3 三遍 LLM 审议合并为单节点（intent_contract 直接采用，0 LLM）。")


PROJECT_ITERATION_V2_5 = Flow("project_iteration", "2.5.0", (
    Node("understand_1", "interaction.intent_observe"),
    Node("understand_2", "interaction.intent_counter_read", ("understand_1",)),
    Node("understand_3", "interaction.intent_synthesize", ("understand_2",)),
    # The router picks between direct_answer and project_iteration by intent, so the
    # commitment nodes live in both: the kernel must be reachable whichever flow the
    # instance's own routing chooses.  Both nodes are bounded, deterministic and
    # isolated -- they perform no project work and call no LLM.
    # The recall node runs before the bet is frozen: same-class past settlements become a
    # prior the record node is obliged to consume.  The reconcile node runs before the
    # send: the settlement, not the draft prose, is the source of truth for the reply.
    Node("experience_prior", "commitment.prior_recall", ("understand_3",)),
    Node("commitment", "commitment.bet_record", ("experience_prior",)),
    Node("commitment_execute", "commitment.bet_execute", ("commitment",)),
    Node("recall", "memory.context_recall", ("understand_3",)),
    Node("pre_iteration_reflect", "evolution.pre_iteration_reflect", ("recall",), optional=True),
    Node("inspect", "project.state_inspect", ("pre_iteration_reflect", "recall")),
    Node("plan", "project.plan_propose", ("inspect",)),
    Node("execute", "project.action_execute", ("plan",), continue_on_failure=True),
    Node("verify", "project.outcome_verify", ("execute",)),
    Node("reflect", "project.outcome_reflect", ("verify",)),
    Node("reflect_to_evolve", "evolution.reflect_to_evolve", ("reflect",), optional=True),
    Node("remember", "memory.lesson_extract", ("reflect",), optional=True),
    Node("route", "selector.assess_next", ("remember",)),
    Node("continuation", "project.continuation_propose", ("route",), when_route="continue_project", optional=True),
    Node("notify", "presentation.notification_decide", ("continuation",)),
    Node("compose", "presentation.message_compose", ("notify",)),
    Node("message_critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("message_critic",)),
    Node("commitment_reconcile", "commitment.reply_reconcile", ("deduplicate",)),
    Node("channel", "delivery.channel_route", ("commitment_reconcile",)),
    Node("send", "delivery.send_text", ("channel",)),
    Node("delivery_verify", "delivery.verify", ("send",)),
), "One falsifiable project step; learning/evolution are inserted only when evidence calls for them.")


PROJECT_ITERATION = Flow("project_iteration", "3.0.0", (
    Node("understand_1", "interaction.intent_observe"),
    Node("understand_2", "interaction.intent_counter_read", ("understand_1",)),
    Node("understand_3", "interaction.intent_synthesize", ("understand_2",)),
    Node("experience_prior", "commitment.prior_recall", ("understand_3",)),
    Node("commitment", "commitment.bet_record", ("experience_prior",)),
    Node("commitment_execute", "commitment.bet_execute", ("commitment",)),
    Node("recall", "memory.context_recall", ("understand_3",)),
    Node("notes_recall", "notes.recall", ("understand_3",)),
    # (2026-10-24 问题64) pre_iteration_reflect 临时移除：它是可选的进化
    # 反思节点（一次 LLM 调用 ~8min），在 14b 纯 CPU + 1h 窗口约束下必须
    # 让位给核心链路。inspect 直接消费 recall/notes_recall；等 1h e2e 达标
    # 后再以"更低预算/可选恢复"方式接回。
    Node("inspect", "project.state_inspect", ("recall", "notes_recall")),
    # The domain LLM proposes and attacks a finite candidate set.  Core v1 then
    # predicts and judges in shadow before freezing the domain's final choice.
    Node("plan", "project.plan_propose", ("inspect",)),
    Node("core_state", "core.state_build", ("plan",), parameters={"domain": "project"}),
    # v5 冻结模块剔除（2026-10-18）：世界模型 latent_forecast / JEV jev_evaluate 已冻结不开发
    Node("core_commit", "core.commitment_freeze", ("core_state",)),
    Node("execute", "project.action_execute", ("core_commit",), continue_on_failure=True),
    Node("verify", "project.outcome_verify", ("execute",)),
    Node("reflect", "project.outcome_reflect", ("verify",)),
    Node("core_settlement", "core.settlement", ("reflect",),
         parameters={"evaluated_node": "verify"}),
    Node("reflect_to_evolve", "evolution.reflect_to_evolve", ("reflect",), optional=True),
    Node("remember", "memory.lesson_extract", ("reflect",), optional=True),
    Node("route", "core.route_next", ("remember", "core_settlement")),
    Node("continuation", "project.continuation_propose", ("route",),
         when_route="continue_project", optional=True),
    Node("notify", "presentation.notification_decide", ("continuation",)),
    Node("compose", "presentation.message_compose", ("notify",)),
    Node("message_critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("message_critic",)),
    Node("commitment_reconcile", "commitment.reply_reconcile", ("deduplicate",)),
    Node("channel", "delivery.channel_route", ("commitment_reconcile",)),
    Node("send", "delivery.send_text", ("channel",)),
    Node("delivery_verify", "delivery.verify", ("send",)),
    Node("promote", "notes.promote", ("delivery_verify",), optional=True,
         parameters={"evidence_sources": ["verify", "reflect", "core_settlement"]}),
), "Core v1 project spine: propose, forecast, typed judgment, freeze, execute, settle and route. "
   "Soft-orchestrated: the LLM may adjust the remaining graph at runtime against the shared Event pool.",
   soft_orchestrated=True)
PROJECT_ITERATION_V3_0 = PROJECT_ITERATION  # 3.0.0 保留供已 pin 请求恢复
# v3.1.0 轮级规划：round_plan 插入 understand_3 之后（与 recall/notes_recall 并行，
# 位于 notification gate 之前，避免自动升版逻辑对其附加 when_output 门控）
_v31_nodes: list[Any] = []
for _node in PROJECT_ITERATION_V3_0.nodes:
    _v31_nodes.append(_node)
    if _node.node_id == 'understand_3':
        _v31_nodes.append(Node('round_plan', 'supervise.round_plan', ('understand_3',),
                               parameters={'inject': True}))
PROJECT_ITERATION_V3_1 = replace(
    PROJECT_ITERATION_V3_0, version="3.1.0",
    nodes=tuple(_v31_nodes),
    description="Core v1 project spine: propose, forecast, typed judgment, freeze, execute, settle and route. "
                "v3.1.0: 新增轮级规划节点 round_plan（读完整 notes，LLM 规划本轮 flow 组合并落盘本轮预期文档，"
                "供外层 Supervisor 对照；后续规划/执行 event 只读结构化上下文）。"
                "Soft-orchestrated: the LLM may adjust the remaining graph at runtime against the shared Event pool.",
    soft_orchestrated=True)

# v3.2.0 收尾交付决策：route 之后新增 report_decision 节点（LLM 依据用户请求、
# 本轮真实结果质量与用户偏好判断是否生成 PDF 报告；PDF 为独立 flow，由 worker
# 读取本节点输出后启动，不再由固定 report_policy 决定）。continuation 顺延依赖它，
# 保证决策先于后续消息链。
_v32_nodes: list[Any] = []
for _node in PROJECT_ITERATION_V3_1.nodes:
    _v32_nodes.append(_node)
    if _node.node_id == 'route':
        _v32_nodes.append(Node('report_decision', 'cycle.report_decision', ('route',)))
PROJECT_ITERATION = replace(
    PROJECT_ITERATION_V3_1, version="3.2.0",
    nodes=tuple(
        Node('continuation', 'project.continuation_propose', ('report_decision',),
             when_route="continue_project", optional=True)
        if _node.node_id == 'continuation' else _node
        for _node in _v32_nodes
    ),
    description="Core v1 project spine: propose, forecast, typed judgment, freeze, execute, settle and route. "
                "v3.1.0: 新增轮级规划节点 round_plan。"
                "v3.2.0: 收尾新增 report_decision 节点（LLM 判断本轮是否需要生成 PDF 报告；"
                "PDF 为独立 flow，由 worker 按决策启动，不再由固定 report_policy 决定）。"
                "Soft-orchestrated: the LLM may adjust the remaining graph at runtime against the shared Event pool.",
    soft_orchestrated=True)

# v3.3.0 意图审议合并（2026-10-19）：understand_1/2/3 三遍 LLM 审议合并为
# 单 understand 节点（interaction.intent_synthesize）。message_agent 已在消息
# 线程产出 intent_contract，synthesize 直接采用（0 LLM）；无 contract 时也
# 只跑一次 synthesize 而不是三遍。前置耗时从 ~4.5-10.5min 降到 ~1-2min。
_v33_nodes: list[Any] = []
for _node in PROJECT_ITERATION.nodes:
    if _node.node_id == 'understand_1':
        _v33_nodes.append(Node('understand', 'interaction.intent_synthesize'))
    elif _node.node_id in ('understand_2', 'understand_3'):
        continue
    else:
        _deps = tuple(
            ('understand' if d in ('understand_1', 'understand_2', 'understand_3') else d)
            for d in _node.depends_on)
        _v33_nodes.append(replace(_node, depends_on=_deps)
                          if _deps != _node.depends_on else _node)
PROJECT_ITERATION = replace(
    PROJECT_ITERATION, version="3.3.0", nodes=tuple(_v33_nodes),
    description="Core v1 project spine: propose, forecast, typed judgment, freeze, execute, settle and route. "
                "v3.1.0: round_plan。v3.2.0: report_decision。"
                "v3.3.0: understand_1/2/3 三遍 LLM 审议合并为单节点（intent_contract 直接采用，0 LLM）。"
                "Soft-orchestrated: the LLM may adjust the remaining graph at runtime against the shared Event pool.",
    soft_orchestrated=True)
PROJECT_ITERATION_V3_3 = PROJECT_ITERATION

# v3.4.0 调研必带检索（2026-10-20）：execute 守卫要求"需要外部文献的目标必须
# 有 source_retrieve 产出语料"，但 flow 节点图里没有检索节点 → 调研类任务
# execute 必被拦（job_7fb3aaf76200402b execute 100ms 拒绝、无产出、整轮失败）。
# 在 core_commit 之后、execute 之前串行插入 source_retrieve 节点：
#   - execute 的 depends_on 改为 ('source_retrieve',)，保证检索先行、execute
#     能读到语料（否则两者并行，execute 读不到 source_retrieve 输出又被拦）；
#   - optional + continue_on_failure：检索失败不阻断主链，execute 照常推进；
#   - source_retrieve 内部已做快速短路：目标无检索意图且无 user_sources 时
#     立即返回空结果，非调研任务不空跑 LLM。
_v34_nodes: list[Any] = []
for _node in PROJECT_ITERATION.nodes:
    if _node.node_id == 'core_commit':
        _v34_nodes.append(_node)
        _v34_nodes.append(Node('source_retrieve', 'active_learning.source_retrieve',
                               ('core_commit',), optional=True, continue_on_failure=True))
    elif _node.node_id == 'execute':
        _v34_nodes.append(replace(_node, depends_on=('source_retrieve',)))
    elif _node.node_id == 'message_critic':
        # message_critic 是质量门不是门禁：审查不过时降级直投原始消息
        # （presentation.py v13 fix），节点 failed 不应拖垮整个 job。
        _v34_nodes.append(replace(_node, continue_on_failure=True))
    else:
        _v34_nodes.append(_node)
PROJECT_ITERATION = replace(
    PROJECT_ITERATION, version="3.4.0", nodes=tuple(_v34_nodes),
    description="Core v1 project spine: propose, forecast, typed judgment, freeze, execute, settle and route. "
                "v3.1.0: round_plan。v3.2.0: report_decision。v3.3.0: understand 单节点。"
                "v3.4.0: execute 前强制串行 source_retrieve（调研类任务必带真实检索，"
                "否则 execute 无输入源被守卫拦截；非调研任务快速短路不空跑）。"
                "Soft-orchestrated: the LLM may adjust the remaining graph at runtime against the shared Event pool.",
    soft_orchestrated=True)
PROJECT_ITERATION_V3_4 = PROJECT_ITERATION


ACTIVE_LEARNING_V1 = Flow("active_learning", "1.0.0", (
    Node("recall", "memory.context_recall"),
    Node("question", "active_learning.question_formulate", ("recall",)),
    Node("source_plan", "active_learning.source_plan", ("question",)),
    Node("retrieve", "active_learning.source_retrieve", ("source_plan",)),
    Node("read", "active_learning.source_read", ("retrieve",)),
    Node("crosscheck", "active_learning.claim_crosscheck", ("read",)),
    Node("synthesize", "active_learning.synthesize", ("crosscheck",)),
    Node("adoption", "active_learning.adoption_candidate", ("synthesize",)),
    Node("matched", "active_learning.matched_verify", ("adoption",)),
    Node("remember", "memory.belief_update", ("matched",)),
    Node("resume", "selector.assess_next", ("remember",)),
), "External knowledge acquisition with source and claim-level verification.")


ACTIVE_LEARNING_V2 = Flow("active_learning", "2.0.0", (
    Node("recall", "memory.context_recall"),
    Node("notes_recall", "notes.recall", ("recall",)),
    Node("question", "active_learning.question_formulate", ("notes_recall",)),
    Node("source_plan", "active_learning.source_plan", ("question",)),
    Node("retrieve", "active_learning.source_retrieve", ("source_plan",)),
    Node("read", "active_learning.source_read", ("retrieve",)),
    Node("crosscheck", "active_learning.claim_crosscheck", ("read",)),
    Node("synthesize", "active_learning.synthesize", ("crosscheck",)),
    Node("adoption", "active_learning.adoption_candidate", ("synthesize",)),
    Node("core_state", "core.state_build", ("adoption",), parameters={"domain": "active_learning"}),
    # v5 冻结模块剔除（2026-10-18）：世界模型 latent_forecast / JEV jev_evaluate 已冻结不开发
    Node("core_commit", "core.commitment_freeze", ("core_state",)),
    Node("matched", "active_learning.matched_verify", ("core_commit",)),
    Node("core_settlement", "core.settlement", ("matched",),
         parameters={"evaluated_node": "matched"}),
    Node("remember", "memory.belief_update", ("matched", "core_settlement")),
    Node("resume", "core.route_next", ("remember", "core_settlement")),
), "Core v1 active learning: verified sources become a frozen adoption experiment and settlement.")


# 历史版本 2.1.0（钉死）
ACTIVE_LEARNING_V2_1 = Flow("active_learning", "2.1.0", (
    *ACTIVE_LEARNING_V2.nodes[:-2],
    Node("handoff", "active_learning.handoff_freeze", ("core_settlement", "adoption", "read", "retrieve")),
    Node("remember", "memory.belief_update", ("handoff", "core_settlement")),
    Node("resume", "core.route_next", ("remember", "core_settlement")),
), "Source-grounded learning freezes a candidate handoff; downstream project execution must prove improvement.")

# 新版本 2.2.0：在 read 后插入 transfer_mapping；synthesize 后插入 notes.judge；
# handoff 后新增用户汇报（learning_report → delivery.send_text）与真实落地路由（active_learning.route_next）
ACTIVE_LEARNING = Flow("active_learning", "2.2.0", (
    *ACTIVE_LEARNING_V2.nodes[:-2],
    Node("transfer_mapping", "active_learning.transfer_mapping", ("read",)),
    Node("judge", "notes.judge", ("synthesize",)),
    Node("handoff", "active_learning.handoff_freeze", ("core_settlement", "adoption", "read", "retrieve", "transfer_mapping")),
    Node("report", "active_learning.learning_report", ("handoff",)),
    Node("send", "delivery.send_text", ("report",),
         parameters={"prepend_status": False}),
    Node("remember", "memory.belief_update", ("handoff", "core_settlement")),
    Node("promote", "notes.promote", ("remember",), optional=True,
         parameters={"evidence_sources": ["matched", "core_settlement", "judge"]}),
    Node("resume", "active_learning.route_next", ("remember", "core_settlement", "handoff")),
), "Source-grounded learning with transfer mapping to executable project actions; freezes a candidate handoff with concrete action plan, reports to the user, and routes the frozen handoff into a real downstream project round for verified improvement.")



SELF_EVOLUTION_V1 = Flow("self_evolution", "1.0.0", (
    Node("observe", "self_evolution.issue_observe"),
    Node("diagnose", "self_evolution.issue_diagnose", ("observe",)),
    Node("candidate", "self_evolution.candidate_propose", ("diagnose",)),
    Node("critic", "self_evolution.candidate_critic", ("candidate",)),
    Node("isolate", "self_evolution.candidate_isolate", ("critic",)),
    Node("baseline", "self_evolution.baseline_execute", ("isolate",)),
    Node("candidate_run", "self_evolution.candidate_execute", ("baseline",)),
    Node("compare", "self_evolution.matched_compare", ("candidate_run",)),
    Node("decision", "self_evolution.promotion_decide", ("compare",)),
    Node("habit", "memory.habit_propose", ("decision",), optional=True),
    Node("resume", "selector.assess_next", ("habit",)),
), "Partner-internal mechanism improvement with isolated matched evidence and rollback.")


SELF_EVOLUTION = Flow("self_evolution", "2.0.0", (
    Node("observe", "self_evolution.issue_observe"),
    Node("diagnose", "self_evolution.issue_diagnose", ("observe",)),
    Node("candidate", "self_evolution.candidate_propose", ("diagnose",)),
    Node("critic", "self_evolution.candidate_critic", ("candidate",)),
    Node("core_state", "core.state_build", ("critic",), parameters={"domain": "self_evolution"}),
    # v5 冻结模块剔除（2026-10-18）：世界模型 latent_forecast / JEV jev_evaluate 已冻结不开发
    Node("core_commit", "core.commitment_freeze", ("core_state",)),
    Node("isolate", "self_evolution.candidate_isolate", ("core_commit",)),
    Node("baseline", "self_evolution.baseline_execute", ("isolate",)),
    Node("candidate_run", "self_evolution.candidate_execute", ("baseline",)),
    Node("compare", "self_evolution.matched_compare", ("candidate_run",)),
    Node("decision", "self_evolution.promotion_decide", ("compare",)),
    Node("notes_sync", "notes.evolution_sync", ("decision",),
         parameters={"decision_node": "decision"}),
    Node("core_settlement", "core.settlement", ("decision",),
         parameters={"evaluated_node": "decision"}),
    Node("habit", "memory.habit_propose", ("decision", "core_settlement"), optional=True),
    Node("promote", "notes.promote", ("notes_sync",), optional=True,
         parameters={"evidence_sources": ["decision", "compare", "core_settlement"]}),
    Node("resume", "core.route_next", ("habit", "promote", "core_settlement")),
), "Core v1 self-evolution: reproducible mechanism issue, isolated candidate, matched settlement; decisions sync to the note ledger and open notes are promoted against this round's evidence.")


MESSAGE_DELIVERY = Flow("message_delivery", "1.0.0", (
    Node("decide", "presentation.notification_decide"),
    Node("recall", "memory.context_recall", ("decide",)),
    Node("compose", "presentation.message_compose", ("recall",)),
    Node("critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("critic",)),
    Node("route", "delivery.channel_route", ("deduplicate",)),
    Node("send", "delivery.send_text", ("route",)),
    Node("verify", "delivery.verify", ("send",)),
), "Natural, non-repetitive milestone messaging with channel acknowledgment.")


PDF_REPORT = Flow("pdf_report", "1.0.0", (
    Node("decide", "presentation.report_decide"),
    Node("sources", "presentation.report_sources_collect", ("decide",)),
    Node("outline", "presentation.report_outline", ("sources",)),
    Node("visual_plan", "presentation.visual_plan", ("outline",), continue_on_failure=True),
    Node("visuals", "presentation.visual_generate", ("visual_plan",), continue_on_failure=True),
    Node("draft", "presentation.report_draft", ("visuals",), continue_on_failure=True),
    Node("claims", "presentation.claim_verify", ("draft",), optional=True, continue_on_failure=True),
    Node("render", "presentation.pdf_render", ("claims", "draft")),
    Node("quality", "presentation.pdf_quality_review", ("render",)),
    Node("send", "delivery.send_pdf", ("quality", "render")),
    Node("verify", "delivery.verify", ("send",)),
), "Domain-specific Chinese PDF with real project visuals and claim verification.")

PDF_REPORT_REVISION = Flow("pdf_report_revision", "1.0.0", (
    Node("sources", "presentation.report_sources_collect"),
    Node("draft", "presentation.report_draft", ("sources",)),
    Node("claims", "presentation.claim_verify", ("draft",)),
    Node("render", "presentation.pdf_render", ("claims", "draft")),
    Node("quality", "presentation.pdf_quality_review", ("render",)),
    Node("send", "delivery.send_pdf", ("quality", "render")),
    Node("verify", "delivery.verify", ("send",)),
), "Revise an existing report against explicit review feedback, then reverify and deliver.")

PDF_REPORT_REISSUE = Flow("pdf_report_reissue", "1.0.0", (
    Node("sources", "presentation.report_sources_collect"),
    Node("claims", "presentation.claim_verify", ("sources",)),
    Node("render", "presentation.pdf_render", ("claims",)),
    Node("quality", "presentation.pdf_quality_review", ("render",)),
    Node("send", "delivery.send_pdf", ("quality", "render")),
    Node("verify", "delivery.verify", ("send",)),
), "Recheck and render an existing report after a formatting repair, preserving prior files.")


ASPECT_ITERATION_REFLECTION = Flow("aspect_iteration_reflection", "1.0.0", (
    Node("observe", "evolution.aspect_observe", parameters={"aspect": "iteration"}),
    Node("counter_read", "evolution.aspect_counter_read", ("observe",), parameters={"aspect": "iteration"}),
    Node("synthesize", "evolution.aspect_synthesize", ("counter_read",), parameters={"aspect": "iteration"}),
    Node("emit", "evolution.aspect_emit", ("synthesize",), parameters={"aspect": "iteration"}),
), "Three-pass reflection over the iteration aspect (every round).")


ASPECT_INTENT_REFLECTION = Flow("aspect_intent_reflection", "1.0.0", (
    Node("observe", "evolution.aspect_observe", parameters={"aspect": "intent"}),
    Node("counter_read", "evolution.aspect_counter_read", ("observe",), parameters={"aspect": "intent"}),
    Node("synthesize", "evolution.aspect_synthesize", ("counter_read",), parameters={"aspect": "intent"}),
    Node("emit", "evolution.aspect_emit", ("synthesize",), parameters={"aspect": "intent"}),
), "Reflection over the intent-routing aspect.")


ASPECT_MESSAGE_REFLECTION = Flow("aspect_message_reflection", "1.0.0", (
    Node("observe", "evolution.aspect_observe", parameters={"aspect": "message"}),
    Node("counter_read", "evolution.aspect_counter_read", ("observe",), parameters={"aspect": "message"}),
    Node("synthesize", "evolution.aspect_synthesize", ("counter_read",), parameters={"aspect": "message"}),
    Node("emit", "evolution.aspect_emit", ("synthesize",), parameters={"aspect": "message"}),
), "Reflection over the user-message aspect.")


ASPECT_PDF_REPORT_REFLECTION = Flow("aspect_pdf_report_reflection", "1.0.0", (
    Node("observe", "evolution.aspect_observe", parameters={"aspect": "pdf_report"}),
    Node("counter_read", "evolution.aspect_counter_read", ("observe",), parameters={"aspect": "pdf_report"}),
    Node("synthesize", "evolution.aspect_synthesize", ("counter_read",), parameters={"aspect": "pdf_report"}),
    Node("emit", "evolution.aspect_emit", ("synthesize",), parameters={"aspect": "pdf_report"}),
), "Reflection over the PDF report aspect.")


ASPECT_EVENT_FLOW_REFLECTION = Flow("aspect_event_flow_reflection", "1.0.0", (
    Node("observe", "evolution.aspect_observe", parameters={"aspect": "event_flow"}),
    Node("counter_read", "evolution.aspect_counter_read", ("observe",), parameters={"aspect": "event_flow"}),
    Node("synthesize", "evolution.aspect_synthesize", ("counter_read",), parameters={"aspect": "event_flow"}),
    Node("emit", "evolution.aspect_emit", ("synthesize",), parameters={"aspect": "event_flow"}),
), "Reflection over the event-flow / shared-worker aspect.")


NEW_PROJECT = Flow("new_project", "1.1.0", (
    Node("understand_1", "interaction.intent_observe"),
    Node("understand_2", "interaction.intent_counter_read", ("understand_1",)),
    Node("understand_3", "interaction.intent_synthesize", ("understand_2",)),
    Node("init", "interaction.project_init", ("understand_3",)),
    Node("route", "selector.assess_next", ("init",)),
    Node("continuation", "project.continuation_propose", ("route",), when_route="continue_project", optional=True),
    Node("notify", "presentation.notification_decide", ("continuation",)),
    Node("compose", "presentation.message_compose", ("notify",)),
    Node("critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("critic",)),
    Node("channel", "delivery.channel_route", ("deduplicate",)),
    Node("send", "delivery.send_text", ("channel",)),
    Node("verify", "delivery.verify", ("send",)),
), "Create project from understood intent, then assess remaining user work before notifying and continuing.")
# 1.2.0 意图审议合并（2026-10-19）：understand_1/2/3 → 单节点。
_np12_nodes: list[Any] = []
for _node in NEW_PROJECT.nodes:
    if _node.node_id == 'understand_1':
        _np12_nodes.append(Node('understand', 'interaction.intent_synthesize'))
    elif _node.node_id in ('understand_2', 'understand_3'):
        continue
    else:
        _deps = tuple(
            ('understand' if d in ('understand_1', 'understand_2', 'understand_3') else d)
            for d in _node.depends_on)
        _np12_nodes.append(replace(_node, depends_on=_deps)
                          if _deps != _node.depends_on else _node)
NEW_PROJECT = replace(
    NEW_PROJECT, version="1.2.0", nodes=tuple(_np12_nodes),
    description="Create project from understood intent, then assess remaining user work before notifying and continuing. "
                "v1.2.0: understand_1/2/3 三遍 LLM 审议合并为单节点（intent_contract 直接采用，0 LLM）。")

XHS_AUTHORING = Flow("xhs_authoring", "1.1.0", (
    Node("account", "social.xhs_account_observe", continue_on_failure=True),
    Node("history", "social.xhs_history_read", ("account",), continue_on_failure=True),
    Node("style", "social.xhs_style_infer", ("history",), continue_on_failure=True),
    Node("draft", "social.xhs_draft_compose", ("style",), continue_on_failure=True),
    Node("media", "social.xhs_media_prepare", ("draft",), continue_on_failure=True),
    Node("verify", "social.xhs_draft_verify", ("media",), continue_on_failure=True),
    Node("publish", "social.xhs_publish", ("verify",), continue_on_failure=True),
    Node("receipt", "social.xhs_publish_verify", ("publish",), continue_on_failure=True),
    Node("notify", "presentation.notification_decide", ("receipt",)),
    Node("compose", "presentation.message_compose", ("notify",)),
    Node("message_critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("message_critic",)),
    Node("channel", "delivery.channel_route", ("deduplicate",)),
    Node("send", "delivery.send_text", ("channel",)),
    Node("delivery_verify", "delivery.verify", ("send",)),
), "Decomposed replacement for the old xhs_authoring workflow.")


VIDEO_LEARNING = Flow("browser_video_learning", "1.1.0", (
    Node("open", "social.video_open", continue_on_failure=True),
    Node("capture", "social.video_capture" , ("open",), continue_on_failure=True),
    Node("transcribe", "social.video_transcribe", ("capture",), continue_on_failure=True),
    Node("vision", "social.video_frames_describe", ("capture",), continue_on_failure=True),
    Node("align", "social.video_timeline_align", ("transcribe", "vision"), continue_on_failure=True),
    Node("synthesize", "social.video_knowledge_synthesize", ("align",), continue_on_failure=True),
    Node("verify", "social.video_learning_verify", ("synthesize",), continue_on_failure=True),
    Node("notify", "presentation.notification_decide", ("verify",)),
    Node("compose", "presentation.message_compose", ("notify",)),
    Node("message_critic", "presentation.message_critic", ("compose",)),
    Node("deduplicate", "presentation.message_deduplicate", ("message_critic",)),
    Node("channel", "delivery.channel_route", ("deduplicate",)),
    Node("send", "delivery.send_text", ("channel",)),
    Node("delivery_verify", "delivery.verify", ("send",)),
), "Backend Edge video learning with aligned audio, frames and source evidence.")

ACCEPTANCE_MINIMAL = Flow("acceptance_minimal_chain", "1.0.0", (
    Node("accept_echo", "acceptance.echo"),
), "Acceptance-only minimal task chain. Used to verify JobRepository claim/release path.")


DEFINITIONS = [CONTENT_READ_REPLY, DIRECT_ANSWER, PROJECT_ITERATION, ACTIVE_LEARNING, SELF_EVOLUTION,
               MESSAGE_DELIVERY, PDF_REPORT, PDF_REPORT_REVISION, PDF_REPORT_REISSUE,
               NEW_PROJECT, XHS_AUTHORING, VIDEO_LEARNING]

# Snapshot existing graph definitions before installing the illustrated delivery
# graph. Pinned historical requests continue to resolve their original topology.
from dataclasses import replace


def _notification_gated_version(flow, version):
    """Reconstruct a previously shipped notification-gated graph exactly."""
    gate = next((n.node_id for n in flow.nodes
                 if n.event_type == "presentation.notification_decide"), "")
    after = False
    nodes = []
    for node in flow.nodes:
        nodes.append(replace(node, when_output=gate + ".notify") if after else node)
        if node.node_id == gate:
            after = True
    return replace(flow, version=version, nodes=tuple(nodes))


PROJECT_ITERATION_V2_6 = _notification_gated_version(PROJECT_ITERATION_V2_5, "2.6.0")


LEGACY_PRESENTATION_FLOWS = tuple(DEFINITIONS) + (
    DIRECT_ANSWER_V1, DIRECT_ANSWER_V1_1, PROJECT_ITERATION_V2_5,
    PROJECT_ITERATION_V2_6, PROJECT_ITERATION_V3_0,
    ACTIVE_LEARNING_V1, ACTIVE_LEARNING_V2, SELF_EVOLUTION_V1,
    # The project_iteration entry above is captured *after* the commitment nodes were
    # added, so register the true pre-integration topology as well -- a request pinned
    # to 2.5.0 must resolve to the graph that was actually shipped under that version.
    # It is listed last so it wins for the same (name, version) key.
    replace(PROJECT_ITERATION_V2_5,
            nodes=tuple(_n for _n in PROJECT_ITERATION_V2_5.nodes
                        if _n.node_id not in {"commitment", "commitment_execute",
                                              "experience_prior",
                                              "commitment_reconcile"})),
)
_updated=[]
for _flow in DEFINITIONS:
    if _flow.name.startswith('pdf_report'):
        # (2026-10-29 阶段0 呈现重构) pdf flow 9 节点 / 4 次 LLM：
        #   decide(档位,1) → materialize(0,证据源+运行总结) →
        #   visual_plan(图规格,1) → visuals(0,绘图) → draft(正文+结构,1) →
        #   finalize(核验+消息文案+挑消息图,1) → render(0,嵌图渲染) →
        #   send(0,投递带图) → verify(0)
        # 原 15 节点 6 次 LLM（outline/claims/quality/compose/critic 并入）。
        # 档位机制：decide 输出 depth=simple|standard|deep，draft 按档位定
        # 详略、finalize 按档位定消息深度——不是强制模板，是让 LLM 按任务
        # 场合自选呈现深度。
        _nodes=[Node('decide','presentation.report_decide'),
            Node('materialize','presentation.report_materialize',('decide',)),
            Node('visual_plan','presentation.visual_plan',('materialize',), continue_on_failure=True),
            Node('visuals','visualization.render',('visual_plan',), continue_on_failure=True),
            Node('draft','presentation.report_draft',('visuals',), continue_on_failure=True),
            Node('finalize','presentation.report_finalize',('draft',)),
            Node('render','presentation.pdf_render',('finalize','draft')),
            Node('send','delivery.send_pdf',('render','finalize')),
            Node('verify','delivery.verify',('send',))]
        _flow=replace(_flow,version='2.2.0',nodes=tuple(_nodes))
    else:
        _gate=next((n.node_id for n in _flow.nodes if n.event_type=='presentation.notification_decide'),'')
        if _gate:
            _after=False; _nodes=[]
            for _node in _flow.nodes:
                _nodes.append(replace(_node,when_output=_gate+'.notify') if _after else _node)
                if _node.node_id==_gate: _after=True
            _major,_minor,_patch=_flow.version.split('.')
            _flow=replace(_flow,version=f'{_major}.{int(_minor)+1}.0',nodes=tuple(_nodes))
    _updated.append(_flow)
DEFINITIONS=_updated
DEFINITIONS.append(ACCEPTANCE_MINIMAL)
