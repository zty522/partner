from __future__ import annotations

import json

import pytest

from partner.orchestration.team import (
    TeamError,
    list_teams,
    load_team,
    resume_interrupted_teams,
    run_team,
    validate_tasks,
)


class StubLLM:
    """Minimal LLM provider: echoes the last user message, can fail on a marker."""

    name = "stub"

    def __init__(self, fail_on: tuple[str, ...] = ()) -> None:
        self.fail_on = set(fail_on)
        self.calls: list[str] = []

    async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
        from partner.llm.seam import LLMResponse

        user = ""
        for message in reversed(list(messages or [])):
            if message.get("role") == "user":
                user = str(message.get("content") or "")
                break
        self.calls.append(user)
        if any(marker in user for marker in self.fail_on):
            raise RuntimeError("stub failure")
        return LLMResponse(content=f"stub answer for: {user[:120]}", model="stub")


def test_team_runs_a_dag_in_dependency_order(tmp_path):
    llm = StubLLM()
    record = run_team(
        tmp_path,
        [
            {"task_id": "a", "prompt": "任务 A：收集数据"},
            {"task_id": "b", "prompt": "任务 B：总结", "depends_on": ["a"]},
            {"task_id": "c", "prompt": "任务 C：独立检查"},
        ],
        llm=llm,
    )
    assert record["status"] == "done"
    rows = {row["task_id"]: row for row in record["tasks"]}
    assert [row["status"] for row in record["tasks"]] == ["done", "done", "done"]
    assert "任务 A" in rows["a"]["result"]
    assert "stub answer for" in rows["b"]["result"]
    # Task B's prompt must contain task A's result.
    assert "依赖任务 a 的结果" in "\n".join(llm.calls)
    assert rows["a"]["session_id"] and rows["b"]["session_id"]
    assert rows["a"]["session_id"] != rows["b"]["session_id"]


def test_team_record_is_durable_and_listed(tmp_path):
    record = run_team(
        tmp_path,
        [{"task_id": "x", "prompt": "hello"}],
        llm=StubLLM(),
        team_id="team_test_durable",
    )
    assert record["status"] == "done"
    loaded = load_team(tmp_path, "team_test_durable")
    assert loaded is not None
    assert loaded["status"] == "done"
    assert [row["team_id"] for row in list_teams(tmp_path)] == ["team_test_durable"]
    record_path = tmp_path / "state" / "web" / "teams" / "team_test_durable.json"
    assert record_path.is_file()


def test_failed_task_skips_its_dependents(tmp_path):
    record = run_team(
        tmp_path,
        [
            {"task_id": "a", "prompt": "FAIL please"},
            {"task_id": "b", "prompt": "after failure", "depends_on": ["a"]},
        ],
        llm=StubLLM(fail_on=("FAIL",)),
    )
    rows = {row["task_id"]: row for row in record["tasks"]}
    assert rows["a"]["status"] == "failed"
    assert rows["b"]["status"] == "skipped"
    assert "失败" in rows["a"]["error"] or rows["a"]["error"]
    assert record["status"] == "failed"


def test_validation_rejects_broken_graphs():
    with pytest.raises(TeamError):
        validate_tasks([])
    with pytest.raises(TeamError):
        validate_tasks([{"task_id": "a", "prompt": "x"}, {"task_id": "a", "prompt": "y"}])
    with pytest.raises(TeamError):
        validate_tasks([{"task_id": "a", "prompt": "x", "depends_on": ["missing"]}])
    with pytest.raises(TeamError):
        validate_tasks(
            [
                {"task_id": "a", "prompt": "x", "depends_on": ["b"]},
                {"task_id": "b", "prompt": "y", "depends_on": ["a"]},
            ]
        )
    with pytest.raises(TeamError):
        validate_tasks([{"task_id": "a", "prompt": ""}])


def test_unknown_team_is_none(tmp_path):
    assert load_team(tmp_path, "team_missing") is None
    assert list_teams(tmp_path) == []


def test_interrupted_team_is_resumed_without_rerunning_finished_tasks(tmp_path):
    team_id = "team_test_resume"
    record = {
        "team_id": team_id,
        "status": "running",
        "created_at": "2026-12-09T00:00:00+00:00",
        "finished_at": "",
        "model": "stub",
        "max_parallel": 2,
        "tasks": [
            {
                "task_id": "a",
                "prompt": "任务 A：已完成",
                "depends_on": [],
                "status": "done",
                "result": "finished result of A",
                "session_id": "sess_a",
            },
            {
                "task_id": "b",
                "prompt": "任务 B：被打断",
                "depends_on": ["a"],
                "status": "running",
                "result": "",
                "session_id": "sess_b",
            },
        ],
    }
    path = tmp_path / "state" / "web" / "teams" / f"{team_id}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")

    llm = StubLLM()
    resumed = resume_interrupted_teams(tmp_path, llm=llm)

    assert resumed == [team_id]
    loaded = load_team(tmp_path, team_id)
    assert loaded is not None
    assert loaded["status"] == "done"
    rows = {row["task_id"]: row for row in loaded["tasks"]}
    assert rows["a"]["status"] == "done"
    assert rows["a"]["result"] == "finished result of A"
    assert rows["b"]["status"] == "done"
    assert "stub answer for" in rows["b"]["result"]
    # Only the interrupted task ran again, and it saw the finished dependency's result.
    assert len(llm.calls) == 1
    assert "依赖任务 a 的结果" in llm.calls[0]
    assert "finished result of A" in llm.calls[0]


def test_resume_ignores_a_finished_team(tmp_path):
    run_team(tmp_path, [{"task_id": "x", "prompt": "done"}], llm=StubLLM(), team_id="team_done")
    assert resume_interrupted_teams(tmp_path, llm=StubLLM()) == []
