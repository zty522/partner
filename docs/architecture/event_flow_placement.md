# Event 与 Flow 放置规范

updated_at: 2026-10-08
authority: canonical

## 一句话定义

Event 处理器按**领域（series）**分文件放在 `partner/events/`，Flow 定义按**用途**分文件放在 `partner/event_flows/`，两者都在各自的注册入口集中注册。新增或修改任何 Event/Flow 都必须遵守本规范。

## 1. 目录职责

| 目录 | 职责 | 不应放什么 |
|---|---|---|
| `partner/events/` | Event 处理器实现（节点逻辑、判定、消息文案） | Flow 编排、版本管理 |
| `partner/event_flows/` | Flow 定义（节点顺序、依赖、条件、版本） | 业务逻辑实现 |
| `partner/event_fabric/` | EventDefinition / EventFlowDefinition / catalog / flows 基础设施 | 具体业务 Event |
| `partner/runtime/` | 调度、child 挂起/恢复、队列、租约 | 业务 Event 语义 |

## 2. Event 放置规则

### 2.1 按 series 前缀落文件

`event_type` 的 series 前缀决定文件归属，不允许跨前缀乱放：

| event_type 前缀 | 文件 |
|---|---|
| `interaction.*` | `partner/events/interaction.py` |
| `project.*` | `partner/events/project.py` |
| `active_learning.*` | `partner/events/active_learning.py` |
| `self_evolution.*` | `partner/events/self_evolution.py` |
| `autonomous_evolution.*` | `partner/events/autonomous_evolution.py` |
| `cycle.*` | `partner/events/cycle.py` |
| `presentation.*` | `partner/events/presentation.py` |
| `emit_progress.*` | `partner/events/emit_progress.py` |
| `delivery.*` | `partner/events/delivery.py` |
| `memory.*` | `partner/events/memory.py` |
| `benchmark.*` / `v4_benchmark.*` / `v5_research.*` | `partner/events/benchmark.py` / `v4_benchmark.py` / `v5_research.py` |
| 其余支撑系列 | 对应同名文件（`commitment.py`、`improvement.py`、`meta_cycle.py` 等） |

规则：
- **event_type 前缀 = 文件名**（缺省时不得新建与任何现有前缀不对应的文件）。
- 每个模块必须导出 `DEFINITIONS: list[EventDefinition]`。
- 事件名用 `<series>.<snake_case_动词>`；handler 函数与事件名同语义（`project.outcome_verify` → `def outcome_verify(...)`）。
- 新增 Event 后必须在 `partner/events/__init__.py` 的 `builtin_definitions()` 中追加注册，否则不生效。

### 2.2 单文件规模阈值

单个 Event 文件承载的 Event 过多或过大时必须拆分子模块：

- 触发阈值：**Event 数 > 25** 或 **文件 > 120KB**。
- 拆分方式：在该系列目录下建子包（如 `partner/events/presentation/report.py`、`.../message.py`），series 前缀与 event_type 不变；父模块 `DEFINITIONS` 汇总子模块列表。
- 拆分属于结构性变更：必须全量回归（`benchmark/evolution/` + 相关 runtime 测试）后才能合并。

当前超阈值文件（拆分为后续任务，按本规则执行）：
`cycle.py`(≈183KB)、`presentation.py`(≈134KB)、`autonomous_evolution.py`(≈133KB)。

## 3. Flow 放置规则

### 3.1 按用途落文件

| Flow 类型 | 文件 |
|---|---|
| 基础/通用 Flow（presentation、delivery、active_learning 主图等） | `partner/event_flows/builtins.py` |
| 项目周期 Flow（`project_cycle` / `project_cycle_round` 及其历史版本） | `partner/event_flows/cycle.py` |
| Benchmark Flow | `partner/event_flows/benchmark.py`、`v4_benchmark.py`、`v5_research.py`、`loop_bench.py` |
| 验收 Flow | `partner/event_flows/acceptance.py` |

规则：
- 新增 Flow 后必须在 `partner/event_flows/registry.py` 的 `build_flow_registry()` 中注册。
- 节点命名 `snake_case`；每个节点必须显式 `depends_on`；禁止环与不可达节点（registry 注册时校验，违反即拒绝）。
- `continue_on_failure` 只用于"失败可降级继续"的节点，不允许用它掩盖业务终态。

### 3.2 版本管理

- 任何行为变更（节点增删、依赖调整、判定规则变化）都必须**升 Flow 版本号**。
- 旧版本必须保留（`HISTORICAL` 列表或 `registry._versions`），供已 pin 的 Job 恢复，不得原地覆盖已发布的版本。
- 注释必须写明版本变更理由与兼容边界（如"3.6.0: round_handoff 字段实现内容级轮间传承"）。

## 4. 修改纪律

| 场景 | 必做 |
|---|---|
| 新增 Event | 放对应系列文件 → 在 `events/__init__.py` 注册 → 补测试 |
| 修改 Event | 只改 handler 与相关测试；不动 Flow 定义除非行为需要 |
| 新增 Flow | 放对应文件 → 在 `registry.py` 注册 → 升版本 |
| 修改 Flow | 升版本 + 保留旧版本 + 全量回归 |
| 拆分大文件 | 按 2.2 子包方式；全量回归后才合并 |

## 5. 与架构文档的关系

- `docs/architecture/event_fabric.md`：六个概念系列（interaction/project/active_learning/self_evolution/selector/frontend）的职责边界。
- `docs/architecture/event_flow_runtime.md`：Event 与 Flow 的运行时边界、包清单、主干结构。
- 本规范：文件级放置、命名、注册与规模阈值的执行细则；三者冲突时以本规范为文件组织的事实标准，概念边界以 event_fabric / event_flow_runtime 为准。
