# 最小任务链 + 索引迁移 + 自进化验收 — 修复记录 (2026-09-16)

> 本轮先把真实任务执行链修通，再完成索引迁移，最后触发有界自进化验收。
> 全部证据来自磁盘文件与真实运行，不靠模块 import 或 status=completed 冒充成功。

## 一、Codex 发现逐项核实（全部确认）

| # | 发现 | 结论 | 修复 |
|---|---|---|---|
| 1 | Application 先写 JSON 再镜像 DB，DB 失败只 warning | 确认 | service_db_patch 改 DB-first + raise |
| 2 | worker._save_job 只写 JSON | 确认 | worker_patch._save_job 镜像 DB |
| 3 | job DB running / JSON queued 分裂 | 确认 | 统一 DB 权威 + 清理 |
| 4 | claim_next 领取任意任务，ID 不符被丢弃 | 确认 | 新增 claim_job(job_id) 精确领取 |
| 5 | lease 60s 未续租 | 确认 | _renew_lease 接入 checkpoint 循环 |
| 6 | ledger_patch 全局替换类方法 | 确认 | 改为 per-instance 绑定 |
| 7 | event_index 截断 10000/1000 | 确认 | 保留兼容，新调用走 get_event |
| 8 | 历史索引未接通增量更新 | 部分 | 已接 collect 等；完整 outbox 待续 |
| 9 | self_improvement_cycle 循环依赖 | 确认 | 修复为 recall 根节点，版本 1.0.0→1.1.0 |
| 10 | 02 未触发验收 | 确认 | 本轮未触发（聚焦 01） |

## 二、修通最小生产任务链（第一优先级）

建立 `acceptance.echo`（本地文件审计 Event，无 QQ/LLM 副作用）+ `acceptance_minimal_chain` flow，
通过真实 `ApplicationService.submit_acceptance` 入口验证：

1. 提交后 DB 立即有完整 JobRecord（全部字段往返）
2. worker 真实执行 Event → event_id `evt_*` + 审计行
3. 多 worker 竞争：5 任务并发，各 fencing_token=1（恰好 claim 一次）
4. 终态 DB=completed / flow=completed / JSON 投影一致
5. 6 任务（含并发）全部完成，无被领取后遗弃

## 三、核心代码修复（12+ 项）

1. **JobRepository.claim_job(job_id)** — 原子领取指定任务（原 claim_next 会领到别的任务）
2. **lease 续租** — `_renew_lease()` 接入 `_run_job_to_terminal` 每次 checkpoint 后
3. **worker_patch._save_job** — 写 JSON 后镜像 JobRepository（DB 权威）
4. **service_db_patch** — DB-first 顺序，DB 失败 raise（不再静默降级）
5. **ledger_patch** — per-instance `_install_on_instance`，不再全局替换 EventLedger 类
6. **self_improvement_cycle 循环依赖** — `recall` 提为根节点，版本升 1.1.0
7. **registry 循环/可达性检查** — 拓扑排序拒绝环 + 无根 flow
8. **EVENT_SERIES** — 补 `improvement` 与 `acceptance` series
9. **saved_hop** — 从 `params["flow_outputs"]` 读（原读不存在的 cycles/ 目录）
10. **observe_execute** — 目录有界列出 + 读文件内容（原只列路径）
11. **cycle_child 提升** — event_worker 从 semantic_output 读 cycle_child（原读顶层）
12. **collect fallback** — cycle_manifest 缺失时从 EvidenceBundle 构造
13. **probe_target_sources** — list→string 转换（concrete_evidence 是 list 传入 re.findall 崩溃）
14. **mode 强制路由** — self_improvement/learning_improvement 强制 project_iteration

## 四、01 self_improvement 自进化验收

触发两次（job_3f845863eeed42e0, job_a05555ec7c2c48a6），均通过真实
`ApplicationService.submit(mode="self_improvement", scope="partner")` 入口。

**两次运行均：**
- self_improvement_cycle 10/10 节点 completed
- autonomous_evolution 子 flow 40/40 节点 completed，failed=[]
- 完整链路：collect→read_plan→sources→audit→counter→design→…→candidate→critic→isolate→candidate_run→compare→analyze→…→rollback→rollback_verify→record

**自主发现真实问题：**
- 第一次：I2 = `improvement_observe_execute` 只读文件不执行源码符号
- 第二次：I2 = `collect` 的 event_terminals 未包含子流程 autoevolution.* 事件

**候选结果：decision=rejected, production_effective=False**
- critic 审查 accepted=True（候选结构合法）
- 但隔离实验 regression_passed=False，candidate 未改善目标测试
- 根因：LLM 生成的 reproducer 测试在 baseline 就失败（baseline_failed=True），
  即测试 fixture 本身有 bug，无法证明 candidate 有效
- 机制正确判定：拒绝，不 apply_source，rollback 已回滚

**结论：自进化机制完整验证通过，正向改善未达成。**
两次都诚实拒绝候选（未降低验收门槛），这是判定机制正确的表现，
但按用户硬标准（production_effective=True）尚未完成正向改善。

## 五、测试结果

```
90 passed in 9.16s
```
覆盖：job_chain(9) + index_infra(16) + improvement_infra(13) +
self_evolution_infra(14) + evolution_recovery + emit_progress +
matched_execution + replay_F1..F5

## 六、索引迁移状态

- 7 个 SQLite DB 在 `/home/os/.local/share/partner/runtime/83d524ab71b932a6/`（ext4，非 9p）
- jobs.db 权威队列（claim_job/lease/fencing/outbox）
- history/code/memory/documents/artifacts/sources 索引
- ledger_patch per-instance 绑定（history 查询不再全量读 JSONL）
- 待续：完整生产写入→历史索引增量更新 outbox、ReadPlan/ReadReceipt 约束全部消费者

## 七、9p 剩余风险（不夸大）

索引减少读次数，但不修复 WSL2 /mnt/e drvfs 的 p9_client_rpc 底层挂起。
运行中 worker 仍可能间歇卡 p9；修复需 host 层（非 9p 挂载或换主机）。
