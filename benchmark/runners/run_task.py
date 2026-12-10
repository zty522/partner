#!/usr/bin/env python3
"""Run one deterministic benchmark task and write its receipt JSON."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import signal
import sys
import time
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from partner.agent.spec_validate import validate  # noqa: E402

SPEC_SCHEMA = ROOT / "benchmark/support/schemas/task.schema.json"
RECEIPT_SCHEMA = ROOT / "benchmark/support/schemas/receipt.schema.json"


class _Timeout(Exception):
    pass


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_task(task_dir: Path) -> Dict[str, Any]:
    spec = _load_json(task_dir / "task.json")
    errors = validate(spec, _load_json(SPEC_SCHEMA))
    if errors:
        raise ValueError(f"invalid task spec: {errors}")
    spec["_dir"] = str(task_dir)
    spec["_sha256"] = hashlib.sha256((task_dir / "task.json").read_bytes()).hexdigest()
    return spec


def _run_with_timeout(fn, timeout_seconds: float):
    def _handler(signum, frame):  # noqa: ANN001
        raise _Timeout()
    previous = signal.signal(signal.SIGALRM, _handler)
    signal.setitimer(signal.ITIMER_REAL, max(0.5, float(timeout_seconds)))
    try:
        return fn()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def run_task(task_dir: str | Path) -> Dict[str, Any]:
    directory = Path(task_dir).resolve()
    spec = load_task(directory)
    module_name, _, fn_name = str(spec["entry"]).partition(":")
    module_path = directory / module_name
    loader = importlib.util.spec_from_file_location(f"bench_{directory.name}_{module_name.replace('.', '_')}", module_path)
    module = importlib.util.module_from_spec(loader)
    assert loader.loader is not None
    loader.loader.exec_module(module)
    target = getattr(module, fn_name)
    fixtures = directory / "fixtures"
    started = time.time()
    try:
        result = _run_with_timeout(lambda: target(fixtures),
                                   float(spec["timeout_seconds"]))
    except _Timeout:
        result = {"ok": False, "score": 0.0, "details": {"error": "timeout"}}
    except Exception as exc:  # noqa: BLE001 - a failing probe is benchmark data
        result = {"ok": False, "score": 0.0,
                  "details": {"error": f"{type(exc).__name__}: {exc}"}}
    seconds = round(time.time() - started, 4)
    if not isinstance(result, dict):
        result = {"ok": False, "score": 0.0, "details": {"error": "probe must return an object"}}
    receipt = {
        "schema_version": 1,
        "task_id": str(spec["id"]),
        "kind": str(spec["kind"]),
        "ok": bool(result.get("ok")),
        "score": max(0.0, min(1.0, float(result.get("score") or 0.0))),
        "seconds": seconds,
        "details": result.get("details") if isinstance(result.get("details"), dict) else {},
        "spec_sha256": spec["_sha256"],
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    errors = validate(receipt, _load_json(RECEIPT_SCHEMA))
    if errors:
        raise ValueError(f"invalid receipt: {errors}")
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True, help="task directory (contains task.json)")
    parser.add_argument("--out", required=True, help="receipt output directory")
    args = parser.parse_args()
    receipt = run_task(args.task)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_id = receipt["task_id"].replace("/", "__")
    (out_dir / f"{safe_id}.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False))
    return 0 if receipt["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
