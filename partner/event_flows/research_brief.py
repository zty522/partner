"""Bounded research-brief flow.

A research request whose evidence is already present in the workspace (papers/,
external/, named files) is a single-pass evidence brief: resolve/read the local
sources, execute the workspace file contract, verify, compose, critique and
deliver.  It deliberately omits the project-iteration settlement / evolution /
promotion machinery, which is unrelated to a research deliverable and was the
main latency cost (agent_benchmark t3/t5: 305s/261s -> ~70-120s).

External/URL/arXiv research still uses project_iteration for now; this flow is
selected only when the request is research intent scoped to existing local
evidence.
"""
from __future__ import annotations

from partner.event_fabric.flows import EventFlowDefinition as Flow, FlowNode as Node


RESEARCH_BRIEF_V1 = Flow(
    "research_brief",
    "1.0.0",
    (
        Node("understand", "interaction.intent_synthesize"),
        Node("inspect", "project.state_inspect"),
        Node("research", "active_learning.source_retrieve", ("understand", "inspect")),
        Node("plan", "project.plan_propose", ("understand", "inspect", "research")),
        Node("execute", "project.action_execute", ("plan",), continue_on_failure=True,
             parameters={"inline_execute": True}),
        Node("verify", "project.outcome_verify", ("execute",)),
        Node("compose", "presentation.message_compose", ("verify",)),
        Node("critic", "presentation.message_critic", ("compose",)),
        Node("send", "delivery.send_text", ("critic",)),
        Node("delivery_verify", "delivery.verify", ("send",)),
    ),
    "Bounded research brief over local evidence: read, execute, verify, deliver.",
)


DEFINITIONS = (RESEARCH_BRIEF_V1,)
