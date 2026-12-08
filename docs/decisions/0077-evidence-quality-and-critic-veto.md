# ADR 0077：证据质量门、独立 Critic 否决与共享 Edge 会话

**状态**：Accepted / Implemented（02 Candidate 被真实否决；04 深度门工作；01 仅本地登录信号通过）  
**日期**：2026-09-08

## 决策

1. `docs/` 与 `benchmark/` 作为本机开发资料保留，但从 Git 索引移除并由根 `.gitignore` 忽略。提交本次索引删除后，远端不再维护这两棵目录；本地仍按文档纪律更新。
2. Direct API 每次调用记录 `instance_id/project_id/task_id/episode_id/event_type/purpose` 和 provider 返回的精确 token。运行监控按实例过滤中央账本，并将精确 provider usage 与子进程估算分开显示。
3. 原生内部 project/learning marker 直接进入 Event 路径，不再重复经过普通对话分类器；旧 approval classifier 仅在主分类器无结果时兜底。
4. 02 分子方法池扩展为 scaffold cap、Pareto、MaxMin fingerprint、scaffold round-robin。所有 arm 使用相同数据、预算、seed 和同口径指标；PDF 必须包含真实图与最近实验表。
5. 自进化代码 Candidate 的独立 LLM critic 是硬否决门。`causal_isolation != pass` 或 `recommendation != promote` 必须原子回滚，不得只记录批评后继续晋升。
6. 分子代码 Candidate 还必须先有至少两个不同 seed 支持同一方法，以及至少一个备选方法被否证。机制 probe、pytest、业务 canary 三者不可互相替代。
7. 04 只有在仓库质量、至少两个源码文件、至少两页论文全文均通过后，才可生成 adoption Candidate。摘要或低质量仓库仍可形成负向学习札记，但不能进入代码 Candidate。
8. Windows Edge 使用 Partner 专用的共享持久 profile `browser_profiles/windows_edge/shared_partner`，让多个实例复用一次登录；不触碰用户日常 Edge profile。把已登录页面截图发送到外部视觉模型仍需明确隐私授权。
9. 外部主动学习的“执行是否完成”与“证据是否足以采用”分账：抓取、阅读、综合、报告均完成但来源质量不足时，Event 返回可审计的 `evidence_incomplete` 终态，不得作为执行异常重试。
10. `external_knowledge_scout` 只记 `learning_progress`，不得同时冒充 `business_progress`；外部源码、论文和 insight 路径可以作为学习证据，但不得因此进入生产策略资格。

## 本轮真实实验

- 旧 02 Candidate 在 baseline fail / candidate pass、21 项回归通过后，被 critic 判为 `fail/reject`；旧实现错误晋升。已移除生产映射，并追加 `record/invalidated` 事件 `evoevt_8af085aa967bda7604f4`。
- 新同口径多样性合同在全新 seed 上得到：MaxMin 指纹距离差 `+0.139490/+0.134405`，QED 差 `-0.040176/-0.041903`，两轮 supported；round-robin 指纹距离差 `-0.009493`，被否证。
- 更窄的 MaxMin v2 Candidate 仍被 critic 否决：n=2、QED 代价和下游药效/合成证据不足。代码自动回滚，未写激活事件。这是有效负结果，不是系统故障。
- 04 首轮只有论文摘要且仓库质量不足，返回 `evidence_incomplete`。修复 arXiv PDF 回退后真实读取 4 个源码文件和 PDF 前 8 页；仓库质量仍为 0，因此整体继续不通过。此前错误生成的 adoption Candidate 已由 `evoevt_9ccb09f51064ce43b2b6` 追加失效。
- 04 生产轮读取 `ljchang/mecha`（8 stars）4 个源码文件及论文前 8 页并成功交付 PDF；adoption 目标两次均落在白名单外，因此被拒绝，未伪造代码采用。
- 发现旧进程把证据不足当执行失败并整轮重试，同时把一次外部学习误记为业务推进。现已拆分 `execution_ok/quality_gate_passed`、修正三账本分类，并对旧 trajectory 追加 revision 2 更正，不覆写历史。
- 01 本地 Edge 返回 HTTP 200、小红书真实标题，DOM 信号为 avatar=63、profile links=31、login controls=0、dialogs=0，确定性状态为 authenticated。未执行远程视觉验收。

## 禁止回归

- 不得用代码 probe 通过冒充业务改善。
- 不得忽略 critic 的 reject/more_evidence。
- 不得在 source quality 失败时先生成 Candidate、事后只写警告。
- 不得把 PDF 生成成功当作外部主动学习成功。
- 不得为了 token 消耗重复调用分类器；每次模型调用必须对应可审计认知角色。
- 不得把负向学习结果投入无意义的同参数重试，也不得把主动学习 Reward 用于生产业务策略晋升。
