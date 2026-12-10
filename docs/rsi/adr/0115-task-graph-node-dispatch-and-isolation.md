---
id: adr_0115_public
title: 0115 — 任务图节点派发与隔离执行
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [adr, rsi, architecture]
schema_ref: ""
max_chars: 80000
---

# 0115 — 任务图节点派发、隔离评估树与内核端口（2026-12-10）

## 决策

1. **任务图节点派发（P2b/P3b）**：任务图里的非 root 节点可以被 Job worker 认领执行，但仅限
   `metadata.execution="scheduled"` 的图（`WorkflowRunner.run(dispatch="scheduler")` 产出）。
   Job 镜像的投影节点与 inline workflow 节点永不派发；worker 用
   `TaskScheduler.claim_next(dispatch="job")` 同时约束这两类。
2. **端口化**：runtime（kernel 层）不得静态 import orchestration（capability 层）。节点执行与 run 记录分别经
   kernel 端口 `node_step_executor` / `graph_run_recorder` 由组合根绑定（`partner/boot/composer.py`）。
   引入时 check_architecture 捕获到 `runtime -> orchestration` 向上依赖，修复后 upward violations 回到 0。
3. **隔离评估只接受仓库已有的 pytest 树**：`partner/runtime/matched_execution.py` 的 `ISOLATED_TEST_TREES`
   从仅 `benchmark/` 扩为 `tests/` + `benchmark/`。原因：本项目清理后 `benchmark/` 为空，自进化永远
   "no trusted isolated runner result"；`tests/` 是真实回归套件，候选补丁仍只能改 `partner/**`，不能改测试文件。
   测试文件按 hash 冻结进 manifest，执行走子进程 junit 回执。
4. **隔离快照用硬链接 + 排除 web static**：整仓 copy 在本机 300s 事件预算内跑不完；baseline 用硬链接快照，
   candidate 的补丁目标文件改为真实复制后再打补丁，因此不会通过硬链接写回生产仓库；`partner/web/static`
   属于构建产物（65MB 小文件），隔离快照不复制。

## 影响

- 自进化 lab 可以携带显式 patch + reproducer/regression 测试，让 isolate→baseline→candidate_run 产生真实
  隔离执行回执，而不是永远 inconclusive。
- 该文件在 `freeze_boundary.yaml` 的 frozen_layers 内，自进化不得自行修改评估器；本次变更是操作者（人类）
  决策，保留人工审计。
- 新增端口与派发语义记录在 `docs/spec/workflows.md`、`docs/architecture/glossary.md`。
