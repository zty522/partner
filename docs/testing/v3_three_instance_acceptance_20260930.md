# Partner v3 三实例真实验收（2026-09-30）

## 结论

本文件前半部分保留首次验收的失败证据；2026-09-30 收口复验已补齐 02 的下游匹配改善、03 的真实红—绿生产晋升、统一报告与正确 Job 生命周期。v3 三链现已通过冻结硬门，并进入 v4-M0 协议冻结阶段。最终证据见文末“v3 收口复验”。

## 验收对象

| 实例 | Job | 根 Flow | Job/Flow 终态 | 根 Flow 失败节点 | QQ |
|---|---|---|---|---:|---:|
| 01 | `job_125139aae33d4818` | `flow_cbeb354e5ac44a37` / `project_cycle` | completed/completed | 0 | 18/18 sent |
| 02 | `job_732e79dd9467445c` | `flow_8d312e13e30e4f8f` / `learning_improvement_cycle` | completed/completed | 0 | 3/3 sent |
| 03 | `job_d142fecd50e6428b` | `flow_377c697bdfdb4d9a` / `self_improvement_cycle` | completed/completed | 0 | 5/5 sent |

Web 查询入口：`http://127.0.0.1:8765/api/jobs/<job_id>`。每个 Job 的完整 Event 日志位于 `partner_workspace/state/run_logs/<job_id>/events.jsonl`。

## 01：项目迭代、主动学习消费、benchmark 与运行后审计

01 完成两个动态研究轮。第一轮从冻结输入生成研究状态，核验 DAVIS 数据 30,056 行、字段、数据哈希、runner 哈希、目标特征和 guardrail，未提前声称指标改善。第一轮后主动学习从三份显式本地证据中完成检索、阅读、交叉核验与 handoff 冻结。第二轮产物引用 `learning_handoff.json`，记录 `learning_consumed=true`，再进入冻结 benchmark。

benchmark 使用相同数据、split、预算和评价器真实运行两臂：baseline RMSE 0.7900607599991905，candidate RMSE 0.6861927795389877，配对改善 0.10386798046020274，1000 次 bootstrap，执行同源性和全部硬 guardrail 通过，Settlement 为 `confirmed`。LLM judge 选择 abstain，科学结论由确定性评价器裁决。

父 Flow 的 28 个节点全部完成。阶段消息、PDF 交付和最终消息均取得 QQ 平台回执；`completion.json` 中 `delivery_verified=true`。报告包含真实 Flow/Event 图和一张从匹配比较证据生成的核心结果图。PDF：`partner_workspace/state/event_runtime/work/job_125139aae33d4818/项目进展报告.pdf`，大小 256,650 bytes，SHA-256 `d3c46a7a1c003105e4ef692a87d20cc76166059bb7653eae0d87e7e58f0258d0`。

运行后审计没有发现满足“可复现缺陷 + 真实目标文件 + 独立评价器”硬门的问题，因而诚实结束为 `no_change`，没有把项目 RMSE 当作 Partner 自进化。

## 02：本地主动学习

02 从已建 external 资源索引选择三份此前未读资料，真实读取并记录文件/节选哈希和定位引文。来源包括递归自进化、Self-Evolving World Models 和 Co-Scientist 资料。它与 `research_guardrails.py`、`events/memory.py` 的真实源码对照，形成三条待验证想法并写入：

- `partner_workspace/learning_records/active_learning/2026-09-30/job_732e79dd9467445c/ideas.json`
- `partner_workspace/learning_records/active_learning/2026-09-30/job_732e79dd9467445c/ideas.md`

来源机制改变了后续判断：系统从候选采用转为 `need_more_evidence`，理由是当前缺少统一预测误差结构、置信度前瞻过滤、可复现基线和独立评价器。因此机会选择为 `no_change`，没有启动伪造的 baseline/candidate。这证明了“学习改变决策”，但没有达到 v3 协议中“matched comparison 显示改善”的成功最低要求。

## 03：读取真实日志后的 Partner 自进化

03 只观察 01/02 指定 Job 的日志，形成 EvidenceBundle 和一个候选问题。候选错误地把空 lesson/growth/habit 解释为记忆持久化故障，并生成了包含假定函数名和 `pytest.skip` 的测试。

可靠性门正确识别：baseline 结果为 `2 skipped`，`valid=false`，分类 `test_invalid`；测试审查拒绝，freeze 为 `ready=false`。后续 attempt 仅记录 `frozen experiment unavailable`，没有伪造 baseline/candidate，没有应用源码，最终 `decision=inconclusive`、`production_effective=false`。该拒绝经验被写入 lesson；habit 未激活，growth 未确认。

03 证明“错误候选不会晋升”的安全链有效，但没有达到 v3 协议中“真实缺陷红转绿并完成生产重放”的成功最低要求。

## 本轮运行中修复的问题

1. Qwen 长动作错误使用 DeepSeek 模型名，以及被超时线程污染的共享 HTTP Session。
2. 项目 benchmark 被独立路由、无法嵌入完整项目周期。
3. benchmark 前研究动作把大上下文交给开放式 coding agent，导致 600 秒超时；现改为冻结输入驱动的类型化研究状态 Event。
4. 本地主动学习只尝试固定文件名；现支持显式文件清单和 external 资源目录索引。
5. 父 assessment 未消费嵌入 benchmark 的确定性结算，产生“已确认/未运行”矛盾。
6. benchmark 机器产物没有进入研究报告来源，导致无法规划可执行图表。
7. QQ `audit` 密度导致数百条低层 Event 消息；验收使用里程碑密度，完整 Event 留在 Web/日志。
8. LLM 消息审查会因合理舍入或自相矛盾 JSON 推翻已完成 benchmark；现仅在 Settlement 与报告核验回执齐备时使用无推断数字的回执型降级消息，错误业务主张仍然 fail-closed。

## 仍不符合 v3 的部分

1. 02 只有“学习导致拒绝”的因果证据，没有 downstream matched improvement。
2. 03 的审计上下文仍会把当前/缺省 cycle 文件误当成被观察 Job 的事实，产生错误候选；虽然测试门挡住了晋升，问题发现质量不合格。
3. 02/03 只有生命周期消息和 Web Event 轨迹，没有像 01 一样的研究型报告 manifest/PDF；这与三链协议中“所有运行须产生报告 manifest”不一致。
4. Job 的 `started_at/finished_at` 在运行开始时即被填写，真实结束只反映在 `updated_at`，Web 耗时显示会失真。
5. 02 的 `finish.semantic_output.mode` 错写为 `self_improvement`，虽然根 Flow 类型正确。

## 阶段判断

上述内容是首次运行后的阶段判断，已由下面的收口复验取代。

## v3 收口复验

### 最终对象

| 链 | Job | 结果 |
|---|---|---|
| 01 项目 | `job_125139aae33d4818` | baseline RMSE 0.79006076，candidate 0.68619278，改善 0.10386798；Settlement confirmed；QQ/PDF ACK |
| 02 主动学习 | `job_bcfeefd1c66742ac` | 三份未读本地来源；证据就绪度冻结比较 0.60→1.00，effect 0.40；Settlement confirmed；报告/QQ/PDF ACK |
| 03 自进化首次晋升 | `job_336c5f1b3ed84bb5` | 两个时间戳断言红转绿；fresh interpreter、冻结重放、独立评价器通过；生产生效 |
| 03 原场景迁移补验 | `job_b54ef4b750d64fa1` | 旧伪造 `finished_at` 场景红转绿；3/3 冻结预期通过；生产生效；新 Job 真实耗时 237.177 秒 |

### 02 结论

02 只读取显式清单中的三份此前未读 external 资料，保存来源哈希和 quote span，形成三个想法。冻结下游任务用相同 5 个 case 比较“只有文本字段”和“要求来源哈希+可核验引文”的证据就绪度判断：accuracy 0.60→1.00，effect 0.40，全部 guardrail 通过。该结果只支持来源绑定改善证据就绪度，不外推为科研发现能力提高。`evolution_cycle=false`，因此未伪造生产自进化。

### 03 结论

03 的事实边界严格为 01/02 两个指定 Job。观察 Event 发现终态 Job 的 `finished_at` 早于最后更新时间，缺失 memory/round/delivery 被标记为 unavailable，不再当成空结果。测试在候选前冻结；baseline 复现红灯，candidate 绿灯且无新增回归；release 为 `validated_promote`。源码应用后，fresh interpreter、复制到冻结仓库外的 reproducer 以及 `benchmark/runtime/test_v3_closure.py` 独立评价器均通过，rollback 为 `not_required`。

第一次晋升后复核发现旧投影若已经携带伪造 `finished_at`，终态 upsert 仍会保留它。该缺口没有被掩盖，而是加入第三个冻结测试，再由第二次 03 Flow 完成红—绿生产晋升。最终 Job 排队时 started/finished 均为 null，认领后只写 started，终态 finished 与 updated 一致。

### 报告与交付

02/03 报告 Event 现在生成 Markdown、浅绿色 HTML、中文 PDF、`flow_graph.json`、同源 SVG 和 manifest。03 最终 PDF 为 `Partner 自进化_结果报告.pdf`，25,581 bytes，SHA-256 `2b6fbc5a706c5300a45b2f677f8b366b012b24752b288b539ea37d4b51e068d0`；QQ 返回 HTTP 200、platform message id 和相同 hash/bytes。Web artifact index 可见。

### 验证

- v3 独立闭合评价器：8 passed。
- 相关 Flow/index/closure：31 passed。
- 全仓首次 sweep：1498 passed、1 个旧版本断言失败、4 skipped；旧断言从 self 1.1/learning 1.3 更新为当前 1.2/1.4。最终全仓复验为 **1500 passed、4 skipped**。
- v3 静态硬门：全部通过。

v3 结论只覆盖本次冻结任务和评价器。长期累积改善、跨任务迁移和错误晋升率属于 v4，不由本结果证明。
