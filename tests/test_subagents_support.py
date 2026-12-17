"""Shared test doubles/helpers for the native subagent suite.

Not a test module: it is collected by pytest only as a helper file (no
``test_`` functions).  It provides:

* :class:`FakeRunner` -- a controllable runner seam.  A child stays ``running``
  until the test releases its per-agent gate; steering, pause/resume and
  interrupt are observed through the real :class:`RunControl`; the result can
  be overridden per agent.
* :func:`wait_until` -- polling helper for state assertions.
* :func:`spawn_and_wait_running` -- spawn + wait until the runner started.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from typing import Any, Callable, Dict, List, Optional

from partner.subagents import RunnerResult


def wait_until(predicate: Callable[[], Any], *, timeout: float = 5.0, interval: float = 0.01) -> Any:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not reached within {timeout}s (last={last!r})")


class FakeRunner:
    """Controllable runner seam.

    ``release(name)`` lets the current/next attempt for ``name`` finish.  By
    default a child blocks in the runner until released, so tests can inspect
    the live state, steer/pause/interrupt it, and complete it deterministically.
    """

    def __init__(self, *, text: Optional[str] = None) -> None:
        self.lock = threading.Lock()
        self.default_text = text
        self.started: Dict[str, threading.Event] = {}
        self.release: Dict[str, threading.Event] = {}
        self.controls: Dict[str, Any] = {}
        self.tasks: Dict[str, List[Any]] = defaultdict(list)
        self.steers: Dict[str, List[str]] = defaultdict(list)
        self.results: Dict[str, Any] = {}
        self.attempt: Dict[str, int] = defaultdict(int)
        self.pauses_observed: Dict[str, int] = defaultdict(int)
        self.interrupts_observed: Dict[str, int] = defaultdict(int)
        self.finished: Dict[str, threading.Event] = {}

    # -- test controls ------------------------------------------------------

    def gate(self, name: str) -> threading.Event:
        with self.lock:
            return self.release.setdefault(name, threading.Event())

    def release_agent(self, name: str, result: Any = None) -> None:
        with self.lock:
            if result is not None:
                self.results[name] = result
            self.release.setdefault(name, threading.Event()).set()

    def release_all(self) -> None:
        with self.lock:
            for event in self.release.values():
                event.set()

    def block(self, name: str) -> None:
        """Re-arm the gate so the next attempt for ``name`` blocks again."""
        with self.lock:
            self.release[name] = threading.Event()
            self.results.pop(name, None)

    def wait_started(self, name: str, timeout: float = 5.0) -> None:
        wait_until(lambda: self.started.get(name) is not None and self.started[name].is_set(), timeout=timeout)

    def wait_finished(self, name: str, timeout: float = 5.0) -> None:
        wait_until(
            lambda: self.finished.get(name) is not None and self.finished[name].is_set(),
            timeout=timeout,
        )

    def started_count(self, name: str) -> int:
        return len(self.tasks.get(name, []))

    # -- runner seam --------------------------------------------------------

    def run(self, task: Any, control: Any) -> RunnerResult:
        name = str(task.name)
        with self.lock:
            started = self.started.setdefault(name, threading.Event())
            started.set()
            self.controls[name] = control
            self.tasks[name].append(task)
            self.attempt[name] += 1
            gate = self.release.setdefault(name, threading.Event())
            finished = self.finished.setdefault(name, threading.Event())
            finished.clear()
        saw_pause = False
        interrupted = False
        while not gate.wait(0.01):
            if control.is_interrupted():
                interrupted = True
                break
            if control.paused:
                saw_pause = True
                if not control.wait_if_paused():
                    interrupted = True
                    break
            for text in control.drain_steer():
                with self.lock:
                    self.steers[name].append(text)
        if control.is_interrupted():
            interrupted = True
        # Drain anything queued right before completion.
        for text in control.drain_steer():
            with self.lock:
                self.steers[name].append(text)
        with self.lock:
            if saw_pause:
                self.pauses_observed[name] += 1
            if interrupted:
                self.interrupts_observed[name] += 1
        if interrupted:
            finished.set()
            return RunnerResult(status="interrupted", elapsed_seconds=0.01)
        with self.lock:
            override = self.results.get(name)
        if callable(override):
            override = override(task, control)
        if override is None:
            override = RunnerResult(
                status="done",
                text=self.default_text or f"完成：{task.title or name}",
                elapsed_seconds=0.01,
                steps=1,
                tool_calls=0,
                usage={"completion_tokens": 7},
            )
        finished.set()
        return override


def spawn_and_wait_running(manager: Any, runner: FakeRunner, prompt: str, **kwargs: Any) -> Any:
    """Spawn a child and return its view once the fake runner has started."""
    view = manager.spawn(prompt, **kwargs)
    runner.wait_started(view["name"])
    wait_until(lambda: (manager.store.get_subagent(view["name"]) or {}).get("status") == "running")
    return manager.store.get_subagent(view["name"])


def finish_child(manager: Any, runner: FakeRunner, name: str, result: Any = None) -> Dict[str, Any]:
    """Release a fake child and wait until it reaches the parent approval gate."""
    runner.release_agent(name, result)
    wait_until(
        lambda: (manager.store.get_subagent(name) or {}).get("status") == "waiting_parent_approval",
        timeout=5.0,
    )
    return manager.store.get_subagent(name)


__all__ = ["FakeRunner", "finish_child", "spawn_and_wait_running", "wait_until"]
