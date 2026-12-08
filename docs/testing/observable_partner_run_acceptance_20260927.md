# Partner 可观察完整运行验收（2026-09-27）

## 验收对象

- Job：`job_dd72d8dac18a4894`
- 实例：`02`
- 项目：`/mnt/e/work/projects/partner_full_e2e_20260927_v17`
- 根 Flow：`flow_932f477e2d9e4e8f`
- 网页：`http://127.0.0.1:8765/?job=job_dd72d8dac18a4894`
- 总运行时间：约 1604 秒

## 实际运行结论

根 Job 权威终态为 `completed`，共完成两轮项目执行。第一轮冻结数据、显式 split、Ridge 模型和仅含 `x1` 的 baseline；主动学习真实下载并读取 scikit-learn `_split.py` 与 GroupKFold 官方文档，保存哈希、阅读结论和 handoff；第二轮逐样本复用冻结数据与 split，仅加入 `x2` 并消费 handoff。

Baseline test RMSE 为 `0.611244869753689`，candidate 为 `0.5480884013280056`，绝对改善 `0.06315646842568334`，相对改善约 `10.33%`。`comparison.json` 记录 `split_consistency=exact_reuse_of_round_one_split`、`group_consistency=verified_no_overlap` 和 `learning_handoff_consumed=true`。

Web 投影、QQ 结果文本、QQ PDF/图件和最终自进化消息均取得真实回执。PDF 共 4 页，标题、核心结论、协议、指标图、预测分布、主动学习、局限和证据索引可读。

## 九阶段验收

| 阶段 | 结果 | 关键证据 |
| --- | --- | --- |
| 接收与理解 | 完成 | 原始消息和意图合同进入逐 Job 日志 |
| Event Flow 规划 | 完成 | 根 Flow 与 5 个子 Flow 可展开查看 |
| 第一轮项目执行 | 完成 | 冻结数据、baseline 模型、逐样本预测和指标 |
| 主动学习 | 完成 | 2 个真实来源、下载回执、哈希、reading、handoff |
| 第二轮迭代 | 完成 | handoff 被消费，matched comparison 改善 0.0632 |
| 总结与 PDF | 完成 | 结果总结、运行总结、报告源稿、图和 PDF |
| 经验与记忆 | 完成 | lesson、growth、habit 与 sealed cycle |
| Partner 自进化 | 诚实拒绝 | 两次 matched candidate 均未修复目标测试，没有应用补丁 |
| 交付与终态 | 修复后完成 | Web receipt、QQ text/PDF/final `.sent`；保留两次 ACK 等待失败记录 |

## 网页验收

新版页面按读者顺序显示结论、四个核心指标、九阶段旅程、里程碑消息、五类主要产物、折叠证据库、折叠 Flow 和分页 Event Explorer。默认只显示 130 个业务 Event，1869 个生命周期通知和渠道 Event 可切换查看；每页 40 条。浏览器实测页面高度约 7430 px，无控制台错误，PDF 可站内预览。

产物区把最终 PDF、报告源稿、结果图、运行总结、结果总结列为主要产物；80 项 JSON、模型、回执和历史版本进入折叠证据库，避免数据库表式堆叠。

## 消息和日志

运行共形成 16 条里程碑消息和 466 条逐 Event 生命周期消息。消息均由 compose、critic、send Event 生成；网页默认显示里程碑，逐 Event 视图保留完整审计。QQ bridge 实际处理文本、结果图、PDF 和最终消息。

`events.jsonl` 为 9,226,210 bytes、3546 行，平均约 2602 bytes/行；相比 v16 约 116 MB 明显下降。日志仍超过本轮自进化审计设置的 5 MB目标，因此审计选择该问题做 matched 实验；候选两次均未通过目标测试，最终 `rejected`，未把无效补丁应用到生产。

## 已修复的呈现问题

- Job 当前状态覆盖旧 terminal 快照，恢复后的任务不再永久显示失败。
- Flow 节点以最新 finished Event 校正，避免已完成节点显示 running。
- Web 成功必须来自 `delivery.send_text/send_pdf` 的独立 `web_receipt`，不再写死。
- 报告生成时的运行快照与最终 Job 终态分开表述。
- 结果总结不再复制完整请求，改为研究问题、指标、协议、主动学习消费和证据边界。
- 报告 fallback markdown 被纳入产物索引；PDF、图片、Markdown 和 JSON 支持授权预览。
- 日志对重复大型嵌套子树做内容寻址；终态投影允许 failed 后的 completed 恢复，同时拒绝迟到失败覆盖完成。

## 保留的事实边界

两次 ACK Event 曾因等待平台回执达到运行时超时，随后平台 `.sent` 回执到达并由同一根任务恢复结算，所以页面标为“修复后完成”并保留 2 个失败记录。自进化链路完整运行了审计、候选、预期冻结、baseline/candidate 和结算，但候选没有通过目标测试；因此正确结果是 `rejected`，不是“自进化改善成功”。

## 验收后监督改进

根据 v17 的实际消息与 PDF 复核，默认消息策略从“每个 Event 都发”改为三档密度。用 v17 轨迹离线回放，`standard` 将 469 条 compose 消息压缩为 13 条；新 ACK 机制消除两条伪失败后预计正常运行发送 11 条。审计模式仍保留完整业务 Event 消息。

ACK 结算已改为持久化异步 waiting/recheck，不再在单个 Event 内阻塞超过运行时超时。改进后的 PDF 渲染器将 31 项证据索引双栏排列，当前报告由 4 页压缩为 3 页，保留 3 张真实数据图；报告质量 Event 返回 3 页、1860 个正文字符、3 张图、0 个布局错误。冻结回归证据报告还增加固定种子的 1000 次配对 bootstrap 区间生成逻辑。

聚焦验证为 `52 passed`，前端 TypeScript 与 Vite 生产构建通过。

## 效果验收补充

新增统一运行验收器和网页“效果验收”面板后，对 v17 重新读取真实产物，结果为 `90.0/100`，`9/10` 个必需检查通过。唯一失败项是 `report_version_identity`：v17 的旧 QQ 回执只记录 `kind=pdf`，没有附件 SHA-256；而报告随后被监督式重新排版，所以无法证明 QQ 旧附件与网页当前三页版相同。这项失败被保留，未通过手工补写回执掩盖。

新代码已修正未来运行：报告入队冻结 SHA-256，bridge 发送前复核，ACK 回写同一 SHA-256，结算再次核对。改进后的 PDF 实际检查为 3 页、1860 个可提取字符、3 张证据图、0 个页面越界/乱码错误。验收 JSON 位于 `~/partner_workspace/state/benchmarks/run_acceptance/job_dd72d8dac18a4894.json`。

消息密度策略对 v17 标为 `not_applicable`，因为该运行发生在 `standard` 模式加入之前；不能用同一份旧运行冒充新消息策略的真实验收。旧轨迹离线重放从 469 条 compose 降到 13 条只能证明选择规则，下一次真实完整运行仍需证明 QQ 和 Web 实际收到约 8–15 条且内容顺序正确。

本轮相关回归累计：`147 passed`；前端 TypeScript 检查与 Vite production build 通过。
