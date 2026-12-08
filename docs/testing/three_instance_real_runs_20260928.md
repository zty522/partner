# 三实例真实任务与清理验收（2026-09-28）

## 验收范围

本次先整理 `docs/`、清理仓库及运行工作区的可再生成垃圾，再由三个独立 QQ Bot 执行三类真实任务：01 读取历史运行日志做 Partner 自进化，02 执行冻结分子选择对照并生成研究 PDF，03 读取本地 `external/` 做主动学习并记录自己的可证伪想法。验收以 Event 日志、机器产物、Flow 终态和 QQ 平台 ACK 为准；根 Job 的 `completed` 字样不能单独作为通过依据。

## 01：日志驱动 Partner 自进化

- Job：`job_5b68d04d09c14205`
- Flow：`self_improvement_cycle / flow_c338822b303444c0`
- 日志：`partner_workspace/state/run_logs/job_5b68d04d09c14205/events.jsonl`，134 条记录。
- 观察输入：三个指定历史 Job 的真实 Event 日志，由资源索引命中后读取具体文件。
- 冻结问题：`cycle_view` 在 PDF 缺失时没有保留非 PDF 报告或显式失败诊断。
- 匹配实验：两个预声明行为测试 baseline 失败、candidate 通过；相同测试集合下没有新回归。一个双方共有的 matplotlib 环境失败不计入候选增益，依赖恢复后该测试独立通过。
- 生产应用：`partner/events/autonomous_evolution.py` 源码哈希发生变化；fresh-interpreter 导入验证通过；rollback=`not_required`，生产补丁保留。
- 记忆纪律：写入 lesson；growth/habit 因缺独立重复证据未激活。
- QQ：5 个 `.sent` 回执，全部 HTTP 200 且含平台 message ID。

结论：自进化完整经过“观察→冻结→红/绿匹配实验→应用→新进程验证→回滚门→记录”，本次为一次受控生产改进，不外推为长期自主稳定性。

## 02：分子选择真实负实验与研究报告

- 最终有效 Job：`job_99836e2502d34094`
- Flow：`project_cycle / flow_8c65356f671a4fb1`，子项目轮 `flow_7f5b4a5607634422`。
- 冻结输入：`share/projects/molecular_generation/datasets/bootstrap/molecular_synth_comparison.csv`，170 个分子；输入哈希写入 comparison。
- Baseline：`rule`；candidate：`maxmin_fingerprint`；两端复用 seed `20261239, 20261307` 和 `SELECT_COUNT=20`。
- 真实指标：候选 scaffold count `2→5`，nearest-neighbour Tanimoto distance `0.537288→0.661508`；QED `0.534122→0.532093`，SA `1.327811→2.016802`。
- Settlement：多样性改善，但 `SA <= 1.60` 与 `QED gain >= 0.02` 两项冻结护栏失败，因此 verdict=`reject`。负结果仍构成有效项目闭环。
- 业务产物：`baseline_selection.json`、`candidate_selection.json`、`molecular_selection_comparison.json` 与 `execution_contract.json`；Verify 确认格式、哈希、执行来源及变更边界。
- 报告：4 页、2 张来源绑定研究图，PDF 258,787 bytes，SHA-256 `8fb1139569850e9539c60d0a4bd000b317366c785a56719297e5f55f1ec719ef`。正文以研究问题、协议、指标、拒绝结论和局限为主，Event/Flow 图放在附录。
- QQ：阶段与终态文本均有平台 ACK；最终 `.sent` 同时确认 text 与 PDF，HTTP 200、平台 message ID 和同一 PDF 附件路径齐全。

有效运行前保留了三个失败样本：宽扫描导致动作超时并漂移到 DTA/pK；类型化协议标志解析错误；冻结常量引用位置错误。随后增加项目根目录索引、全工作区递归扫描拒绝、类型化分子协议、显式项目周期路由和分子图 preview-path 修复。另一个报告样本因 `items_preview` 被错当真实 JSON path 失败，修复后最终 Job 的 visual plan、render、claim verify、PDF quality 与 ACK 全部通过。

## 03：本地 external 主动学习

- Job：`job_fc5c3f7050d64bdb`
- Flow：`learning_improvement_cycle / flow_c4322ec57357443d`
- 来源根：`partner_workspace/external`；通过资源索引最多选三份资料，再读取具体内容，不扫描全部历史。
- 实际来源包括 *The Last AI Built by Humans*、*Self-Evolving World Models* 和 Co-Scientist 提取文本。
- 证据纪律：保存原始文件 SHA-256、节选哈希与逐字 quote span；候选想法只能引用真实 span。
- 产物：`learning_records/active_learning/2026-09-28/job_fc5c3f7050d64bdb/ideas.md` 和 `ideas.json`。
- 想法：Mismatch-Driven Heuristic Injection；Async Tournament Hypothesis Generation。二者都带 Partner gap、可证伪假设、最小实验、预期、失败条件和局限。
- Settlement：本轮只形成待验证候选，没有代码应用和下游 matched uplift，因此不宣称主动学习已经改善 Partner。
- QQ：3 个 `.sent` 回执，全部 HTTP 200 且含平台 message ID。

## 本轮修复

1. Event 状态重建显式输出规范项目根目录与一级索引；执行器拒绝递归扫描整个 `partner_workspace`。
2. 本地学习增加 idea record Event、quote span ID、原始来源 SHA-256 与 PDF 读取降级。
3. 自进化区分可修改目标文件与只读验证文件，并让最终记录反映实际生产 promotion。
4. `max_rounds` 与 `evolution_cycle` 解耦：前者选择项目周期，后者只控制是否触发 Partner 自进化；显式关闭时不再偷偷派发 self-evolution。
5. 项目显式模式不再被额度不足时的意图降级错误路由为 direct answer；无 Job 的同步结果也不再违反 idempotency 的 submitted/job_id 不变量。
6. 报告图计划可将 `items_preview`/`tail_preview` 修正回真实数组路径，避免来源预览包装使 PDF Flow 失败。
7. 恢复项目声明的报告、分子和 Web 运行依赖；核心依赖新增 Flask 声明。

## 回归和可观察入口

聚焦回归最终为 217 项通过；分子类型化执行另做真实 RDKit 产物检查。Web 首页和最终 Job API 均返回 HTTP 200。清理和目录迁移详见 [仓库与工作区清理记录](../operations/cleanup_20260928.md)。

本次仍不能证明跨任务长期提升：01 只有一次生产改进，03 没有下游 matched comparison，02 得到的是诚实负实验。它证明的是三类链路能各自真实运行、保存证据、拒绝不合格候选，并通过各自 QQ Bot 交付。
