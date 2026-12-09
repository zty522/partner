"""Quick-profile bounded action flow.

A quick turn is a single local action: understand the message, reuse the plan
already authored by the entry decision, execute it synchronously (no
BackgroundActions hand-off), verify the resulting business evidence, compose
the deterministic message and deliver it.  It deliberately omits the
reflection, settlement, self-evolution, learning and continuation nodes of
``project_iteration``.  Deep-profile requests keep using ``project_iteration``.
"""
from __future__ import annotations

from partner.event_fabric.flows import EventFlowDefinition as Flow, FlowNode as Node


QUICK_ACTION_V1 = Flow(
    "quick_action",
    "1.0.0",
    (
        Node("understand", "interaction.intent_synthesize"),
        Node("inspect", "project.state_inspect"),
        Node("plan", "project.plan_propose", ("understand", "inspect")),
        Node("execute", "project.action_execute", ("plan",), continue_on_failure=True),
        Node("verify", "project.outcome_verify", ("execute",)),
        Node("compose", "presentation.message_compose", ("verify",)),
        Node("send", "delivery.send_text", ("compose",)),
        Node("delivery_verify", "delivery.verify", ("send",)),
    ),
    "Bounded quick-profile turn: plan, one synchronous action, verify, compose, deliver.",
)


DEFINITIONS = (QUICK_ACTION_V1,)
