# ADR 0082：以真实项目结果约束多实例学习与自进化

**状态**：Accepted  
**日期**：2026-09-09

## 背景

生产实跑已经证明五实例能够长时间执行，但 01/03/05 出现高任务数、低业务增量，04 大量读取外部资料却很少采用。旧行为型 Candidate 只证明参数随轮次变化，不能证明项目因此变好。

## 决策

1. 动作选择在 UCB 之前增加停滞门：同 arm 连续两个非正向真实终态后暂时抑制。
2. 项目推进、外部主动学习、Partner 自进化继续使用独立账本和完成门。
3. 04 强制穿过“学习 Candidate shadow—下游消费”链；继续搜索不能替代采用。
4. 代码/策略 Candidate 的行为探针只证明机制隔离。生产晋升还必须有同预算、方向明确的领域业务 canary。
5. 缺少业务 canary 的 recipe fail-closed；既有无业务增益证据的 03/05 参数轮换退出生产策略表。
6. 新增 `portfolio_improvement_audit` 作为 Sprint 27 唯一总验收 Event；它没有晋升权限。
7. Candidate 实验 ID、策略 Event ID 和实际执行机制必须分字段记录；唯一 ID 不能绕过停滞检测，Reward 按真实机制验收。
8. 文件交付合同和治理证据合同分离：对用户保持 PDF-first，对 Receipt/Reward 保留 Event 生成的 JSON/CSV/图片 sidecar。
9. 业务 Reward 必须通过 Event-specific measurement contract；终端完成、新文件或新 seed 本身均不是改善。

## 后果

- 短期内正 Reward 和“成功轮次”会减少，但能阻止报告、参数变化和重复实验制造假进展。
- 01 可以在不获得发布权限时推进到来源绑定草稿；仍不能自动发布。
- 03 从单一积分器参数轮换推进到匹配积分器比较，但真实 MD 引擎仍是后续门。
- 04 的学习成功必须产生可消费制品和后续结果。
- 05 不能再用 `baseline parameter unchanged → candidate parameter changed` 直接证明自进化成功。

## 回滚

代码改动可按模块回滚；append-only Receipt、trajectory、Issue、Candidate 和审计结果不删除。若停滞门错误压制所有动作，运行时只保留一个最少采样逃生动作，并记录 `fail_open_reason`，不会静默死锁。
