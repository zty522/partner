# 系统级自进化（System-Level Self-Evolution）

状态：active（2026-10-08 落地，flow 3.2.0）
相关文件：
- `partner/events/system_evolution.py`（新事件：trigger_regression / track_regression / benchmark_gate）
- `partner/events/autonomous_evolution.py`（collect 扩展 + design 回归审阅引导 + rollback 感知基准门）
- `partner/event_flows/cycle.py`（AUTONOMOUS_EVOLUTION 3.2.0；3.0.0/3.1.0 保留为 HISTORICAL）
- `partner/events/cycle.py`（evolution_request 传 regression_mode）
- `partner/events/improvement.py`（experiment_request 默认 regression_mode=True）

## 要解决的问题

此前自进化只审计"刚跑完的那个 job"的产物；发消息触发测试、全程追踪、审消息/PDF
可读性、改代码、回归验证、再测试这些"监督回路"动作由人工（豆包助手）完成。
本设计把这些动作全部收编进 Partner 自己的自进化闭环，让人只发指令。

## 闭环（一次系统级自进化）

1. 用户发"系统自进化/自改进"指令（mode=self_improvement）→ self_improvement_cycle
2. `improvement.experiment_request` 启动 `autonomous_evolution` 子流程，context 带
   `regression_mode=True`（默认开启系统回归探测）
3. `autoevolution.trigger_regression`：复用 `partner_submit.submit()` 投递一个有界
   回归任务（标准测试口径，project=literature_github_learning，实例 02，QQ 回执），
   并以 `execution_constraints.evolution_cycle=False` 禁止回归 job 再次触发自进化
   （**防递归**，利用 evolution_gate 原生约束）
4. `autoevolution.track_regression`：轮询 jobs.db 直到终态（预算 90 分钟），收集该
   job 的轮次记录、QQ 消息全文、PDF 全文
5. `autoevolution.collect`：把回归产物并入审计证据（regression_messages /
   regression_pdf / regression_rounds）
6. `autoevolution.audit / counter / design`：LLM 审阅回归消息与 PDF 是否面向用户
   （做了什么/查了什么及内容/发现了什么/卡点/下一步；禁签名/allowlist/verifier/
   文件名/内部文档代号/空话；PDF 禁证据索引/E编号/自指矛盾/机制腔），不足即设计修复
7. `tests → freeze → attempt_loop → decision → apply_source`：补丁候选经隔离实验
   验证后原子写入生产源码
8. `runtime_reload → benchmark_gate → runtime_verify`：`autoevolution.benchmark_gate`
   对**已修改的真实源码**跑 `benchmark/evolution/` + `benchmark/runtime` 契约套件；
   任一失败 → `rollback` 恢复 pre-apply 哈希（rollback 事件已感知 gate 失败）
9. `record` 记录进化实验与 promotion 决策，交付消息/报告给用户

## 触发方式

- 普通 project job 的 evolve：`regression_mode=False`（不投递回归 job，零副作用）
- self_improvement / learning_improvement：`regression_mode=True`（默认）
- 显式约束：投递参数 `execution_constraints.system_regression=true` 时 project job
  的 evolution_request 也开启回归探测

## 安全护栏

- 回归 job 投递带 `evolution_cycle=False` → 不递归自进化
- trigger/track 无 regression_mode 时跳过（status=skipped，不写副作用）
- track 超预算 → evidence 记录 timeout，不阻塞（collect 只审现有产物）
- benchmark_gate 失败 → runtime_verify 仍跑，但 rollback 依据
  `gate_passed is False` 触发回滚，不会把未过基准的补丁留在生产
- 改动仍走既有硬闸：target_consistency / freeze / isolate / critic / rollback_verify
