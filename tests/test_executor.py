from __future__ import annotations

import json
import time

import pytest

from partner.runtime.executor import (
    MAX_CONCURRENCY,
    Executor,
    ExecutorError,
    resolve_concurrency,
)


class FakeWorker:
    def __init__(self, *, fail_first: bool = False) -> None:
        self.stop_called = False
        self.runs = 0
        self.fail_first = fail_first

    async def run_forever(self, poll_seconds: float = 1.0) -> None:
        self.runs += 1
        if self.fail_first and self.runs == 1:
            raise RuntimeError("boom")
        while not self.stop_called:
            await __import__("asyncio").sleep(0.01)

    def stop(self) -> None:
        self.stop_called = True


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_resolve_concurrency_defaults_to_two(monkeypatch, tmp_path):
    monkeypatch.delenv("PARTNER_EXECUTOR_CONCURRENCY", raising=False)
    assert resolve_concurrency(tmp_path) == 2


def test_resolve_concurrency_reads_env(monkeypatch, tmp_path):
    monkeypatch.setenv("PARTNER_EXECUTOR_CONCURRENCY", "4")
    assert resolve_concurrency(tmp_path) == 4


def test_resolve_concurrency_clamps_to_max(monkeypatch, tmp_path):
    monkeypatch.setenv("PARTNER_EXECUTOR_CONCURRENCY", "99")
    assert resolve_concurrency(tmp_path) == MAX_CONCURRENCY
    monkeypatch.setenv("PARTNER_EXECUTOR_CONCURRENCY", "-3")
    assert resolve_concurrency(tmp_path) == 2


def test_resolve_concurrency_reads_workspace_config(monkeypatch, tmp_path):
    monkeypatch.delenv("PARTNER_EXECUTOR_CONCURRENCY", raising=False)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "partner_config.json").write_text(
        json.dumps({"runtime": {"executor_concurrency": 3}}), encoding="utf-8")
    assert resolve_concurrency(tmp_path) == 3


def test_resolve_concurrency_rejects_non_integer(monkeypatch, tmp_path):
    with pytest.raises(ExecutorError):
        resolve_concurrency(tmp_path, value="lots")  # type: ignore[arg-type]


def test_executor_starts_one_thread_per_slot_and_stops_them(tmp_path):
    created: list[FakeWorker] = []

    def factory(index: int) -> FakeWorker:
        worker = FakeWorker()
        created.append(worker)
        return worker

    executor = Executor(tmp_path, concurrency=2, worker_factory=factory,
                        poll_seconds=0.05, restart_delay=0.05)
    status = executor.start()
    assert status["concurrency"] == 2
    assert len(status["slots"]) == 2
    assert _wait_for(lambda: len(created) == 2)
    assert _wait_for(lambda: all(slot["working"] for slot in executor.status()["slots"]))

    executor.stop()
    assert all(worker.stop_called for worker in created)
    assert not any(slot["alive"] for slot in executor.status()["slots"])


def test_executor_start_is_idempotent(tmp_path):
    created: list[FakeWorker] = []

    def factory(index: int) -> FakeWorker:
        worker = FakeWorker()
        created.append(worker)
        return worker

    executor = Executor(tmp_path, concurrency=2, worker_factory=factory,
                        poll_seconds=0.05, restart_delay=0.05)
    executor.start()
    first = [slot["slot"] for slot in executor.status()["slots"]]
    executor.start()
    second = [slot["slot"] for slot in executor.status()["slots"]]
    assert first == second
    assert _wait_for(lambda: len(created) == 2)
    time.sleep(0.1)
    assert len(created) == 2
    executor.stop()


def test_executor_restarts_a_crashed_worker(tmp_path):
    created: list[FakeWorker] = []

    def factory(index: int) -> FakeWorker:
        worker = FakeWorker(fail_first=not created)
        created.append(worker)
        return worker

    executor = Executor(tmp_path, concurrency=1, worker_factory=factory,
                        poll_seconds=0.05, restart_delay=0.05)
    executor.start()
    assert _wait_for(lambda: len(created) >= 2)
    assert _wait_for(lambda: executor.status()["slots"][0]["restarts"] >= 1)
    executor.stop()
