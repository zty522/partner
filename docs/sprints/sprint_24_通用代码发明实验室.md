# Sprint 25：通用代码发明实验室

**状态**：20-case shadow passed / One real Issue canary passed and rolled back  
**开始日期**：2026-09-08

## 目标

让 Partner 从可复现 Issue 提出源码补丁，并用它未见过的隐藏测试和独立 critic 做隔离验证，而不是继续依赖少量固定 recipe。

## 已实现

- [x] `generic_code_candidate_shadow` Event。
- [x] 1–3 个白名单小型 Python 文件；禁止 tests、Reward、晋升、成熟度和自修改实验室文件。
- [x] baseline 必须由预先存在的测试真实失败。
- [x] MiniMax 只得到脱敏 Issue 和目标源码，不得到隐藏测试。
- [x] 临时仓库副本应用 unified diff；生产工作树不变。
- [x] reproducer、hidden test、独立 LLM critic 三门。
- [x] Event-first proposed/started/completed 账本链。

## 真实实验

隔离 benchmark 中 transient provider status 被错误归为 permanent。真实运行保留了两次失败 Candidate：一次使用裸 `@@`，一次上下文缩进不能严格应用，均记完整 `candidate/proposed → experiment/started → experiment/completed/rejected`，没有粉饰。协议增加数值 hunk range 和仅用于上下文匹配的 `--ignore-space-change`；目标文件仍须精确白名单，机器测试仍拥有最终权威。

第三次 `generic_code_candidate_20260908T234226_0800` 中，MiniMax 提出把 transient 集合改为 `retryable_error`；baseline 真实失败，隔离 Candidate reproducer 1/1、hidden 1/1 通过，独立 critic 为 causal pass / promote。最终只记 `validated_shadow`、`production_effective=false`，生产 fixture 与 Partner 源码均未改变。Critic 建议的扩展覆盖仍是生产 canary 前待办，不把 advisory 当机器测试。

Candidate ID 已从秒级时间改为“时间 + 随机后缀”，并发或同秒多实验不再覆盖彼此的证据目录。以下 20 题验收前只有一个受控修复通过，因此先以多缺陷隐藏测试扩展证据，而没有把单例提前写成成熟。

## 20 题隐藏测试验收（2026-09-09）

- 新增隔离基准 `benchmark/studies/code_invention_20/repo`，覆盖重试分类、边界约束、稳定去重、配置解析、退避、host 白名单、脱敏、分块、版本、合并、超时、Top-K、空统计、路径包含、状态、Retry-After、幂等键、非有限数、扩展名和分页 20 种独立缺陷。
- 每题公开 reproducer 与隐藏测试使用 pytest node ID 独立执行；模型只看到 Issue 和目标源码，不看到任何隐藏测试内容。node ID 经过字符白名单并反查预存测试文件。
- 首轮只有 3/20 通过，10 题 diff 无法应用、6 题 surface 不合法、1 题被隐藏测试否决；完成信号诚实为 `INSUFFICIENT`。
- 根因修复不是放宽测试：格式异常先允许一次受限 LLM diff repair；若行号不准，则仅在完整 old hunk 于白名单源码中**唯一精确匹配**时应用。禁止 patch fuzz，禁止改测试，仍由 candidate/hidden/critic 三门裁决。
- 修复后最终 18/20 个不同 case 为 `validated_shadow`，case 7 与 18 仍由机器/隐藏门拒绝；总计 49 次尝试全部保留，没有覆盖 rejected 历史。报告为 `partner_workspace/state/code_invention_20_benchmark.json`，完成信号 `PASS`。
- 治理 epoch 在本轮 49 次尝试后仍通过完整性验证；01:42 验收时为 277 条权威事件。

## 生产解锁门

20 题的“至少 15 个有效修复”已以 18/20 达成，且零次测试篡改。用户本轮显式取消等待第三自然日，Sprint 24 的其他门用真实 provenance 通过，因此允许进行一次人工授权、有 Issue 绑定、有预算、可回滚的生产观察。

## 真实 Issue 可回滚 Canary（2026-09-09）

- 选择历史真实 Issue `issue_7f1e077697f6`：04 续跑时丢失上一轮 artifact handoff / Receipt。
- baseline 在 9000 字符预算下真实复现：protected Receipt=false、trajectory=0、research evidence=0。
- `candidate_research_downstream_a420574f08ad` 通过 allow-listed Event 进入 bounded canary，返回当前
  Receipt、3 条同项目轨迹、2 个重新核验的源码/论文证据。
- `canary_14d182b37eff20c0` 只记一条 accepted observation，之后在 `finally` 路径显式回滚；回滚后
  resolve 为 inactive，control policy 没有 full promotion，Candidate 仍 `production_effective=false`。
- 这证明真实 Partner Issue 的生产 Candidate/回滚基础设施，而不是证明 20 类通用**代码补丁**均已生产验证。
  后续源码补丁 canary 仍需另选一个当前可复现且目标文件在白名单内的真实 Issue。
