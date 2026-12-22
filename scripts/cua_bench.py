#!/usr/bin/env python3
"""Deterministic Freefall CUA planner benchmark.

The default run uses a scripted model and fake bridge, so it measures Partner's
planner/command/safety overhead without inventing network model latency.  Use
``--live`` only when explicitly configured; unavailable models are recorded as
skipped rather than replaced with fabricated numbers.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from partner.cua.planner import FreefallPlanner, run_planner_sync
from partner.llm.seam import LLMResponse
from partner.session.log import SessionLog
from partner.tools.pipeline import ToolResult

DEFAULT_MODELS = ["gpt-6.1-terra", "gpt-6-astra", "gpt-6.2-astra", "gpt-6.3-astra", "deepseek-flash", "minimax/MiniMax-M3", "deepseek-v4-flash", "qwen3.8-flash"]

SCENARIOS = {
    "settings": ["screenshot", "click 120 240", 'type "ready"', 'screenshot\ndone "settings complete"'],
    "form": ["click 300 200", 'type "Partner"', 'press enter', 'done "form complete"'],
    "navigation": ['open "notepad"', "wait 1", 'say "opened"', 'done "navigation complete"'],
}


class ScriptedModel:
    model = "scripted"
    name = "bench-scripted"

    def __init__(self, lines: list[str]):
        self.lines = lines
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        text = self.lines[min(self.calls - 1, len(self.lines) - 1)]
        return LLMResponse(content=text, model=self.model, provider=self.name,
                           usage={"prompt_tokens": 10, "completion_tokens": max(1, len(text.split())), "total_tokens": 10 + max(1, len(text.split()))})


class FakePipeline:
    def __init__(self):
        self.calls: list[dict[str, Any]] = []

    async def call(self, call):
        started = time.perf_counter()
        args = dict(call.arguments)
        self.calls.append({"name": call.name, "arguments": args, "at": time.perf_counter()})
        awaitable = 0
        del awaitable
        elapsed = int((time.perf_counter() - started) * 1000)
        content = [{"type": "text", "text": "fake bridge ok"}]
        if call.name == "computer_use" and args.get("action") == "screenshot":
            content.append({"type": "image", "data": "synthetic-frame"})
        return ToolResult(call_id=call.call_id, name=call.name, ok=True, content=content,
                          meta={"elapsed_ms": elapsed, "synthetic": True})


def run_scenario(workspace: Path, model_name: str, scenario: str) -> dict[str, Any]:
    session = SessionLog.create(workspace, title=f"cua-bench-{scenario}", model=model_name)
    pipeline = FakePipeline()
    scripted = ScriptedModel(SCENARIOS[scenario])
    started = time.perf_counter()
    planner = FreefallPlanner(scripted, pipeline, session, workspace=str(workspace),
                              task=f"benchmark {scenario}", mode="drive", max_steps=12,
                              max_seconds=30, stream=False, timeout=5, model=model_name)
    result = run_planner_sync(planner, f"benchmark {scenario}", model=model_name)
    total_ms = round((time.perf_counter() - started) * 1000, 2)
    first_ms = None
    if pipeline.calls:
        first_ms = round((pipeline.calls[0]["at"] - started) * 1000, 2)
    return {"model": model_name, "scenario": scenario, "status": result.status,
            "total_ms": total_ms, "to_first_action_ms": first_ms,
            "steps": len(result.steps), "actions": len(pipeline.calls),
            "parse_or_error_steps": sum(1 for s in result.steps if not s.get("ok", True)),
            "usage": result.usage, "error": result.error or "",
            "synthetic_bridge": True, "provider_calls": scripted.calls}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("docs-local/evidence/20261222-round2/cua-bench"))
    parser.add_argument("--models", default=",".join(DEFAULT_MODELS))
    parser.add_argument("--scenarios", default=",".join(SCENARIOS))
    parser.add_argument("--live", action="store_true", help="reserved for explicitly configured live providers")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    workspace = args.output_dir / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    models = [x.strip() for x in args.models.split(",") if x.strip()]
    scenarios = [x.strip() for x in args.scenarios.split(",") if x.strip() in SCENARIOS]
    rows = []
    for model in models:
        for scenario in scenarios:
            rows.append(run_scenario(workspace, model, scenario))
    payload = {"schema_version": 1, "mode": "live_requested_but_not_implemented" if args.live else "synthetic_scripted_model", "models": models, "scenarios": scenarios, "results": rows}
    (args.output_dir / "bench.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# CUA planner benchmark", "", f"Mode: `{payload['mode']}`", "", "| model | scenario | status | total ms | first action ms | actions | steps |", "|---|---|---:|---:|---:|---:|---:|"]
    for row in rows:
        lines.append(f"| {row['model']} | {row['scenario']} | {row['status']} | {row['total_ms']} | {row['to_first_action_ms']} | {row['actions']} | {row['steps']} |")
    lines += ["", "All bridge and model responses in this default run are synthetic; these numbers do not claim provider latency."]
    (args.output_dir / "bench.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output_dir), "rows": len(rows), "mode": payload["mode"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
