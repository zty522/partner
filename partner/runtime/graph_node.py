"""Execute one claimed non-root task-graph node (P2b/P3b).

Extracted from ``EventWorker._execute_graph_node`` so graph-node dispatch has a
single, testable module boundary: the worker resolves the graph/task and this
function runs the step (through the kernel ports), renews the lease, completes
the task and records the workflow run when the graph becomes terminal.

The runtime keeps no upward import to orchestration: the step executor and run
recorder arrive as kernel ports bound by the composition root.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Any, Callable

logger = logging.getLogger("partner.runtime.graph_node")

VALID_NODE_STATUSES = {"succeeded", "failed", "skipped", "cancelled"}


def execute_claimed_node(
    *,
    workspace: Any,
    scheduler: Any,
    bridge: Any,
    lease: Any,
    task: Any,
    model: str = "",
    on_lease_lost: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Run one graph node and finish its task; returns a small receipt dict."""

    from partner.kernel.ports import graph_run_recorder, node_step_executor
    from partner.kernel.tasks import TaskEvidence

    run_scheduled_step = node_step_executor()
    record_scheduled_run = graph_run_recorder()
    lost = {"value": False}
    stop = threading.Event()

    def heartbeat() -> None:
        while not stop.wait(10):
            try:
                if not scheduler.renew(lease):
                    lost["value"] = True
                    if on_lease_lost is not None:
                        on_lease_lost()
                    return
            except Exception:  # noqa: BLE001 - a lost lease is reported, not raised
                lost["value"] = True
                if on_lease_lost is not None:
                    on_lease_lost()
                return

    thread = threading.Thread(target=heartbeat, daemon=True, name="partner-node-lease")
    thread.start()
    try:
        status, output, evidence, error = run_scheduled_step(
            workspace, task, model=model)
    except Exception as exc:  # noqa: BLE001 - a node failure is data
        status, output, evidence, error = (
            "failed", {}, {}, f"{type(exc).__name__}: {exc}")
    finally:
        stop.set()
        thread.join(timeout=5)
    if status not in VALID_NODE_STATUSES:
        status, error = "failed", f"node executor returned invalid status {status!r}"

    completed = False
    try:
        scheduler.complete(
            lease, status=status, output=output,
            evidence=TaskEvidence(
                notes=json.dumps(evidence or {}, ensure_ascii=False)[:2000]),
            error=error or "",
        )
        completed = True
    except Exception:  # noqa: BLE001 - lease already lost is fine
        logger.debug("node completion failed for %s", lease.task_id, exc_info=True)

    recorded = False
    try:
        fresh = bridge.store.load_task_graph(lease.root_job_id)
        if fresh is not None and fresh.is_complete():
            record_scheduled_run(workspace, lease.root_job_id)
            recorded = True
    except Exception:  # noqa: BLE001 - run record is bookkeeping
        logger.debug("scheduled run record skipped for %s", lease.root_job_id,
                     exc_info=True)
    return {"task_id": str(lease.task_id), "status": status, "error": error or "",
            "completed": completed, "run_recorded": recorded,
            "lease_lost": lost["value"]}


__all__ = ["VALID_NODE_STATUSES", "execute_claimed_node"]
