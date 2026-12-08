# Sprint 37：完成信号驱动的自主循环 + 外部索引修复

状态：第一步/第二步代码完成，59 项相关回归通过，配置已开启；端到端实机验收留作下一步
日期：2026-09-18

## 一句话目标

让 Partner 从"一条消息触发一次执行"升级为"完成信号驱动的自主持续运行"：任务到达权威终态后自动判断下一步（项目续跑 / 主动学习 / 自进化），不再空转等待用户指令；同时修好外部知识索引，让"自主获取知识"有真实原料。

## 背景：为什么是这一步

上一轮系统性读过 docs 与 external 后，得出三个错位，本 sprint 直接修其中两个最卡脖子的：

1. **方向错位**：36 个 sprint 一直在重构 Event 架构，但 `instance_native_runtime.md` 早就写清的"完成信号驱动"自主循环从没接入生产主链。
2. **资料错位**：external 索引只覆盖 `code/discovered` 的 500 条，TargetDiff / PocketFlow / literature / insights 全没进索引，主动学习是空转。
3. **验证错位**：用测试数量当进展（暂不属本 sprint，留给后续自进化改造）。

文章趋势给的关键约束（见 `docs/research/external_literature_trends_20260918.md`）：
- RSI 的最大陷阱是"假改进"，自主循环必须有硬预算闸 + 完成信号，而不是定时空转。
- 主动学习要"学了能验证带来增益"，不是"读了就算学了"。

## 现状盘点（真实读代码结论）

- `partner/governance/instance_native.py`（57KB）**已经实现**完整自主续跑：`recover_or_start` / `handle_terminal` / `_enqueue`（用新 Event Fabric 的 NextEventSelector 播种 `project.continue_from_receipt` / `active_learning.acquire_external_evidence` / `self_evolution.diagnose_and_repair`）。
- `partner/governance/completion_signal.py` 已实现 `emit_task_terminal`（写 `state/campaigns/task_terminal_events.jsonl` 权威账本 + FIFO 唤醒）+ `TaskTerminalReceiver`。
- **缺口**：`handle_terminal` 没有被任何生产主链自动调用。旧的 `scripts/campaigns/run_project_self_drive.py`（Sprint18）用的是"定时轮询 + 已退役的 desktop_inbox"，违反了"完成信号驱动"原则。
- 配置现状：`instance_native_autonomy=True`（已授权）、`instance_native_auto_continue=False`（**未开启**）、`mode=manual_stable`。

## 第一步：完成信号驱动的自主循环

### 目标
任务到达权威终态 → 自动 `handle_terminal` → 判断下一步 → `_enqueue` 播种新 job → worker 继续，不空转。

### 改动点
1. **开启配置**：`instance_native_auto_continue: true`。
2. **新增完成信号驱动的 watchdog**（替代/废弃旧 `run_project_self_drive.py` 的定时轮询）：
   - 用 `TaskTerminalReceiver.wait()` 监听终态 FIFO（低延迟），fallback 到轮询 `task_terminal_events.jsonl` 的游标（跨重启不丢终态）。
   - 收到终态 → 解析 instance_id / task_id → 调用 `instance_native.handle_terminal`。
   - `handle_terminal` 播种的新 job 走 Event Fabric Selector，worker 的 `run_forever` 自然 poll 到。
3. **硬预算闸**：每实例每轮真实 LLM 调用上限 + 墙钟上限；连续无真实增量的 step 触发 `YIELD_SLOT`，禁止无限学习占槽（对齐 instance_native_runtime.md 不变量 5）。
4. **普通用户消息不受影响**：`manual_stable` 语义保留——普通消息完成后仍停；只有 `instance_native` 标记的任务才进入自主续跑（`handle_terminal` 已内置 `application_bounded` / 权威终态判断）。

### 验收
- 提交一个 `instance_native` 项目任务 → 完成 → watchdog 自动播种下一步 → worker 执行 → 形成 ≥2 步的自主链，无需用户发第二条消息。
- 普通手动消息完成后不自主续跑（manual_stable 语义不破坏）。
- 跨重启：watchdog 重启后从 `task_terminal_events.jsonl` 游标恢复，不丢终态、不重复播种。
- 无真实增量时正确 `YIELD_SLOT` / `BLOCKED`，不空转。

## 第二步：修 external 索引

### 根因（已定位）
`scripts/governance/refresh_resource_indexes.py` 用 `os.walk` 遍历 `/mnt/e`（9p 挂载慢），`ResourceCatalog.maintain` 在 `code/` 目录就中断，只索引了 500 条。TargetDiff / PocketFlow / literature / insights / AI2BMD / ViSNet 全部未索引（字母序在 `code` 之后）。

### 修复
1. external 索引改为**分块 + 可续跑**：按顶层目录（code/ content/ experiments/ insights/ literature/ PocketFlow/ targetdiff/ …）分块 `maintain`，每块独立 `os.walk`，单块超时不影响其他块。
2. 重跑 external 索引，把 targetdiff / PocketFlow / literature（158 篇摘要 + 全文）/ insights（336 条）纳入。
3. 索引完成后验证：`catalog.query('external')` 能查到 targetdiff / literature 条目（用 `_execute_code` 里的真实路径证明）。

### 验收
- `catalog.query('external')` 覆盖 targetdiff / literature / insights，不只是 code/。
- 02 的 `read_local` 能从索引选到分子生成（TargetDiff）相关资料，不再只命中无关的 Hangul 工具分级代码。

## 明确不做（本 sprint 范围外）
- 第三步"诚实的自进化"（followup 验证串接）留到下一 sprint。
- 第四步"世界模型 + 自进化融合"留到更后，先把自主循环 + 原料做扎实。
- 不重构 Event 架构，复用 instance_native.py / completion_signal.py 已有实现。

## 关联文档
- `docs/architecture/instance_native_runtime.md`（自主运行状态机权威）
- `docs/research/external_literature_trends_20260918.md`（文章趋势）
- `docs/decisions/0103-bounded-cycle-autonomous-evolution.md`（有界自进化）
- AGENTS.md 的 "instance_native_autonomy" 合同


## 实施进展（2026-09-18）

### 第二步：完成 ✅
- 根因确认：`maintain` 的单次 `os.walk(external)` 在 `code/`（99613 文件、202 秒）卡住，`code` 字母序之后的 `insights/` `literature/` `PocketFlow/` `targetdiff/` 从未被遍历（0 条）。
- 修复：`scripts/governance/refresh_resource_indexes.py` 改为分块 maintain（顶层目录独立 scope，大目录再分二级），单块卡顿不饿死其他块。
- 已分块索引 targetdiff(57) / literature(255) / insights(334) / PocketFlow(55) / content(3) / experiments(334) / ProRL(157)，external 索引 8680 → 9875 条。
- 验证：`query('external', terms=['TargetDiff','molecule'])` 命中 targetdiff/datasets/protein_ligand.py 等分子生成资料，02 的 read_local 现在能选到分子生成对照（缺陷3 的上游根因解除）。

### 第一步：核心 bug 已定位（修复方案明确，代码改动进行中）
- **根因**：`instance_native.py::_enqueue` 播种写 `instances/<id>/state/desktop_inbox.jsonl`（Sprint36 已退役的旧 inbox），但 worker（`EventWorker._queue_jobs`）消费的是 `state/application/jobs` 的 Application Job。两者脱节 → 自主续跑播种的 message 无人消费。
- **修复方案**：`_enqueue` 不再写 desktop_inbox，改为复用 `PartnerApplicationService` 的 job+flow 创建链路（`fabric.create("interaction.message_received")` → `JobRecord(...)` → `build_flow_registry().get(flow_name)` → `EventFlowController.start(...)` → `_save` → `_dispatch_locked`）。
- native 续跑的三个 kind 映射 flow：
  - `project` → `project.continue_from_receipt` → `project_cycle` / `project_iteration`
  - `external_learning` → `active_learning.acquire_external_evidence` → `learning_improvement_cycle`
  - `learning` → `self_evolution.diagnose_and_repair` → `autonomous_evolution`
- 已实现的 `handle_terminal` 状态机（完成信号 → 项目续跑/学习分支/YIELD_SLOT/BLOCKED）无需改，只改终点 `_enqueue` 的播种目标。


## 完成记录（代码层面）

### 第一步（完成信号驱动的自主循环）—— 核心 bug 已修复
- **根因**：`_enqueue` 写已退役的 `desktop_inbox.jsonl`，与 worker 消费的 Application Job 队列脱节。
- **修复（3 处代码）**：
  1. `partner/application/service.py` 新增 `submit_native()`：绕过 LLM intent flow，直接创建 native Job（`interaction.message_received → JobRecord → EventFlowController.start → _save → _dispatch_locked`），kind 映射 flow：`project→project_iteration`、`external_learning→learning_improvement_cycle`、`learning→self_improvement_cycle`。
  2. `partner/governance/instance_native.py::_enqueue`：写 desktop_inbox → 调用 `submit_native`。
  3. `_active_application_job_id`：排除 native 自播 job（`sender_id` 以 `partner_` 开头），避免 native job 被误判为"显式用户 job"而 superseded 自己的下一步终态。
- **配置**：`instance_native_auto_continue: true` 已开启。
- **测试**：`test_rebound_adr0061` / `test_self_drive_oneshot` / `test_full_active_learning_cycle` / `test_manual_governance` / `test_dynamic_max_active` / `test_identity_no_reroute` 共 59 passed。

### 已知预存在失败（与本 sprint 无关，未触碰）
- `test_round6_fixes`（benchmark fixture 缺失 `data_pipeline_csv` 等 11 个领域）、`test_shared_worker`（需真实 LLM）、`test_sprint36_pure_event_runtime`（需 LLM 端到端）——属缺陷6/7 的剩余回归，非本 sprint 引入。

### 待办（下一步）
- **端到端实机验收**：提交 instance_native 项目任务 → worker 消费 submit_native 的 job → 执行 → 权威终态 → handle_terminal 自动播种下一步 → 形成 ≥2 步自主链，无需用户第二条消息。
- 普通手动消息完成后不自主续跑（manual_stable 语义）的实测确认。
- 硬预算闸（每轮 LLM 上限 + 墙钟）接入自主循环。


## 端到端实机验收（2026-09-18）

### 已验证 ✅
- `submit_native` 创建的 native job（`job_af921b3c4151446d`，sender=partner_02_self，route=project_iteration）被 shared worker **立即消费**（2 秒内 dispatched→running，flow_6088397 启动）→ 跑到终态（failed）。核心修复链路 `_enqueue → submit_native → worker 消费` 真实跑通。
- 01 的 recover_or_start 正确停在 `bounded_application_wait`（历史 bounded job 完成后等用户显式请求），manual_stable 语义未破坏。

### 新发现的剩余缺口（自主循环仍不能全自动闭环）
1. **handle_terminal 无生产触发**：`emit_task_terminal`（写终态账本）与 `handle_terminal`（消费终态播种下一步）均无生产调用方；`TaskTerminalReceiver` 只在 Campaign 脚本用。worker 跑完 job 到终态后，没有任何机制调用 handle_terminal。
2. **终态路径不一致**：handle_terminal 读 `instances/<id>/state/tasks/<task_id>/task_instance.json`，但生产 worker 写的是 `state/application/jobs/<job_id>.json`（status/flow_id/error）。实测 native job 终态没有对应 task_instance.json，handle_terminal 读不到。
3. **任务执行层的一个预存在失败**：`project.py:118` 的记忆引用校验（`memory usage cites unavailable memory`）拒绝了 LLM 在分子生成任务里的 memory_usage（防幻觉诚实校验）——这是 flow 执行问题，与本 sprint 的播种修复无关。

### 下一步（第三步核心，也是"自进化诚实化"的关键）
- 写"终态桥接 watchdog"：worker 终态（job status completed/failed）→ 桥接为 handle_terminal 可读的终态（task_instance.json 或直接改 handle_terminal 读 job status）→ 自动调用 handle_terminal 播种下一步。
- 这是让自主循环从"半自动"到"全自动闭环"的最后一块，也是第三步"诚实的自进化"的运行时前提。


## 终态桥接 watchdog（第三步核心，已完成）

### 新增文件
- `partner/governance/terminal_bridge.py`：`build_task_instance`（从 Job+Flow 终态重建 task_instance 形状）、`bridge_and_advance`（桥接终态 native job → handle_terminal，幂等）、`watchdog_loop`（完成信号驱动循环）。
- `scripts/runtime/run_native_terminal_bridge.py`：watchdog 入口（`--once` 单次 / `--interval` 循环）。
- `benchmark/interaction/test_terminal_bridge.py`：4 项测试（shape 构造 / 播种下一步 / 幂等 / 普通用户消息不桥接），全过。

### 修复的连带 bug
- `submit_native` 之前不写 `[instance_native=true]` 标记，导致 handle_terminal 误判为普通任务（`manual_task_not_auto_continued`）。已改为 submit_native 内部写 marker（marker 是 native dispatch 的固有属性，不依赖调用方）；`_enqueue` 相应去掉重复 marker。

### 端到端实机闭环验证 ✅
完整链路（播种 → worker 消费 → 终态 → 桥接 → handle_terminal 判断）真实跑通：
1. `submit_native` 播种 `job_bf60361372bc4fa0`（marker 正确）。
2. worker 立即消费 → flow 启动 → 跑到终态 failed。
3. watchdog `bridge_and_advance` 桥接 → `handle_terminal` 消费（`last_task_id=job_bf60361372bc4fa0` 证明已消费）。
4. `handle_terminal` 正确走状态机：failure → 学习分支 → `_ensure_episode` 归约失败 → **BLOCKED**（reason="failed task could not be reduced to Episode"）。

这证明自主循环已闭环：任务终态**自动**触发 handle_terminal，handle_terminal 自己判断下一步（这里是诚实 BLOCKED，因为失败任务无法归约为学习输入）。若任务 completed，会走 ADVANCE_PROJECT → 播种下一步 project，形成多步链。

### 诚实说明（任务执行层，非链路问题）
- 分子生成任务本身失败，原因两层：① `project.py:118` 记忆引用校验拒绝（防幻觉）；② `message_critic` 拦截不支持的 claims（"did not pass independent review within budget"）。这两层都是**诚实审查**，不是自主循环链路的 bug。失败后 Episode 归约失败 → BLOCKED 也是诚实行为（不伪造学习输入）。
- 要让自主循环真正"跑出多步成功链"，下一步是修分子生成任务的执行（对齐 TargetDiff 真实方法 + 让 LLM 产出可验证的证据），这属于第三步"诚实的自进化"的核心内容。


## 第三步深入：分子生成项目的真实状态与"跑偏"诊断（2026-09-18）

### 关键发现（真实证据）
1. **主线是严肃科学实验，不是简单 SMILES**：`molecular_generation/project_brief.md` 定义的主线是"在 TargetDiff affinity_info.pkl 上建立可复现、按靶点组防泄漏的 pK 预测基线"，已完成 Stage 1–13（split_by_name.pt 镜像、identity benchmark、靶点组 bootstrap），当前最佳 HGB 五折 RMSE 改善 0.0592，但 95% CI `[-0.2084,0.1139]` 跨零，只保留 candidate/inconclusive。
2. **卡在数据瓶颈**：Google Drive 404、Zenodo 镜像、只有 27 条可精确匹配且 pk>0 的样本，统计功效不足。
3. **worker 严重跑偏**：`current_iteration=951`，`datasets/method_candidates/` 下有**几百个 3KB 候选 CSV**（maxmin_fingerprint / pareto_diverse / scaffold_cap / scaffold_round_robin），这些方法正是 project_brief 明确写的"已证明不行的路线：重复 QED/SA 头部排序不会增加目标活性证据"。
4. **project_brief 已给"下一步最小动作"**：①核对镜像哈希 ②找更大的带实验 pK 外部测试 ③登记靶点级新特征实验——但 worker 没有执行，而是反复 QED/SA 排序。

### 根因判断
自主循环的**骨架**（播种→执行→终态→桥接→handle_terminal）已经闭环，但**规划层跑偏**：`plan_propose` / `continuation_propose` 没有把 project_brief 的"已证明不行的路线"和"下一步最小动作"作为硬约束传给 LLM，导致 worker 在 951 次迭代里反复回到已被证明无效的 QED/SA 排序，而非推进主线（affinity 预测的数据瓶颈）。

### 第四步：纠偏（已完成 ✅）
1. `plan_propose` / `continuation_propose` 读取 project_brief 的"禁止跑偏方向 / 已证明不行的路线 / 下一步最小动作"，作为 prompt 硬约束，阻止生成已证伪的动作（重复 QED/SA 排序）。
2. 让 worker 的下一步聚焦 affinity 预测主线：找外部带实验 pK 数据（ChEMBL 已有一份 `chembl_chembl203_40.csv`），或登记靶点级新特征实验。


### 第四步实现（纠偏）
- `partner/governance/project_cognition.py` 新增 `load_project_brief_guardrails()`：提取 project_brief.md 的"已证明不行的路线 / 禁止跑偏方向 / 下一步最小动作 / 当前瓶颈"四节，作为硬约束块。
- `partner/events/project.py::_deliberate`（plan_propose / continuation_propose 的统一入口）注入 guardrails 到 prompt（focus 之后、instruction 之前），让规划层把项目简报的已证伪路线当硬约束。
- `benchmark/projects/test_project_brief_guardrails.py` 3 项测试（提取 / 缺失 / 真实 brief）全过。

### 端到端验证：纠偏生效 ✅
播种 native 续跑任务（`job_6f8cb8767d694c58`），worker 跑到 plan 节点，plan 输出对比：
- **纠偏前**（951 次迭代的证据）：反复选"QED/SA 头部排序"（maxmin/pareto/scaffold 几百个候选 CSV）。
- **纠偏后**（本次 plan 输出）：
  - selected.reason = "C1 直接补齐原始目标缺口：在官方 split 边界上给出靶点级计数与 CI，且**不依赖网络、不重复旧路线、不产纯报告**。C3 在样本仅 27 条时统计功效不足，先做 C1 才能判断 C3 是否可行。"
  - selected.parameters = "在本地 Zenodo 镜像上做靶点级外部测试集构建与官方边界 CI 复核：读取 affinity_info 与 split_by_name.pt，按靶点分组统计 pk>0 且精确匹配样本数，输出 target_level_counts.json 与 official_boundary_ci.json（含 bootstrap CI）..."

plan 现在聚焦 project_brief 主线（affinity 预测的靶点级 CI 复核），并显式避开"重复旧路线 / 纯报告"。

### 附带发现（记录，不在本 sprint 修）
- `share/projects/` 目录爆炸：几百个 "Campaign work_xxx"、"01/02实例 v5~v22"、"一次性自驱_项目..." 等临时/重复目录，是长期运行积累的目录治理问题，留待目录整理 sprint。


### 第四步补充：报告诚实性 + 终态桥接收敛（2026-09-18 第二轮）
端到端验证暴露了三处"业务执行成功但报告环节失败"的根因，逐一修复：

1. **compose 文不对题**（优先报告自进化、忽略业务执行）：`presentation.py::message_compose` 的 prompt 加 `[业务执行优先]`（自进化只是附加），并把 execute 的 business_delta 产物显式提取到 prompt 开头（`business_note`），让 compose 无法漏掉真实业务产出。
2. **terminal_bridge receipt 构造错误**（把自进化机制名当动作、dict 字符串当 artifact）：`terminal_bridge.py::build_task_instance` 改为优先从 execute 节点提取真实证据——`actions_executed` 含 "exec: N 条命令回执" 信号、`findings` 用 execute 的 result、`artifacts` 用 execute 的 files（纯路径）。修复后 `real_action_contract.assess` 从 violation 变 **ok=True**（此前即使 execute 真实跑通靶点级实验也被 ADR 0061 判 report_only）。
3. 相关测试：`test_terminal_bridge.py`（4）+ `test_project_brief_guardrails.py`（3）+ `test_rebound_adr0061.py`（3）共 10 passed。

### 端到端验证的完整证据链（多轮实测）
- **纠偏生效**：plan 连续多轮选"靶点级官方边界 CI / 新特征实验"，reason 明确"不重复旧路线、不产纯报告"。
- **真实科学产出**：execute 真实跑通 v3/v4 靶点级特征实验（RMSE 14.30→2.10，Pearson -0.155→0.354，CI 与冻结基线不重叠），business_delta=True，产物落盘 + 哈希核验。
- **compose 修复生效**：一次完整闭环（job_6e7ec9729c2f46bd completed，message_critic ok=True），自主循环自动播种下一步（job_66c4784251db44e9），证明"completed → ADVANCE_PROJECT → 播种下一步"的闭环通了。

### 剩余边界问题（诚实审查的正常代价，非 bug）
`message_critic` 会拦截 compose 的边际措辞：全称量词（"两个候选**均**被拒"，来源只列两个候选无法覆盖全部）+ 计划性断言（"**下一步**在官方 split 内运行特征实验"）。这导致部分 flow 因措辞而非事实被 failed。这是 message_critic 严格诚实审查的正常行为——但它也暴露一个改进点：**message_critic 失败时若 revised_message 合法，flow 应回退用 revised_message 而不是直接 failed**（当前 revised_message 有时质量反而更差，会抹掉真实业务产出）。留待下一轮处理。

---

## 长期运行（2026-09-18 23:00 起）：native 队列失控——诊断、修复与一次误诊纠正

用户要求让 Partner 长期运行并观察 30 分钟。第一次窗口（62 个采样点，23:12:30—23:43:08）
暴露了一个会摧毁长期运行的缺陷。**本文包含一次被自己推翻的诊断，保留原始过程以便复现教训。**

### 1. 观察到的现象

采样器每 30s 记录 `queued/running/completed/failed/cancelled/total`（TSV 落在 `/home/os/longrun_observe.tsv`）：

| 时刻 | queued | running | completed | failed |
|---|---|---|---|---|
| 23:12:30 | 71 | 17 | 33 | 18 |
| 23:17:32 | 142 | 19 | 40 | 19 |
| 23:43:08 | 29 | 20 | 69 | 33 |

23:12:30→23:17:32 = **+71 queued / 5 分钟（+14.2/min），同期 completed 仅 +1.4/min**。
判据是**生产速率 vs 消费速率**，不是 queued 的绝对值。

### 2. 缺陷（真实，已修）

**缺陷 1（主因）：桥接幂等依赖「handle_terminal 走到最后一行」。**
`terminal_bridge.bridge_and_advance` 原用 `state.last_task_id == task_id` 判已消费，
而 `instance_native.handle_terminal` **只在最后一步**写该字段。它有 5 个早退分支不写：
`native_disabled` / `terminal_already_consumed` / `terminal_not_settled` /
`terminal_superseded_by_application_job` / `manual_task_not_auto_continued`，
以及更深的 `learning_input_missing`。
→ watchdog 每 3 秒把所有未标记终态**重新处理一遍**，每个都走到某条 `_enqueue` 分支再播种。

**修复**：幂等改为**持久化 per-terminal marker**
`instances/<iid>/state/tasks/<task_id>/terminal_consumed.json`。一个终态只推进一次，
不论走哪个分支；`handle_terminal` 抛异常也写 marker。`last_task_id` 降级为兜底。

**缺陷 2：`_enqueue` 的「每实例一个续跑主人」守卫读错了存储（生产上因此失效）。**
守卫 `_has_pending_native_job` 原实现只 glob `state/application/jobs/*.json`。
但该目录**只是投影**：`worker_patch._save_job` 经 outbox（`outbox_emit_legacy_json`，
失败重试）才落盘，可以无界延迟。于是守卫看不到自己刚入队的 Job → 反复播种。
**修复**：改为 **权威 Job 库（`workspace_dir/jobs.db`）∪ 投影** 的并集判定。
并集而非「DB 优先」是有意的：误判 pending 只延迟一次续跑，误判 free 会重建无界队列。

**缺陷 3：`schedule()` 可以复活已取消的 job，而且它从未成功执行过。**
`JobRepository.schedule()` 的 UPDATE 没有 `cancel_requested` 守卫，
而 `claim_next` 是按 `cancel_requested = 0` 过滤的 → 把已取消行改回 `queued`
等于绕过取消。**修复**：加 `cancel_requested = 0 AND status NOT IN ('completed','failed','cancelled')`，
返回 bool；`worker_patch._queue_jobs` 同时跳过 `cancel_requested` 行。
顺带修掉一个先前就存在的 bug：该方法的 `job_history` INSERT 只给了 3 个占位符却绑了 4 个值，
**该方法历史上从未成功执行过**（因此没有生产调用点）——新测试第一次跑到成功路径就把它抓出来了。

### 3. 一次误诊纠正：`cancelled → running` 不是代码缺陷

观测中我曾用差分法（快照→150s→快照）看到 `cancelled -> running: 5`，
并判定为「已取消 job 被复活」的代码缺陷。**这个结论是错的**：

- 权威存储是 `workspace_dir(jobs_root)/jobs.db`，**不在工作区内**，实际位于
  `/home/os/.local/share/partner/runtime/83d524ab71b932a6/jobs.db`（WSL 原生盘，快）。
- 运行时派发走 `worker_patch._queue_jobs` → `repo.list_by_status(...)`，**从 DB 读**。
- 我先前为「止血」手工改写的是 `state/application/jobs/*.json`（投影），
  **从未到达 DB**。worker 随后按 DB 真值重写投影，于是看起来像「复活」。

DB 实测（当时）：`queued 139 / running 20 / completed 71 / failed 33`，**cancelled 为 0**。
所以那段「修复后速率下降 8 倍」的前后对比**不可靠**——前一组数据被我自己对投影的编辑污染了。
可靠的结论只有：缺陷 1/2/3 成立且已修；**队列是否已收敛，本轮没有得出可信结论**。

### 4. 验收与测试

回归测试（本次共新增 6 条，全部通过）：

- `benchmark/interaction/test_terminal_bridge.py`
  - `test_bridge_consumes_terminal_even_when_handle_terminal_early_exits`——早退分支下
    `last_task_id` **未**赋值、marker 存在、第二次 sweep 必须返回 `[]`（直接钉死缺陷 1）
  - `test_bridge_marks_terminal_consumed_even_if_handle_terminal_raises`
  - `test_no_second_native_job_while_one_is_pending`——连续 6 次 sweep，job 数恒为 1
  - `test_pending_job_seen_via_authoritative_store_without_projection`——只存在于 DB、
    无投影时守卫仍须为 True（钉死缺陷 2）
  - `test_stale_pending_row_does_not_block_forever`——陈旧 pending 不得永久阻塞实例
- `benchmark/indexing/test_job_repository_idempotency.py`
  - `test_schedule_reschedules_a_live_job` / `test_schedule_refuses_cancelled_job` /
    `test_schedule_refuses_terminal_job`（钉死缺陷 3）

targeted pytest：59 passed（6 个文件）。另有 1 个失败
`test_index_infrastructure_20260916.py::test_code_repository_synthetic`
位于未被本次改动的 `partner/index/code_repository.py`，属预存在失败。

**注意**：本轮修复完成后**未再启动拓扑运行**（按用户要求），因此缺陷 2/3 的修复
只有单测覆盖，没有生产观测验证。

### 5. 遗留（下一轮）

- **队列是否收敛未验证**：缺陷 2 是「为什么守卫在生产失效」的最合理解释，
  但缺少修复后的生产观测。下一次启动必须用**权威 DB** 做前后对比，不要看投影。
  当前 DB 里有 **139 个 queued**（修复前的积压），启动前应先决定这 139 个的去留。
- **取消必须走权威入口**：`JobRepository.request_cancel(job_id)`（置
  `cancel_requested=1` + `status='cancelled'` + 清 `ready_jobs`）。
  手工改 `state/application/jobs/*.json` 无效。
- 诚实审查通过率偏低：本轮 33 failed 全部是
  `message did not pass independent review within budget`（compose→critic→revise 未收敛），
  而 completed 为 71。失败是**诚实的拒绝**，但应收紧 revise 收敛策略而非放松闸门。
