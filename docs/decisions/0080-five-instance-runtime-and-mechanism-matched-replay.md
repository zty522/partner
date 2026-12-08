# ADR 0080：五实例动态运行与机制匹配复验

日期：2026-09-09  
状态：accepted

## 决策

1. `instance_native_enabled_instances` 覆盖 01–05，`instance_native_max_active=5` 只是操作员上限；实际并发继续由 CPU、五分钟负载和 `MemAvailable` 动态计算。
2. 长期推进仍由每个实例的终态完成信号触发，不恢复 Campaign 周期群发。
3. QQ 最终文件优先 PDF；浏览截图可以发送图片，但 JSON/JSONL/MD/CSV sidecar 留在 Task、Receipt 和治理账，不与截图一起作为聊天附件发送。
4. 原生任务真实动作与机器验收通过后，文本渠道 ACK 缺失不得被表述成业务失败；渠道状态单独留证。
5. Episode 同时含工具失败和汇总 outcome 时，诊断优先使用具体 `tool.*.failed`/`runtime.*` 机制。
6. `continuous_project_step` 失败必须以同一 Episode、同一 Event、同一组白名单参数做 fresh Candidate replay；通用 claim/output-reference fixture 不能代替该验证。
7. Candidate 的 `rejected`/`inconclusive` 是有效负向学习观察，不是 Event 崩溃；它不得自动生产生效。非白名单复验返回 `inconclusive` 并保持 fail-closed。

## 真实证据

- 资源快照：22 个逻辑核、约 12 GB 可用内存、五分钟负载约 2.3，动态容量为 5。
- 01–05 均由同一 instance-native supervisor 启动并完成 QQ Bot 握手；注册 Event 数由 140 增为 141。
- 01、02、03、04 首轮分别产生项目 PDF 和成功 Receipt，并由终态信号续接；05 首轮 pytest 合并验证在 180.2 秒超时。
- 05 失败 Episode `episode_e545e0c30c979240` 的同 Event/同参数 fresh replay 在拆分回归后 10.281 秒通过；实验为 `native_episode_e545e0c30c979240_event_replay_v1`，仅 `passed shadow`，`production_effective=false`。
- 第二个 05 Candidate 因缺少“两种子支持 MaxMin + 一个被否证替代”业务证据被正确拒绝。拒绝终态修复后不再递归标为 `execution failed`。
- 进一步确认 pytest 只在多线程生产 Worker 内发生 futex 等待，外部同套件约 5–10 秒通过。05 的日常 Event 改跑两个 45 秒以内的直接行为契约探针，完整 pytest 保留为外部开发/CI 门；确定性验证失败标记 `retryable=false`。重启后的真实 05 `candidate_gap_matrix` 在 5.1 秒完成、仅发送 PDF 并继续下一轮。
- 完整回归：`1023 passed, 2 warnings in 169.74s`；随后新增负 Candidate 终态测试，聚焦回归 `149 passed` 与 `38 passed`。

## 未宣称

- 五实例可连续运行不等于五个项目均已长期成熟。
- 一次 fresh replay 通过不等于 Candidate 已生产晋升。
- 02 的真实实验合成、Sprint 24 第三个自然日，以及授权后的语义多模态模型验证仍未完成。

## 回滚

- 并发压力过高时降低 `instance_native_max_active`；状态和 Receipt 不删除。
- 新复验 Event 可从注册表撤下；既有 Episode、实验和拒绝记录保持不可变。
