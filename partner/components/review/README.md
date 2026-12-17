# review — protocol-evolve v2 事件/Flow 能力组件

- **kind**: `capability`
- **provides**: `review_events:review.events@1`、`review_flows:review.flows@1`
- **entrypoint**: `component.py:build(ctx) -> ReviewComponent`
- **来源**: `partner/events/review.py`（13 个 `review.*` 事件处理器）+
  `partner/event_flows/definitions/review_*__1.0.0.json`（6 条 Flow）
- **owner**: `partner` / **enabled**: `true`

本组件是 P2 协议自进化事件集成的**可安装/可移除外壳与开关**；它不拥有任何
review 状态，所有写操作都委托给 product 层的命令函数（`review_items` /
`review_checks` / `review_curiosity` / `review_replay` / `review_loop` /
`evidence_gate_adapter` / `protocol_approval` / `protocol_patch`）。组件位于 capability
层，因此对 product 模块采用运行时惰性解析（或由 `ctx.services["review_events"]`
注入），不在模块级向上 import。

## 事件（消费 / 处理 / 产出）

| 事件 | 作用 | 用户专属门 |
|---|---|---|
| `review.signal` | 记录用户信号并规范化 turn 文本，供候选检测 | 否（signal 自己带 consent） |
| `review.item.created` | 显式 item 落盘或纯规则 `detect_turn` 生成候选 item | 否 |
| `review.item.labeled` | 用户一次性标签（只读）+ 试标进度刷新 | **是**（actor=user, source=user） |
| `review.item.reval_requested` | 标记 item/check 为 `needs_review` | 否 |
| `review.item.reval_done` | 记录 observed 或运行确定性 replay | 否 |
| `review.contract.requested` | 预注册/校验实验契约（不启动实验） | 否 |
| `review.verdict.recorded` | 记录证据门 verdict 与轮次预算（不自动 promote） | 否 |
| `review.check.proposed` | 代理提案（`propose_check`）或确认上游提案；不批准 | 否（仅 agent/runner） |
| `review.check.approved` | 用户批准提案/检查项（trial=20） | **是** |
| `review.check.saturated` | 读时生命周期刷新 / 饱和确认（无定时器） | 否 |
| `protocol.version.promoted` | 用户批准后的协议版本提升（`approve_rules` / `approve_patch`） | **是**（且上游 verdict 必须是 `supported`） |
| `review.curiosity.requested` | 向内好奇心提案（`review_curiosity.propose_from_curiosity`） | 否（仅提议） |
| `review.external.requested` | 向外主动学习提案（`review_curiosity.propose_from_external`） | 否（仅提议） |

所有事件 payload 必含 `event_id`、`correlation_id`、`actor`（`user|agent|runner`）、
`version`；处理器按 `event_id` 幂等（`<ws>/state/review/event_receipts.jsonl`），
并按 `item_id`（已存在 item / 已确认 label / 已是最新 observed）幂等。

## Flow

| Flow | 节点 | 说明 |
|---|---|---|
| `review_candidate` | `review.signal` → `review.item.created` | 回复交付后/显式信号 → 纯规则候选检测与落盘 |
| `review_label_gate` | `review.item.labeled` → `review.check.saturated` | 用户标签 → 试标/生命周期/饱和门（不自动批准） |
| `review_contract` | `review.contract.requested` → `review.verdict.recorded` | 契约 → verdict/轮次记账 |
| `review_promote` | `review.verdict.recorded` → `protocol.version.promoted` | verdict → 用户批准提升（不支持 verdict 拒绝） |
| `review_reval` | `review.item.reval_requested` → `review.item.reval_done` | 请求重评 → 确定性 replay / observed |
| `review_check_proposal` | `review.curiosity.requested` → `review.external.requested` → `review.check.proposed` | 代理提案；来源由 payload `source` 或默认 `curiosity` 选择 |

运行时没有"事件直接触发 Flow"的基础设施，因此由 `enqueue_flow` 通过既有
Job/EventFlow worker 机制入队一个内部 Job（同 `partner/evolution/lab.py` 的
模式，不新增进程/定时器/守护进程）。普通回复**不会**入队 Job：交付后钩子
直接调用纯规则 `review_checks.detect_turn`。

## 开关（disable switch）

优先级：`PARTNER_REVIEW_EVENTS` 环境变量 > `<workspace>/config/review.json`
的 `events_enabled` > `manifest.json` 的 `enabled`。

- 将 `manifest.json` 的 `"enabled"` 设为 `false`（或删除本组件目录）：组件在
  `ComponentRegistry` 中为 `disabled` 不启动；`review_events_enabled()` 返回
  `False`；交付后钩子、事件处理器、`enqueue_flow` 全部变为 no-op/跳过，partner
  行为保持原样（不产生 review item、不写 review 状态、不入队 Job）。
- 临时关闭：`PARTNER_REVIEW_EVENTS=0`。
- 单 workspace 关闭：`config/review.json` 写 `{"events_enabled": false}`。

## API

| 方法 | 说明 |
|---|---|
| `status()` | enabled、事件/Flow 列表、`review_checks.check_health` |
| `flow_names()` / `event_names()` | 已注册的 review Flow / 事件名 |
| `detect(...)` | 纯规则候选检测（不调用 LLM、不入队） |
| `enqueue_flow(flow_name, payload, ...)` | 通过既有 Job/Flow 机制执行一条 review Flow |
| `run(action, **kwargs)` | 工具式入口：`status` / `flow_names` / `event_names` / `detect` / `enqueue_flow` |
| `health()` / `describe()` | 生命周期健康与能力描述 |

## 约束

- 不直接写 `share/review/**`、`rules/**`、`protocol.json` 或任何 review 状态文件。
- 不调用 LLM（`review_curiosity` 内部调用由 P4 负责，且仅在显式 Flow/用户动作中）。
- 不自动批准、不自动 promote、不自动置 saturated。
- 移除本组件目录不影响 `partner` 启动、聊天、交付或既有 Flow；`review.*` 事件定义
  与 Flow 数据仍可被注册表/审计读取，但开关关闭后不产生任何副作用。
