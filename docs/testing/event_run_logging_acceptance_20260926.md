# Event 运行日志与单轮门控真实验收（2026-09-26）

## 修复内容

1. 在 Event Runner 共同边界记录消息、Flow 计划和每个 Event 的输入输出。
2. 将后台 Event 重复轮询压缩为一次 waiting 记录。
3. 意图契约可提取用户明确声明的 `max_rounds`，实例 rollout 默认值不得覆盖它；结构化请求参数优先级最高。
4. `report_policy=none` 在 Flow 图上跳过 `report` 与 `report_ack`，`cycle.report_request` 另有防御性检查。
5. `finish.delivery_verified` 按 `report_required` 验收；禁止 PDF 时不再要求不存在的 PDF ACK。
6. `code.db` schema 升为 v2，旧 `repo_files` 表自动补 `mtime`，避免复用原生索引目录时解析失败。

## 真实 Job

- Job：`job_7755e4e955f548c5`
- instance：`02`
- project：`molecular_generation`
- 约束：`evolution_cycle=true, max_rounds=1, action_seconds=300, report_policy=none`
- 终态：`completed`，无 Job error

实际 Flow 只有：

- `flow_e59d7cf319a14499`：`project_cycle`，completed；
- `flow_36b3bd39365747d7`：`project_cycle_round`，completed。

父 Flow 明确跳过 `design_two` 至 `impact_three`，并跳过 `report`、`report_ack`；没有创建 `pdf_report` Flow。

## 实际产物

`event_log_acceptance_v2.json` 回读有效：

```json
{
  "count": 953,
  "source_dir": "~/partner_workspace/share/projects/molecular_generation/governance/receipts",
  "timestamp_utc": "2026-09-26T09:49:04Z"
}
```

SHA256：`87d50bc6959b2fbad3b49dcdd083ddca06f7ff68762f786a4790279d0727fc32`。

Settlement 判定 `complete`、`continue_iteration=false`。主动学习因没有可由外部证据解决的知识缺口而不触发。Partner 运行后审计覆盖消息理解、方案、Event Flow、执行、轮次、主动学习、交付、PDF 和记忆，未发现满足自进化硬门的机制缺陷，因此自进化结果为有证据的 `no_change`，没有为了“必须修改”而制造候选。

## 测试

- Event 日志、周期门控、旧索引迁移相关测试：34 passed。
- 首轮全仓回归：1415 passed、4 skipped、1 failed；唯一失败复现出旧 `code.db` 缺 `mtime` 的迁移问题，现已修复并加入迁移回归测试。
- 修复后最终全仓回归：1418 passed、4 skipped、5 warnings，耗时 513.27 s；退出码 0。

## 保留边界

这次运行验证运行可观测性、单轮停止、报告禁用和自进化审计触发。它没有证明开放项目上的长期自进化 uplift，也没有触发主动学习候选的 downstream matched comparison。
