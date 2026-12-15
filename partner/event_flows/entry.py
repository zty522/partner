"""Unified entry flows: real direct_answer and computer_use Event Flows.

``direct_answer`` v1.4.0: one pre-registered reply from the entry decision,
deterministic compose + send + delivery_verify (0 additional model calls).

``computer_use`` v1.0.0: deterministic prepare/plan -> AgentLoop + computer_use
tool chain (approval/bridge/audit stay in the CUA service) -> verify ->
deterministic compose -> send -> delivery_verify.  When CUA is disabled the
flow returns a deterministic notice, executes no action, and still completes
through the same run_log/bubble path.
"""
from __future__ import annotations

from partner.event_fabric.flows import EventFlowDefinition as Flow, FlowNode as Node


DIRECT_ANSWER_V1_4 = Flow(
    "direct_answer",
    "1.4.0",
    (
        Node("compose", "interaction.entry_reply"),
        Node("send", "delivery.send_text", ("compose",)),
        Node("delivery_verify", "delivery.verify", ("send",)),
    ),
    "Direct answer as a real flow: reuse the entry reply, deterministic compose/send/verify (0 extra model calls).",
)

COMPUTER_USE_V1 = Flow(
    "computer_use",
    "1.0.0",
    (
        Node("understand", "computer_use.prepare"),
        Node("plan", "computer_use.plan", ("understand",)),
        Node("computer_use", "computer_use.run", ("plan",)),
        Node("verify", "computer_use.verify", ("computer_use",)),
        Node("compose", "computer_use.compose", ("verify",)),
        Node("send", "delivery.send_text", ("compose",)),
        Node("delivery_verify", "delivery.verify", ("send",)),
    ),
    "Computer use as a real flow: CUA session binding, approval/bridge actions, verify, deterministic compose and delivery.",
)

DEFINITIONS = (DIRECT_ANSWER_V1_4, COMPUTER_USE_V1)
