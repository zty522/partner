# Partner 完整运行预期效果 v2

状态：设计基线，不是运行证据  
关联：Sprint 38  
样例研究问题：加入预声明的 target-level feature 是否改善冻结 group-aware split 上的 pK 预测？

## 1. 用户最终应该得到什么

用户发出一条带 benchmark 标志的研究任务后，Partner 应持续推进，直到研究目标完成、证据不支持继续、出现不可解决阻塞或预算耗尽。用户首先看到的是研究结论，而不是 Partner 内部做了多少 Event。

最终交付包括：

- 一个研究内容优先的网页报告；
- 一份研究内容优先、可独立阅读的 PDF；
- 一条简洁终态消息；
- 从网页发起且勾选“同步 QQ”时，接收、逐轮结算、报告交付和全链终态均同时出现在网页与该实例已经验证的 QQ 会话；
- 可按需查看的真实 Event/Flow 图、Event 输入输出、产物索引、渠道回执和 Partner 自进化记录。

## 2. 动态迭代合同

轮数不预先固定。每轮由以下 Flow 组成：

```text
FLOW iteration_n
context_build → flow_design → design_critic → commitment.freeze
→ execute → verify → settlement → next_decide → budget_guard
```

`next_decide` 由 LLM根据真实证据输出：继续项目、先主动学习再继续、完成或停止。`budget_guard` 确定性检查预算、重复性、信息增益、可执行性和用户协议。

本样例恰好运行四轮：

| 轮次 | 科学目的 | 唯一变化 | Settlement 后决策 |
|---|---|---|---|
| 1 | 建立冻结 baseline | 无 target feature | 发现 target 分组知识缺口，先学习 |
| 2 | 测试预声明 feature | 增加 target-level feature | 改善出现，但 CI 边界不足，继续复核 |
| 3 | 检查稳健性 | 同一 feature，预声明 bootstrap/seed | 方向稳定，需独立 target holdout |
| 4 | 验证边界 | 冻结外部 target holdout | 达到阈值与 guardrail，完成 |

另一任务可能一轮结束，也可能在预算上限停止。四轮不是模板常量。

## 3. 主动学习合同

只有 Settlement 识别出可由外部来源解决的知识缺口时，才插入主动学习 Flow：

```text
question.freeze → source_plan → retrieve → deep_read
→ cross_check → adoption_decide → handoff.freeze
```

学习产物必须记录来源、采用项、拒绝项和适用边界。下一项目轮必须显式读取 handoff，并记录采用内容如何改变设计。没有下游消费时只能称“完成阅读”，不能称“主动学习带来改善”。

## 4. Partner 自进化合同

项目研究完成后审计本次运行中的 Partner 机制问题。项目 RMSE 不属于 Partner 自进化目标。没有可靠机制问题时应零候选结束。

存在问题时，每次尝试运行：

```text
issue.freeze → tests.freeze → baseline → candidate
→ compare → analyze → next_decide → budget_guard
```

下一尝试必须包含新的修复假设。晋升还需 apply、reload 和 production verify；否则 rejected 或 inconclusive。

## 5. 网页报告信息架构

默认标签“研究报告”展示：

1. 核心研究结论；
2. 数据、模型、分组切分、评价指标与预算；
3. 动态研究迭代及每轮科学差异；
4. 主要结果图、置信区间和 target 分组结果；
5. 主动学习内容及其下游采用；
6. 负结果、局限和下一步。

其他标签分别展示：

- 实验与迭代；
- Event/Flow；
- 产物与证据；
- Partner 自进化；
- 消息与渠道回执。

Event 数、哈希、ACK 和内部状态不得出现在首屏核心指标中。

## 6. PDF 报告信息架构

正文至少 80% 为研究内容：

1. 核心结论；
2. 研究问题与冻结协议；
3. 数据与方法；
4. 动态迭代的科学逻辑；
5. 主要结果与统计不确定性；
6. 主动学习的实际影响；
7. 局限、负结果和下一步。

最后一个短附录给出复现信息、实际停止原因和简化 Event/Flow 图。完整 Event 输入输出留在网页审计页与机器日志中。

## 7. 运行图生成合同

系统架构图是版本资产；每次运行图是运行产物。真实运行图只能从本 Job 的 `flow_plan`、Event 日志和 Flow 终态生成：

```text
presentation.flow_graph_project
→ visualization.flow_graph_render
→ visualization.flow_graph_verify
```

网页和 PDF 必须引用同一 `graph.json` 的冻结版本。LLM 可生成短标签，不能编造节点、连接、状态或轮数。

## 8. 消息合同

消息数量随真实迭代变化，不设“必须 15 条”。正常模式发送：

- 接收与协议冻结；
- 每轮 Settlement 的研究结果和下一步理由；
- 主动学习 handoff 完成；
- 阻塞或预算停止；
- 研究报告交付；
- Partner 自进化终态；
- 全链终态。

消息必须包含“发生了什么、核心证据、为什么继续或停止、下一步”。单个 Event 开始/结束不逐条打扰用户。

同一条经过消息审查的正文必须投影到网页，并排入指定实例的 QQ 发送队列；两个渠道不得分别让 LLM 重写，以免结论漂移。Web 入口只能使用该实例 `bot_id.json` 中唯一、已授权的用户绑定构造严格 `recipient_ref`，禁止把浏览器用户 ID 或“最近联系人”猜成 QQ 收件人。QQ 队列文件只代表待发送；只有官方平台返回消息 ID、relay 写入 `.sent` 回执后才算 QQ 成功。PDF 在网页和 QQ 中必须引用同一份已审查文件和同一 SHA256。

## 9. 失败与诚实边界

以下情况不得标记完成：

- LLM 建议继续但没有可执行的新假设；
- 新一轮重复已否证动作；
- 报告把流程完成写成研究成功；
- 主动学习没有被后续轮消费却声称带来改善；
- Flow 图与真实日志节点数或状态不一致；
- PDF 用 Event 数、产物数或哈希代替科研结果；
- 预算耗尽但终态没有明确说明；
- 用户要求同步 QQ，但只有本地 queued 记录，没有平台 ACK；
- Web 与 QQ 收到的结论或 PDF 文件哈希不同。
