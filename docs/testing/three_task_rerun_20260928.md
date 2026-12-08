# 三任务独立 QQ Bot 重跑与边界修复（2026-09-28）

## 范围

本轮在第二次目录清理后，使用 Qwen `qwen3.8-flash` 和三个真实 QQ Bot 串行运行：01 读取历史日志进行 Partner 自进化，02 执行冻结分子选择对照，03 只读 `partner_workspace/external` 形成主动学习想法。提交和 worker 对阿里云 Qwen 域名设置直连例外；最终有效运行未出现 HTTP 429。

## 01：历史日志驱动自进化

- Job：`job_24f1041580794c7e`；根 Flow：`flow_43737653672a464b`；终态 `completed`。
- 运行日志：`partner_workspace/state/run_logs/job_24f1041580794c7e/events.jsonl`，最终 134 条记录。
- 读取范围由 `observation_job_ids` 冻结为前三个有效三链 Job，没有全量遍历历史 JSON。
- LLM 提出“`write_json` 无法序列化 datetime 导致记忆未持久化”的候选解释，并生成两个测试；预检确实得到一红一绿，但独立 test reviewer 判定目标失败只是人为加入的新能力要求，未复现原始记忆症状，分类为 `test_invalid/inconclusive`。
- Freeze 因缺少 accepted、版本匹配的测试计划而拒绝继续；未生成补丁、未修改生产、未激活经验/成长/习惯。最终 `decision=inconclusive`、`production_effective=false`。这是正确的 fail-closed 结果。
- 01 QQ：5 条 Event 生成消息全部形成 `.sent` ACK。

## 02：冻结分子选择实验

- Job：`job_e8c6513680cd4890`；根 Flow 最终 completed；199 条运行日志；02 QQ 共 11 条 `.sent`。
- 输入为同一 170 分子冻结池；baseline=`rule`，candidate=`maxmin_fingerprint`，复用相同 seeds、选择数量和评价器。
- baseline/candidate 的 QED 为 `0.534122/0.532093`，SA 为 `1.327811/2.016802`，scaffold 数为 `2/5`，最近邻 Tanimoto 距离为 `0.537288/0.661508`。
- 候选提高多样性，但违反冻结的 SA ceiling 且 QED gain 不达标，Settlement 如实 `reject`。
- PDF：`partner_workspace/state/event_runtime/work/job_e8c6513680cd4890/项目进展报告.pdf`，4 页，218,990 bytes，SHA-256 `9ab94bf5749fc4e741eb53cb0f023c2ac0a316ef727890a8756e07f9f71d531b`；QQ 文件 ACK 为 HTTP 200 且含平台 message ID。

## 03：只读主动学习

- 第一次探针 `job_5f77c4e783c84b40` 在想法记录后错误派生 autonomous_evolution，立即停止并标记 cancelled；其产物保留为失败证据。
- 修复 `improvement.experiment_request`：当 `evolution_cycle=false` 时不生成自进化 child。随后强化 `local_idea_record`，要求每个想法绑定原文件 SHA-256、节选 SHA-256 和已验证 quote span，并把逐项局限及总体局限写入 Markdown。
- 最终有效 Job：`job_da976d4855194c05`；46 条日志；0 个 `autoevolution.*` Event；终态 completed；03 QQ 3 条消息全部 `.sent`。
- 产物：`partner_workspace/learning_records/active_learning/2026-09-28/job_da976d4855194c05/ideas.md` 与 `ideas.json`。
- 两个想法为 `Pre-Execution Hypothesis Critique Node` 与 `Semantic Memory Boundary Check Integration`；均包含 Partner 缺口、可证伪假设、最小实验、预期、失败条件、两项局限、来源哈希和逐字引文。没有修改生产代码，也没有宣称 uplift。

## 运行中修复

1. CLI 的 `cli:<subject>` 是审计身份，不是 QQ OpenID。此前省略 `--recipient-ref` 会让 Event 成功但 QQ payload 永久重试。现在真实 submit 在 QQ/both 模式下只会自动采用唯一、已认证的 bot 用户绑定；缺失或多用户歧义时在创建 Job 前拒绝。
2. 主动学习和自进化边界现在由 `evolution_cycle` 硬门控制，学习-only 请求不会进入代码修改 Flow。
3. 主动学习 Markdown/JSON 的来源约束从“只有路径”升级为“路径 + 原文件哈希 + 节选哈希 + quote span + claim”。
4. 两条已完成父 Job 遗留的等待通知 Job 已按权威仓库取消；最终非终态 Job 为 0。

## 验证边界

相关 CLI、主动学习、自进化与生命周期回归为 68 passed。01 本轮证明了无可靠测试时能拒绝候选，不证明产生了新的生产改善；02 是有效负实验；03 形成了可测试想法，尚未执行 downstream matched comparison。
