---
id: rsi_interface_workspace_tasks
title: 当前工作区任务模式与文件任务验证
tier: L2
authority: canonical
updated_at: 2026-12-13
owner: partner
tags: [rsi, workspace, verification, file-task]
schema_ref: ""
max_chars: 7000
---

# 当前工作区任务模式与文件任务验证

## 问题

Job 默认在隔离工作目录执行。对于明确要求
“当前工作区根目录 / 列出文件 / 读取 README / 新建文件”的任务，这会让 Agent 只看到
沙箱目录，错误地报告“没有 README / 只有 execute 目录”。

## 规则

- `_is_current_workspace_task()` 识别“当前工作区/根目录/当前目录/README/列出/新建文件”等语义；
- `_resolve_current_workspace()` 将这类任务解析为**进程项目根目录**（`Path.cwd()`），
  且必须位于工作区父目录（共享工作树）内；
- 隔离目录仍用于实验/计算任务，不改变默认隔离；
- execute 在 reply 中声明的 workspace 文件（`【业务产物】`）即使被 artifact_checks
  标为 supporting document，也按文件任务产物处理；通过声明的精确路径注册，不做全树扫描；
- 文件任务不因正文中的“未运行项目”等限制说明被判为 simulated（该限制是诚实的范围说明）。

## 文件任务 verify

`project.outcome_verify` 识别 `task_kind=file_task`：

- 需要存在本轮新产生的可读文件产物；
- 校验文件路径/哈希/执行契约/root/来源；
- 不要求业务指标或科学主张；
- 成功时 `verified=true`、`summary=文件任务已完成并通过核验`，不再追加
  “未获得可验证业务数据”。

## 产物

workspace 任务写出的文件，由 execute 的 `artifact_checks` 精确注册进产物索引，
气泡可以下载/打开；不会把整个项目树登记成产物。
