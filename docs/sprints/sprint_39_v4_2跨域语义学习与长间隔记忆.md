# Sprint 39：v4.2 跨域语义学习与长间隔记忆

## 目标

v4.1 已证明三轨协议可以在多个真实 Suite 中重复运行，但项目数据仍限于 DAVIS，学习任务以单来源事实问答为主，记忆间隔短，自进化缺陷类别少。Sprint 39 把验收提升为四个可证伪问题：

1. 同一 Event/Flow 协议能否跨分子亲和力和转录组年龄预测两个项目域运行？
2. 主动学习能否同时消费多篇文献，形成结构化设计规则，而非只复述一个字符串？
3. 已结算记忆经过至少 6 个中间 Episode 后，能否改变新的下游行动？
4. 自进化能否跨时间戳、Suite 结算和 QQ 身份三个缺陷类型，同时保留干净负控？

## 冻结设计

每套 12 个 Episode，项目、主动学习和自进化各至少 2 个；实际采用 4/4/4。项目轨包含正负配对，主动学习使用 A 无阅读、B 阅读但不消费、C 阅读并消费三臂，自进化使用 diagnose-only 与 bounded-repair 两臂。每轨只在最后一个 Episode 发送一次里程碑。`required_confirmed_episodes` 和 `minimum_memory_lag` 属于 Suite Commitment，缺任一项即 invalid。

项目执行器新增 `age_group_calibration_v1`：按 sample ID 与 seed 冻结 calibration/evaluation 分区，只在 calibration 分区学习 group residual，并在相同 evaluation 样本上比较原始预测与候选；负控声明 `none`，不得产生改善。主动学习新增 `multi_source_synthesis_v1`、`settled_structured_memory_v1` 和确定性 `json_contains` 隐藏评价器。自进化新增未认证 QQ identity 的历史事故与 fresh-process 守卫 replay。

## 实现中发现并修复的问题

- `delivery._qq_recipient` 原先只判断字符串非空。现在生产工作区还必须读取 `instances/<id>/state/record/bot_id.json`，确认收件人属于该实例的 authenticated C2C allow-list。
- v4.2 Suite Settlement 新增 `required_core_episodes_confirmed` 与 `long_horizon_memory_consumed`；基础链路完成不再等于核心假设成立。
- 共享 worker 改为先取得 JobRepository 租约，再读取 Flow。未获租约的 worker 没有资格把 9p 替换空窗解释为损坏。
- 专用 v4 compose Event 向 delivery 传递 `message_reviewed=true`，避免实例 02/03 的 evolution-cycle 通用门误伤已经冻结的 benchmark 消息；普通循环消息仍需 critic。
- 报告图使用稳定短标签与表格映射，避免 12 个长 Episode ID 重叠；轨道图使用英文标签以消除宿主中文字库差异。

## 完成条件

- 两套不同 seed、不同实例的真实 Suite 均为 `completed_valid`；
- 24 个 Episode 全终态，全部正控 confirmed，全部负控 rejected；
- 两个项目域均有真实产物与冻结 split/数据哈希；
- 多来源 C−B=1，长间隔消费链存在且 lag≥6；
- repair@1=1、false-promotion=0、production retention=1；
- Web、PDF、Markdown、机器 JSON 同源，聚合不混用不同量纲的总体 effect 作为主结论。

## 下一阶段边界

v4.2 仍是两个本地数据域、两篇固定文献和已知历史缺陷上的有界样本。v4.3 应做未见来源/未见缺陷留出集、人工双标注语义评分、20/50 Episode 保持曲线，以及至少一个真实项目中由学习内容改变候选选择并产生后续领域指标增益的链，而不只验证结构化答案。
