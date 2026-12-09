"""Tests for the task-board tools (task graph step 4)."""

from __future__ import annotations

from types import SimpleNamespace

from partner.orchestration.task_tools import (
    TaskBoard,
    TaskClaimTool,
    TaskCompleteTool,
    TaskCreateTool,
    TaskListTool,
    task_board_tools,
)
from partner.tools.descriptor import validate_descriptor
from partner.orchestration.task_store import JsonTaskStore

ROOT_JOB = "job_board_test"


def _call(name: str, arguments: dict, call_id: str = "call_1"):
    return SimpleNamespace(call_id=call_id, name=name, arguments=arguments)


def _board(tmp_path) -> TaskBoard:
    return TaskBoard(tmp_path, ROOT_JOB, store=JsonTaskStore(tmp_path), worker_id="tester")


def test_task_board_tool_descriptors_are_valid():
    board = TaskBoard("/tmp/unused", ROOT_JOB)
    for tool in task_board_tools(board):
        assert validate_descriptor(tool.descriptor) == [], tool.descriptor.name
    names = {tool.descriptor.name for tool in task_board_tools(board)}
    assert names == {"task_create", "task_claim", "task_complete", "task_list"}


def test_create_then_claim_then_complete_with_dependency(tmp_path):
    board = _board(tmp_path)
    create = TaskCreateTool(board)
    claim = TaskClaimTool(board)
    complete = TaskCompleteTool(board)
    listing = TaskListTool(board)

    first = create.run(_call("task_create", {"title": "收集证据", "kind": "flow"}))
    assert first.ok is True
    first_id = first.meta["task_id"]
    assert first.meta["status"] == "ready"

    second = create.run(
        _call("task_create", {"title": "写结论", "kind": "agent_turn", "depends_on": [first_id]})
    )
    assert second.ok is True
    second_id = second.meta["task_id"]
    assert second.meta["status"] == "blocked"

    early = claim.run(_call("task_claim", {"task_id": second_id}))
    assert early.ok is False, "a blocked task must not be claimable"

    claimed = claim.run(_call("task_claim", {"task_id": first_id}))
    assert claimed.ok is True
    assert claimed.meta["status"] == "running"

    done = complete.run(
        _call("task_complete", {"task_id": first_id, "status": "succeeded",
                                 "output": {"files": 3}})
    )
    assert done.ok is True
    assert done.meta["status"] == "succeeded"

    refreshed = claim.run(_call("task_claim", {"task_id": second_id}))
    assert refreshed.ok is True

    finished = complete.run(_call("task_complete", {"task_id": second_id, "status": "succeeded"}))
    assert finished.ok is True

    listed = listing.run(_call("task_list", {}))
    assert listed.ok is True
    assert listed.meta["summary"]["rollup"] == "completed"
    assert listed.meta["summary"]["tasks"] == 2


def test_create_rejects_unknown_dependency(tmp_path):
    tool = TaskCreateTool(_board(tmp_path))
    result = tool.run(_call("task_create", {"title": "x", "depends_on": ["missing"]}))
    assert result.ok is False
    assert "unknown dependencies" in result.content[0]["text"]


def test_failed_task_skips_dependents(tmp_path):
    board = _board(tmp_path)
    create = TaskCreateTool(board)
    complete = TaskCompleteTool(board)
    listing = TaskListTool(board)

    first = create.run(_call("task_create", {"title": "a"})).meta["task_id"]
    second = create.run(
        _call("task_create", {"title": "b", "depends_on": [first]})
    ).meta["task_id"]

    TaskClaimTool(board).run(_call("task_claim", {"task_id": first}))
    complete.run(_call("task_complete", {"task_id": first, "status": "failed", "error": "boom"}))

    tasks = {item["task_id"]: item for item in listing.run(_call("task_list", {})).meta["tasks"]}
    assert tasks[second]["status"] == "skipped"


def test_complete_unknown_task_is_a_tool_error(tmp_path):
    tool = TaskCompleteTool(_board(tmp_path))
    result = tool.run(_call("task_complete", {"task_id": "nope", "status": "succeeded"}))
    assert result.ok is False
    assert str(result.error).startswith("ERR_TOOL_SCHEMA")


def test_board_persists_between_instances(tmp_path):
    board = _board(tmp_path)
    TaskCreateTool(board).run(_call("task_create", {"title": "durable"}))
    reopened = TaskBoard(tmp_path, ROOT_JOB, store=JsonTaskStore(tmp_path))
    assert len(reopened.tasks()) == 1
