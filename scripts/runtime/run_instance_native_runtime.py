#!/usr/bin/env python3
"""Supervise the single channel host (pure QQ transport) + N shared workers.

ADR 0100 / migration_plan_0100 Phase 6 Step 6.

Each instance is a pure QQ transport — it receives messages and calls
PartnerApplicationService.submit() which does LLM sync + writes a
JobRecord to the global queue.

Shared workers (independent processes) poll the global queue and run the
EventFlowRunner flows.  Worker count is decoupled from instance count and
read from config/runtime/shared_worker_count (default 3).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from partner.governance.scheduler import ALL_INSTANCES

# --- Model backend env (Windows-native ollama since 2026-10-18) ---
# WSL reaches the Windows ollama (0.40.6) via the host gateway <ip>.
# Every instance host / worker spawned by this watchdog inherits these envs so
# LLM calls (message compose, supervision, execution) go to the Windows backend.
# [2026-12-07 CPU-2] WSL-ollama 默认已停用（api.json 统一管 LLM）：os.environ.setdefault("PARTNER_OLLAMA_BASE_URL", "http://<ip>:11434/v1")
# [2026-12-07 CPU-2 停用] os.environ.setdefault("PARTNER_OLLAMA_MODEL", "qwen3.6:27b")
# [2026-12-07 CPU-2 停用] os.environ.setdefault("PARTNER_OLLAMA_TEXT_MODEL", "qwen3.6:27b")
# [2026-12-07 CPU-2 停用] os.environ.setdefault("PARTNER_OLLAMA_EXECUTE_MODEL", "qwen2.5:14b")
# [2026-12-07 CPU-2 停用] os.environ.setdefault("PARTNER_OLLAMA_NUM_CTX", "16384")
# [2026-12-07 CPU-2 停用] os.environ.setdefault("PARTNER_OLLAMA_KEEP_ALIVE", "30m")
# [2026-12-07 CPU-2 停用] os.environ.setdefault("PARTNER_OLLAMA_LITE_TIMEOUT_SEC", "600")
# [2026-12-07 CPU-2 停用] os.environ.setdefault("PARTNER_OLLAMA_DEEP_TIMEOUT_SEC", "1500")


def _enabled(root: Path) -> list[str]:
    """Single-instance runtime: exactly one channel host, the primary id "01".

    Historical configs may still list 02..05 from the multi-instance era; the
    collapsed product only starts one host (preferring "01") and treats it as
    the default workspace.  Explicit ``--instances`` stays as an escape hatch
    for bounded acceptance.
    """
    try:
        value = json.loads((root / "config/partner_config.json").read_text(encoding="utf-8"))
        configured = ((value.get("runtime") or {}).get("instance_native_enabled_instances") or [])
        rows = [str(x) for x in configured if str(x) in ALL_INSTANCES]
    except (OSError, TypeError, ValueError):
        rows = []
    if "01" in rows:
        return ["01"]
    return rows[:1] or ["01"]


def _worker_count(root: Path) -> int:
    """Number of shared worker processes.  Decoupled from instance count.

    Reads config/runtime/shared_worker_count.  Falls back to 3.
    Phase 7 will wire this to ResourceScheduler dynamic scaling.
    """
    try:
        value = json.loads((root / "config/partner_config.json").read_text(encoding="utf-8"))
        n = int((value.get("runtime") or {}).get("shared_worker_count") or 3)
        from partner.governance.scheduler import effective_max_active
        # Worker count is decoupled from the (now single) instance count, but
        # still bounded by the scheduler's global active-job ceiling.
        return min(max(1, n), effective_max_active(str(root)))
    except (OSError, TypeError, ValueError):
        from partner.governance.scheduler import effective_max_active
        return min(3, effective_max_active(str(root)))


def _instance_workspace(root: Path, instance_id: str) -> Path:
    """Workspace used by one channel host.

    Single-instance product: a legacy ``instances/<id>`` directory is still
    honoured when it already exists (compatibility read of existing runtime
    data); otherwise the host runs directly on the workspace root.
    """
    legacy = root / "instances" / instance_id
    return legacy if legacy.is_dir() else root


def _spawn_instance(root: Path, instance_id: str) -> subprocess.Popen:
    workspace = _instance_workspace(root, instance_id)
    workspace.mkdir(parents=True, exist_ok=True)
    output = (workspace / "instance.out.log").open("ab", buffering=0)
    return subprocess.Popen(
        [sys.executable, "-m", "partner", "--instance-id", instance_id,
         "--workspace", str(workspace)],
        cwd=str(Path(__file__).resolve().parents[2]),
        stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
    )


def _spawn_worker(root: Path, slot_index: int) -> subprocess.Popen:
    """Spawn one shared worker process against the GLOBAL workspace."""
    log_dir = root / "state" / "application" / "worker_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    output = (log_dir / f"worker_{slot_index}.out.log").open("ab", buffering=0)
    return subprocess.Popen(
        [sys.executable, "-m", "partner.runtime.shared_worker",
         "--workspace", str(root), "--slot-index", str(slot_index)],
        cwd=str(Path(__file__).resolve().parents[2]),
        stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
    )


def _spawn_bridge(root: Path) -> subprocess.Popen:
    """Spawn the completion-signal terminal bridge watchdog.

    Sprint 37: the bridge turns production worker Job terminals into
    instance-native continuations.  Without a supervised long-running bridge,
    autonomous continuation only fires while an operator happens to run it.
    """
    log_dir = root / "state" / "application" / "worker_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    output = (log_dir / "terminal_bridge.out.log").open("ab", buffering=0)
    return subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve().parent / "run_native_terminal_bridge.py"),
         "--workspace", str(root), "--interval", "3"],
        cwd=str(Path(__file__).resolve().parents[2]),
        stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
    )


def _spawn_readmission(root: Path) -> subprocess.Popen:
    """Spawn the slot-readmission watchdog (Sprint 37).

    A yielded / stale-blocked instance has no Job terminal to react to, so the
    completion bridge alone cannot restart it.  This sweep calls
    recover_or_start for every enabled instance on an interval.
    """
    log_dir = root / "state" / "application" / "worker_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    output = (log_dir / "readmission.out.log").open("ab", buffering=0)
    return subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve().parent.parent / "campaigns" / "run_native_readmission.py"),
         "--workspace", str(root), "--interval", "20"],
        cwd=str(Path(__file__).resolve().parents[2]),
        stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", default="~/partner_workspace")
    parser.add_argument("--watchdog-seconds", type=float, default=5)
    parser.add_argument("--instances", nargs="+", choices=ALL_INSTANCES,
                        help="旧的多实例逃生口；不传则只起单实例 01")
    parser.add_argument("--bounded-acceptance", action="store_true",
                        help="Run channel hosts and shared workers only; do not start native continuation/readmission daemons")
    args = parser.parse_args()
    root = Path(args.workspace).resolve()
    enabled = args.instances or _enabled(root)
    n_workers = _worker_count(root)

    stopping = False

    def stop(*_args):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    # ADR 0100: instances are pure transports; workers are separate processes.
    instances = {iid: _spawn_instance(root, iid) for iid in enabled}
    workers = {i: _spawn_worker(root, i) for i in range(n_workers)}
    bridge = None if args.bounded_acceptance else _spawn_bridge(root)
    readmission = None if args.bounded_acceptance else _spawn_readmission(root)
    retiring = set()

    print(json.dumps({
        "event": "runtime_topology",
        "channel_hosts": enabled,
        "shared_workers": n_workers,
    }, ensure_ascii=False), flush=True)

    try:
        while not stopping:
            # Watchdog: respawn any dead instance.
            for iid, process in list(instances.items()):
                if process.poll() is not None and not stopping:
                    time.sleep(1)
                    instances[iid] = _spawn_instance(root, iid)
            desired = _worker_count(root)
            # Scale down at a persisted Event boundary, not by killing a task.
            for slot, process in list(workers.items()):
                if slot >= desired and slot not in retiring and process.poll() is None:
                    process.send_signal(signal.SIGTERM)
                    retiring.add(slot)
            for slot, process in list(workers.items()):
                if process.poll() is not None and not stopping:
                    del workers[slot]
                    retiring.discard(slot)
            for slot in range(desired):
                if slot not in workers and not stopping:
                    workers[slot] = _spawn_worker(root, slot)
            # Watchdog: respawn the terminal bridge if it ever dies.
            if bridge is not None and bridge.poll() is not None and not stopping:
                time.sleep(1)
                bridge = _spawn_bridge(root)
            if readmission is not None and readmission.poll() is not None and not stopping:
                time.sleep(1)
                readmission = _spawn_readmission(root)
            time.sleep(max(1, args.watchdog_seconds))
    finally:
        auxiliaries = [process for process in (bridge, readmission) if process is not None]
        for process in list(instances.values()) + list(workers.values()) + auxiliaries:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        deadline = time.time() + 10
        while time.time() < deadline and any(
            p.poll() is None for p in list(instances.values()) + list(workers.values()) + auxiliaries
        ):
            time.sleep(0.2)
        for process in list(instances.values()) + list(workers.values()) + auxiliaries:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
