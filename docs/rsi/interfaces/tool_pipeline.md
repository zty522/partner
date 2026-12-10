---
id: rsi_interface_tool_pipeline
title: 工具执行流水线（关卡、审批、结果冻结）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, tools, pipeline, approval, safety, interfaces]
schema_ref: ""
max_chars: 12000
---

# 工具执行流水线

现实约束：工具调用是自进化/桌面/远程最危险的入口（写文件、执行命令、外部网络）。
所有工具调用只允许走一条路径：`partner.tools.pipeline.ToolPipeline`。

## 固定 8 阶段（不可重排）

`PIPELINE_STAGES`：

1. `call_logged`：**执行前**先写 `tool/call` 会话事件（崩溃也能看到调用发生过；参数已脱敏）；
2. `pre_execute`：waterfall 策略钩子（`hooks.py`：`PathGuard`/`ReadOnlyGuard`/自定义）；
3. `monotonic_guards`：折叠所有钩子决策，`deny/ask` 不可能被后续 `allow` 放宽；
4. `approval`：一次性审批；`requires_approval` 或钩子 `ask` 触发；**无审批者=拒绝**；
5. `execute`：工具本体；timeout + 至多一次纯工具重试（不重试 deny/timeout/有副作用工具）；
6. `post_execute`：post waterfall，可替换结果（改变的是 content，不是事实）；
7. `normalize`：归一化为 `ToolResult`，做有界截断（头/尾保留，`meta.truncated=True`）；
8. `result_frozen`：JSON 快照冻结（`meta.frozen=True`、`meta.is_error`），**content 之后不可变**。

阶段顺序由 `tests/test_tool_pipeline_stages.py` 锁定；观测用 `stage_observer`（只用于测试/埋点）。

## 审批 provider

| provider | 行为 | 使用场景 |
|---|---|---|
| `partner.web.approvals.ApprovalProvider` | 创建审批卡片并阻塞等待人工点击（web 层） | 网页/桌面/远程入口 |
| `partner.tools.approval.HeadlessDeny` | 全部拒绝 | headless/无人值守 |
| `partner.tools.approval.ReadOnlyAutoApprove` | 只允许 `none/read` 副作用 | 只读审查任务 |
| `partner.tools.approval.CallbackApproval` | 自定义回调（同步/异步） | 测试、嵌入式 |

规则：provider 缺失、异常、超时 → 拒绝（fail-closed），并写入 `approval` 元数据。

## 结果冻结

- content 必须是 JSON 可序列化快照；bytes/对象被替换为可读占位（`<bytes:N>` / `str`）；
- `is_error` 与 `ok` 相反，UI/自进化不需要猜；
- `tool/result` 每个 `call_id` 恰好一次（pipeline 去重）。

## 验收

- 8 阶段顺序测试；审批 fail-closed/批准/只读策略测试；
- 非 JSON 工具结果被冻结为 JSON；失败结果 `is_error=true`；
- 现有 `tests/test_tool_pipeline.py`（35 项）保持通过。
