# ADR 0079：项目数据持久化与自进化账本 Epoch 隔离

**状态**：Accepted / Implemented / Production loaded  
**日期**：2026-09-09

## 问题

长期实跑暴露了两个会制造假进展或阻断真进展的问题：

1. 02 的依赖阶段只检查 `instances/02/state/tasks`。任务目录按 TTL 清理后，planner 会把已经完成的生成、
   多样性、合成基线和优化步骤当作未完成并从头执行；方法 Candidate 的逐行 CSV 也会消失，后续 docking
   无法继续。
2. `governance.evolution_events` 的 schema-v1 权威写入器与已退役 decision-loop 的 schema-v2 写入器曾共用
   `evolution_events.jsonl`，历史文件存在哈希算法不一致、并发序号碰撞和链分叉。任何新实验都因此被旧账
   `event_hash_mismatch@seq=3` 阻断。

## 决策

- 02 的 bootstrap 完成判据改为“当前产物存在，或 append-only trajectory 中存在 completed、非 false-success、
  full-artifact 的对应 Event”。Task 目录不再是阶段真值。
- 基线逐行 CSV 和每个 method/seed 的 Candidate CSV 双写
  `share/projects/molecular_generation/datasets/`；首次 maturity audit 会把仍存在的旧 CSV 按内容哈希幂等迁移。
- docking 以 `source_sha256` 去重，并同时检查临时路径、持久路径和 docking ledger。同一内容的复制或换 seed
  都不能冒充新 holdout。
- 旧 `evolution_events.jsonl` 原字节保留为非权威历史证据，并在 epoch manifest 中保存 SHA-256、字节数和失败
  审计。未来治理事件只写 `evolution_events_epoch2.jsonl`；旧 decision-loop 只写
  `decision_loop_events.jsonl`。
- 兼容查询可以读取历史账和当前账，但完整性门、晋升和生产激活只验证当前权威 epoch。不得修补旧 hash 后
  声称历史有效。

## 真实验收

- 19 份仍存在的方法 Candidate CSV 和 synthesis baseline 已迁入持久数据集。
- Task 目录为空但轨迹已有四个 bootstrap 成功 Event 时，02 会继续方法 Candidate，不再回到生成基线。
- 5 个真实项目、同一冻结输入和相同 9000 字符预算的 research-adoption shadow 实验中，baseline 的指定
  Receipt/trajectory/action 召回为 0.0，Candidate 为 1.0；5/5 保持同项目隔离、预算和生产不变。
- 当前 epoch 写入 14 条新治理事件后，哈希、序号、prev-hash 和幂等键检查全部通过。
- 04 的 Git clone 超时改为有界失败后使用 GitHub codeload ZIP；`.git` 半成品不再被当作已学习源码。
- 01:38 验收时当前 epoch 已增长到 68 条治理事件，哈希、序号、prev-hash 和幂等键检查仍全部通过；服务继续运行后该计数会自然增加。
- 早期指标缺 `created_at` 且 Task 被清理时，从 append-only trajectory 的 work-item 时间恢复观察日期；迁移时间与 ledger mtime 不得替代原日期。
- 小红书只读状态机完成 20/20 个不同页面验收；真实 `TargetClosedError` 由仅限幂等 open 的 worker 单次重建恢复。
- 外部主动学习将“Event 执行完成”与“多源质量门通过”分离：部分真实证据可交付为负向学习终态，但不得形成 Candidate 或业务进度；真实 04 canary 已验证 PDF ACK 与三账本归类。
- 最终全仓生产环境回归 `1020 passed, 2 warnings in 162.51s`，0 failed。

## 边界

- research-adoption 只得到 `validated_shadow`；它改进上下文证据召回，不等于下游业务质量持续提升，因此
  policy decision 仍为 inconclusive，`production_effective=false`。
- Sprint 24 仍缺第三个自然日期和真实实验合成证据。系统不得改时间、伪造湿实验或以 docking 代替合成。
- 旧历史账的 17,549,989 字节继续保留；它不是当前晋升权威，但也没有被删除或重写。
