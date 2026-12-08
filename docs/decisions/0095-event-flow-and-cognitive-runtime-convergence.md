# ADR 0095：Event Flow 与认知运行时收敛

状态：accepted for implementation；production acceptance pending  
日期：2026-09-11

## 背景

Partner 同时存在 MindEvent、Harness Event、Event Fabric 三套概念；149 个 v2 注册中包含许多跨阶段大流程。项目推进、外部学习、自进化、消息和报告会彼此嵌套或被固定周期触发，形成重复、模型参与不足、用户看不懂和重启后丢失阶段的问题。

## 决策

1. Event 是唯一语义工作检查点，Event Flow 是唯一组合方式。handler 返回 Summary/候选，禁止直接递归调另一个 Event。
2. 每个 Job/Task 固定 Catalog version 与 Flow state；实例重启后加载新 Catalog，运行中的 Task 不热替换 handler。
3. 项目推进、主动学习、自进化是三条不同 Flow。统一仲裁只决定是否插入子 Flow，学习结束必须恢复原项目问题。
4. Memory 的原始写入是 Event 投影；语义更新是显式 Event。习惯、成长不参与业务事实证明。
5. 消息与 PDF 是 presentation/delivery 旁支，ACK 不等于业务成功；PDF 只使用领域 Event 产生的真实图。
6. Watchdog 留在 Event Flow 外，只监督活性并写异常 Event。
7. 保留实例 Task Queue 和资源自适应并发；不恢复 Campaign 式定时选题。
8. 旧 v2 是兼容能力池，禁止成为新组合根；迁移完成且通过回归后才能删除。
9. 动态 Event 只接受仓库、操作员清单和已晋升 Candidate 三种来源，并在重启边界生效；不提供普通用户命令行。

## 结果

架构能够表达主干、并行旁支、条件选择和子 Flow 插入，并把每一步的语义产物提供给后续步骤和前端。代价是生产 executor 需要渐进迁移；在下一轮测试前，当前实现不得标记 production accepted。

## 不采用

- 所有能力继续堆进 `partner/v2/__init__.py`：注册数量增加但组合边界继续恶化。
- 让 Watchdog 定时决定“该学什么/该改什么”：会重新制造 Campaign 和消息洪流。
- 让 LLM 自己给 Candidate 打 Reward 并晋升：无法防止自评偏差和 reward hacking。
- 每个细小函数都做 Event：账本噪声会超过语义价值。

## 验证状态

依用户要求，本轮不运行测试与实例。实现状态和生产验收状态严格分开，后续验证结果必须追加记录，不得回写成本轮已通过。
