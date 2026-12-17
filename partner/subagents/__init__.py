"""Partner-native asynchronous subagents + parent approval gate (P3, ADR 0120).

Public integration surface::

    from partner.subagents import SubagentManager, AgentLoopRunner

    manager = SubagentManager(workspace, runner=AgentLoopRunner(workspace))
    child = manager.spawn("Summarise the files in docs/", parent="parent",
                          parent_session_id="sess_...", parent_agent="lead")
    # parent keeps working; child finishes -> waiting_parent_approval
    approval = manager.list_approvals()[0]
    manager.decide(approval["approval_id"], True, actor="parent")

The web routes live in :mod:`partner.web.subagent_api` (registered by the app
factory); the parent tool bridge lives in :mod:`partner.subagents.tools`.

Subagents are Partner's own runtime only: ``AgentLoopRunner`` wraps the
existing ``AgentLoop`` + ``SessionLog`` + read-only ``ToolPipeline``.  No
DSH / Codex / Claude Code / ACP runtime is used.
"""

from .manager import SubagentManager, live_owner_ids, reset_live_owners
from .models import (
    ACTIVE_STATES,
    APPROVAL_STATES,
    READ_ONLY_TOOL_NAMES,
    SETTLED_STATES,
    STATES,
    ApprovalNotFound,
    ApprovalStateError,
    HumanApprovalRequired,
    RunnerResult,
    SubagentConfig,
    SubagentError,
    SubagentInterrupted,
    SubagentLimitError,
    SubagentNameError,
    SubagentNotFound,
    SubagentStateError,
    SubagentTask,
)
from .runner import AgentLoopRunner, RunControl, SUBAGENT_SYSTEM_PROMPT, SubagentRunner
from .store import SCHEMA_VERSION, SubagentStore

__all__ = [
    "ACTIVE_STATES",
    "APPROVAL_STATES",
    "AgentLoopRunner",
    "ApprovalNotFound",
    "ApprovalStateError",
    "HumanApprovalRequired",
    "READ_ONLY_TOOL_NAMES",
    "RunControl",
    "RunnerResult",
    "SCHEMA_VERSION",
    "SETTLED_STATES",
    "STATES",
    "SUBAGENT_SYSTEM_PROMPT",
    "SubagentConfig",
    "SubagentError",
    "SubagentInterrupted",
    "SubagentLimitError",
    "SubagentManager",
    "SubagentNameError",
    "SubagentNotFound",
    "SubagentRunner",
    "SubagentStateError",
    "SubagentStore",
    "SubagentTask",
    "live_owner_ids",
    "reset_live_owners",
]
