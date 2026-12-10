---
id: rsi_interface_agent_benchmark
title: 外部 agent_benchmark 报告桥接
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, benchmark, agent, scorecard, gate]
schema_ref: ""
max_chars: 12000
---

# 外部 agent_benchmark 报告桥接

`agent_benchmark` 是仓库外的能力评测沙盒（`$PARTNER_AGENT_BENCHMARK_DIR`，
默认 `~/agent_benchmark`）：固定任务 + 每系统 wrapper + `runner.py` 判分。
它和仓库内 `benchmark/**` 的分工：

- `benchmark/**`：**确定性、无模型、进 CI** 的回归门；
- `agent_benchmark`：**真实 agent 系统对比**（partner/dsh/codex/hermes/openclaw），
  需要模型与网络，不进 GitHub CI。

## 桥接

`benchmark/rsi/agent_benchmark.py` 读取：

```
<root>/results/result-<suite-version>/<system>-<run_id>/report.json
```

输出统一 scorecard：

```json
{"systems": ["codex", "partner"],
 "scorecards": {"partner": {"total": 8, "passed": 8, "pass_rate": 1.0,
                            "seconds": 1234.5, "regressions": []}},
 "gate": {"ok": true, "reasons": []},
 "latest_runs": {"partner": "20261210-..."}}
```

- 每个系统取 **最新 run**（run_id 排序）；
- `--name partner --min-pass-rate 1.0 --check` 可做门禁（退出码 1 表示失败）；
- 缺目录时 CLI 返回 2；`scripts/ci.sh` 在外部目录存在时写
  `benchmark/.report/agent_benchmark.json`，默认只报告不阻断，设置
  `PARTNER_AGENT_BENCHMARK_STRICT=1` 才阻断 CI。

## 用途

- 候选/版本发布前，把 partner 在 agent_benchmark 的 pass rate 与耗时作为外部证据；
- 与 `benchmark/rsi` 的 scorecard/gate 共用“通过率 + 回归 + 时延”的词汇；
- 报告 JSON 是本地证据（含任务与路径），不提交到公开仓库。

## 2026-12-10 全量结果

8 题（t1/t2/t3/t4/t5/t6/t7/t8）首次全量对比，均为真实运行：

| 系统 | 通过 | 总耗时 |
|---|---|---|
| partner | 8/8 | 302s |
| dsh | 8/8 | 204s |
| codex | 8/8 | 187s |
| hermes | 8/8 | 126s |
| openclaw | 8/8 | 423s |

partner 快题（目录/配置/冲突/门禁/记忆/租约）19–31s，与 dsh/codex 同档；t3 研究综合
70s、t5 证据缺失约 66–81s（已从 305s/261s 降下来：本地证据范围、单轮确定性规划、
research_brief flow）。剩余时间集中在 execute/verify/compose/critic 真实模型调用。

## 验收

`tests/test_agent_benchmark_bridge.py`：报告发现、每系统最新 run、pass rate/回归/耗时聚合、
空报告失败、严格门禁；真实目录运行 `--check --name partner` 读取最新 8 题报告。
