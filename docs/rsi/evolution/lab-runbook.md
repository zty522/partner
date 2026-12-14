---
id: rsi_lab_runbook
title: Lab 与后台 daemon 共用运行手册
tier: L2
authority: canonical
updated_at: 2026-12-14
owner: partner
tags: [rsi, lab, daemon, runbook, rollback]
schema_ref: ""
max_chars: 40000
---

# Lab / daemon 运行手册

手动 lab 与后台 daemon 复用同一候选/门禁/应用流程，仅触发与调度不同。

## 手动（排障/指定实验）

1. 准备候选：`--patch-file`（代码）、`--workflow-file`（编排）或显式候选参数。
2. 运行：`python scripts/runtime/run_evolution_lab.py ...`（可加 `--apply-production`、
   `--run-workflow-isolated`、`--business-message`）。
3. 查看：flow 输出/decision 节点、`state/evolution/applied/<candidate>/apply.json`、benchmark report。
4. 回滚：若测试/benchmark 失败，apply 自动 `git revert`；手动回滚用记录的 commit。

## 后台（自动）

- daemon 遵守静默门槛；周期状态与控制见 `rsi/autonomy.md` 与进化控制台。
- 生产应用仅在静默期；应用前检查工作树干净，失败自动回滚。
- 每次周期结束写 `evolution/run_finished` 与用户可见摘要。
- 生产应用：`apply_promoted_candidate` 先跑 benchmark 预检，apply 后再跑候选 benchmark；
  全过才保留 commit，否则自动 revert；detached collector 再跑 benchmark 并把 scorecard 写回回执。

## 可复现回放

```bash
python scripts/evolution/replay_code_copy_feature.py --workspace <workspace>
```

回放不重新应用生产代码：它用同一冻结行为测试对 baseline/candidate 两个历史版本实际执行，
产出 acceptance、outcome 合同、异源审查、配对 held-out metrics 与外部锚账本证据，写入
`state/evolution/replays/replay_code_copy/`，并在进化控制台历史中显示。回放结论为
promoted 只表示“该证据链在当前门禁下可通过”；实际生产应用与回滚仍以 apply 回执为准。

## 安全

- 不在用户会话运行时改生产文件；不在 `git apply` 中途暂停；
- 外部学习内容只进隔离目录；不执行不可信代码；
- 任何异常路径都要留下可恢复状态与事件。
