# Sprint 28：三端体验统一与三闭环手动验收

**状态**：Implemented / production channel canary passed / user visual and ledger audit pending  
**开始日期**：2026-09-09  
**目标**：让用户在 GUI、TUI、QQ 中一眼知道 Partner 正在推进项目、学习外部知识，还是改进自身；三种展示只消费同一个 Event-first 真值。

## 为什么要做

Sprint 27 已经能生成领域证据图和可读 PDF，但连续运行时仍出现了新的产品问题：消息采用相似模板，用户难以理解“为什么做、发现了什么”；项目报告、主动学习报告和自进化报告交错；GUI 的工作总览页面实际无法导入；TUI 只像日志查看器，缺少报告与安全运行控制。这些问题不会降低机器测试分数，却会让真实用户无法判断 Partner 是否有意义地工作。

## 统一语义

| 用户可见类别 | 对象 | 必须回答 | 不得冒充 |
|---|---|---|---|
| 📌 项目推进 | 当前业务/科研项目 | 做了什么、新业务证据、影响、下一实验 | 文件数、心跳、重复结果 |
| 🔎 主动学习 | 外部论文、GitHub、社区知识 | 知识缺口、真实来源、发现、反证、采用位置 | 只下载/只总结/未被项目消费 |
| 🛠 Partner 自进化 | Partner 的 Event、策略、代码和运行合同 | Issue、假设、Candidate、对照、Critic、晋升/回滚 | 反思文字、测试通过、参数变化 |
| ⏸ 受控等待 | 恢复条件 | 等待对象、原因、谁负责、什么信号恢复 | “已完成”或周期性空报告 |
| ❌ 未通过 | 失败对象 | 失败机制、证据、是否重试、下一安全动作 | 文件发送成功或模糊停止 |

类别由已经选定的 Event、strategy、instruction 和 typed result 判定。展示层不得选动作、改 Reward、执行 Candidate 或改变终态。

## QQ 验收合同

1. 每条消息以工作类别开头；不发送“正在思考”等无信息心跳。
2. 收到、开始、真实步骤结果、证据核验和终态各自只承担一个职责；同一事实不跨消息重复。
3. 项目结果必须说“做了什么、发现、是否推进”；主动学习必须说“外部证据怎样进入下一动作”；自进化必须说“生产是否生效”。
4. 有 PDF 时只向 QQ 发送 PDF。JSON、CSV、Markdown 和 PNG sidecar 留在任务/证据账；浏览器关键截图按浏览器协议单独发送。
5. QQ 显示文件名统一为中文：`实例_项目推进报告_主题.pdf`、`实例_主动学习报告_主题.pdf`、`实例_自进化报告_主题.pdf`。底层证据文件不改名，避免破坏 Receipt/hash 引用。
6. 本地历史写入和 QQ API ACK 分账；没有 ACK 不得说“已送达”。

## TUI 验收合同

- 启动：`cd ~/partner && python -m partner tui --instance 04`
- `/status`：显示实例、工作类别、运行状态、当前任务、最新发现和下一步；不显示 Event/strategy/project ID。
- `/reports`：只列面向用户的 PDF，不把机器 sidecar 当报告。
- `/pause`、`/resume`：复用持久 run-control 和资源调度器；不得直接改写 `active_plan.json` 伪造终态。
- `/quit`：只退出界面，不停止真实后台任务。

## GUI 验收合同

GUI 导航新增“工作总览”：

- 五个实例分别显示进程状态和 QQ 状态，两者不能互相替代；
- 列出每个实例的工作类别、当前任务和最新发现；
- 只展开最新真实在途 Event；服务停止时旧 plan 不能显示成仍在执行；
- 对话气泡用蓝/棕/紫左边框区分项目、主动学习和自进化；
- 启动/停止按钮必须真实出现在卡片中；
- GUI 只写统一 inbox，不直接生成 assistant 消息。

## 三闭环手动验收

### A. 项目推进（02）

发送：承接上一轮分子生成结果，选择一个尚未被当前证据回答的可证伪问题；实际执行同预算 baseline/candidate，对分子结构、QED/SA/多样性或 docking 结果作科学解释，生成项目推进 PDF。不得把报告生成当推进。

通过条件：新 IterationReceipt、真实领域产物、业务指标、明确 NextAction、PDF ACK；重复结果必须为非正 Reward。

### B. 主动学习（04）

发送：从当前项目 Receipt 提取一个知识缺口，真实读取固定版本 GitHub 源码与论文原文，由 LLM 分别做选题、证据综合和反证；形成受限采用建议，再用后续项目动作检查是否实际消费。生成主动学习 PDF。

通过条件：来源版本/hash/逐字证据、多个有职责区分的 LLM 调用、adoption context、下一动作消费；只有下游 matched uplift 才称成熟。

### C. Partner 自进化（05）

发送：从最新真实 Issue/Episode 中选择一个未解决机制，提出最小可回滚代码 Candidate，在隔离工作树运行 baseline-fail/candidate-pass、hidden/focused regression 和独立 Critic；给出 reject/inconclusive/promote，生成自进化 PDF。

通过条件：真实 diff、机制匹配、隔离验证、回滚证据、PromotionDecision、`production_effective` 真值；没有激活后业务提升不得称越来越好。

## 完成门

- [x] 三端共享展示语义模块，不形成第二运行器。
- [x] QQ 三类消息与中文 PDF 外发名接线。
- [x] TUI status/reports/pause/resume 接线。
- [x] 修复 GUI Dashboard 不可导入和按钮不可见，加入工作总览导航。
- [x] 聚焦消息、通道、GUI、手动核心回归通过。
- [x] GUI 真实进程已打开；五实例总览 offscreen 实渲染通过。仍待用户目视确认布局偏好。
- [x] TUI 实机 `/status`、`/reports`、`/quit` 通过；跨进程命名空间以新鲜 heartbeat 判断运行真值，QQ 读取 delivery ledger，不再读取遗留假 PID。
- [x] 02/04/05 各完成生产通道自然续跑 canary；类别、步骤、中文 PDF 名和 ACK 均已核对。
- [x] 网页运行时统一为后台 Edge/headless；旧 Event 的前台参数不能覆盖硬门，登录失效只报告、不弹窗。
- [x] 新增并前置 `user_intent_enrichment` Event；简单指令进入规划前形成类型化意图契约，LLM 失败诚实降级。
- [ ] 用户手工发送三条验收任务，并逐项核对 Task / Receipt / trajectory 三本账。
- [x] 全仓回归通过：`1059 passed, 2 warnings in 182.06s`（ADR 0086 后最新权威结果）。

## 2026-09-09 生产验收补记

- 02：真实执行 `scaffold_round_robin`、seed `20261635` 的同数据候选对照；消息显示 1 次 LLM 判断、指纹多样性 `-0.00128`、平均 QED `+0.002682`，并明确“候选未优于基线”。中文渠道名为 `02_项目推进报告_运行分子方法候选对照并分析科学边界.pdf`。
- 04：一轮外部知识 Scout 约 4 分 50 秒完成，经历研究问题设计、acquisition critic、真实来源获取/阅读、综合、PDF 和 QQ ACK；后续 adoption-context 衔接轮明确“不单独生成 PDF”，不再冒充已送报告。成熟门仍需下游 matched business uplift。
- 05：消息明确显示 Event 合同盘点、4 个真实源码面、聚焦回归、Candidate ID `candidate_native_mechanism_bound_route_v1` 及其机制绑定假设；仍明确 `production_effective=false`，不能把 Candidate 规格误称为生产自进化。
- 展示结果不再只展开一层 Event 外壳。步骤回调携带已落盘 `_step_*.result.json` 路径，展示从不可变证据恢复方法、来源和 Candidate 字段；展示层仍无写策略或晋升权限。

## 诚实边界

本 Sprint 改善可理解性和验收入口，不会自动证明主动学习成熟或自进化越来越好。三类标签是解释已经发生的 Event，不是新增 Reward；漂亮消息和中文文件名仍不能替代业务证据。

## 2026-09-09 后台浏览器与意图 Event 补记

- GUI/TUI/QQ 送入的普通用户指令共用同一个规划入口；规划前执行 `user_intent_enrichment`，输出原文、明确约束、推断假设、授权边界、可证伪成功标准和证据合同。
- 原 `understand_intent` 因局部 `_re` 导入造成解析必然降级，现已修复并保留兼容别名。新 Event 的模型调用计入任务账，不再出现“名字存在、LLM 实际没有参与”的假象。
- 小红书、社区阅读、登录复核、发布编辑器和普通网页打开均在最底层封死前台切换。真实截图与视觉描述保持可用，但不会遮挡用户当前界面。
- 实机 canary 已证明旧前台参数被忽略；真实 MiniMax 意图 canary 完成 1 次模型调用并产出注册 Event 白名单内的可证伪分子对照契约。五条手动验收消息见 `docs/operations/gui_tui_five_instance_manual_acceptance.md`。
