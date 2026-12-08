# 旧 Harness 退役与能力迁移矩阵

updated_at: 2026-09-12  
authority: current  
status: production cutover complete; retired source deleted

## 目标

本文是 Sprint 36 的代码迁移地图。原则是“保留有证据的能力，不保留重复的执行架构”。
删除旧 Harness 不等于重写所有工具，而是让每个可复用能力只在一个明确层级存在。

## 一、迁移分类

| 旧责任 | 当前主要位置 | 最终归属 | 处理 |
|---|---|---|---|
| 批量 LLM 规划 | `mind/executor.py`, `planner/`, `mind/harness.py` | `event_flows/` + `events/decision.py` | 删除批量计划，改为逐 Event 选择 |
| Step DAG 执行 | `PlanExecutor`, `HarnessStep` | `runtime/event_worker.py`, `event_fabric/runner.py` | 用 Flow node 取代 |
| handler registry | `mind/harness.py::default_registry`, `v2/` | `event_fabric/catalog.py`, `events/` | 逐项迁为 canonical Event |
| 项目续跑决策 | `mind/executor.py`, governance 旁路 | `selector.*` Event + Flow controller | 删除隐式续跑 |
| 失败语义与修复选择 | `harness_core/remediation_handler.py` | `self_evolution.*`, `selector.*` | 业务决策 Event 化 |
| 超时/尝试 | `robust_executor.py`, `PlanExecutor` | `runtime/execution_policy.py` | 保留为非认知运行原语 |
| Task 持久化 | `harness_core/task_instance.py` | `runtime/task_state.py` | 保留数据，改用 Flow/Event 身份 |
| artifact 验真 | `harness_core/artifact_validator.py` | `evidence/artifact_validator.py` | 原样迁移后由 verify Event 调用 |
| 权限/能力检查 | `harness_core/capability_model.py` | `runtime/capability_policy.py` | 保留硬门，不让 LLM 覆盖 |
| 消息编写 | `mind/executor.py`, dialogue, QQ bridge | `presentation.*` Event | 删除运行时内模板 |
| PDF 决策/编写 | `mind/executor.py`, v2 handlers | `presentation.*` Flow | 保留引擎，去除 Harness 副作用 |
| QQ/API 发送 | QQ bridge, delivery queue | `channels/qq.py` + `delivery.*` Event | bridge 只做 transport，ACK 返回 Event |
| 运行实例常驻 | native/manual runtime | `runtime/instance_host.py` | 保留宿主责任，删除业务决策 |
| Watchdog | 多个 runtime/governance 旁路 | `runtime/watchdog.py` | 仅发现活性异常并写 Event |

## 二、canonical Event 迁移清单

每个旧 handler 在迁移前必须生成一条 inventory record：

```json
{
  "legacy_symbol": "partner.v2.atomic_xxx",
  "call_sites": ["..."],
  "side_effects": ["filesystem"],
  "authorization": "local_write",
  "idempotency_key": "task+event+parameters",
  "canonical_event": "project.xxx",
  "migration_state": "unmapped|shadow|cutover|deleted",
  "regression_evidence": []
}
```

迁移状态只能单向变化：

```text
unmapped → shadow → cutover → deleted
```

- `shadow`：新 Event 运行但不产生外部副作用，与旧路径对比。
- `cutover`：生产只走新 Event，旧 symbol 暂留但不得有生产引用。
- `deleted`：静态引用为零、迁移验收通过后删除。

## 三、实施切片

### Slice 1：纯文本直接回答

先证明 `direct_answer` Flow 能独立完成三遍理解、答复、写作、critic、发送与 ACK，
不进入 `InteractionOrchestrator` 的旧 direct/batch 分支。

### Slice 2：只读文件任务

选择最小真实工具 Event，验证输入、权限、文件真值、结果编写、失败归类和不重试。

### Slice 3：有产物的项目动作

迁移一个可确定验真的领域 Event，用它验证 Artifact/Claim/Receipt/PDF 旁支。

### Slice 4：主动学习子 Flow

从项目 Flow 插入外部学习，完成后带着已验证 claim 恢复原项目。

### Slice 5：自进化子 Flow

从真实 Issue 到 Candidate、隔离对照和 reject/promote 决策，全程不回调 Harness。

### Slice 6：外部副作用

最后迁移 QQ、后台 Edge 和发布类 Event，必须具有幂等 key、明确授权和重启不重放证据。

## 四、删除门

不允许在迁移中提前删除唯一可用能力。一个旧组件只有同时满足以下条件才能删除：

1. 所有生产 call site 已切换；
2. 新 Event 具有输入/输出、权限、幂等、超时和证据合同；
3. 正常、预期失败、超时、重启四类路径已验收；
4. 不会回退现有五实例业务能力和渠道 ACK；
5. `rg` 和导入图证明生产零引用；
6. 文档目录、当前状态和回滚说明已更新。

## 五、反回流门

迁移完成后 CI 增加静态规则，禁止生产代码新增以下导入或调用：

- `partner.mind.harness`
- `partner.harness_core`
- `partner.v2` 中的执行 registry
- `run_harness_plan`
- `PlanExecutor`
- `default_registry`
- 作为顶层任务类型的 `batch_plan`

历史文档和归档测试可以提及名称，但不能被生产导入。
