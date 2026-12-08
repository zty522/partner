# 给 Codex：把 commitment 内核接到真实项目并启动两轮 Bet canary

这是 commitment 内核（分支 `feature/commitment-kernel`，HEAD `b053b0b5`）语义纠偏完成后的下一步。
本轮授权在该分支继续改代码，**并首次在真实项目上运行** commitment 内核：两轮有界 Bet canary。

目标只有一个：证明这个内核能在**真实项目**上跑完一个"提出方向 → 选择并冻结 → 有界执行 →
独立测量 → 证据结算 → 停止/继续"的闭环，并且**在有真实证据的情况下给出正确的结论**——
包括正确地判"不达标""无改善""不可发布"。

跑出好看的数字不是目标。**正确地不肯晋升**和**正确地晋升**同等算成功。

---

## 一、授权范围与硬边界

**本轮允许**

- 在 `~/partner_commitment`（分支 `feature/commitment-kernel`）修改内核、适配层、
  benchmark、测试与文档；
- 新增一个只读的生产 Job 投影、一个续跑所有权锁、一个真实项目领域执行器/评测器、
  一个 canary 入口脚本；
- 在真实项目 `molecular_generation` 快照上运行**最多 2 轮** bet；
- 运行离线测试、隔离 fixture、RDKit 计算、项目本地的 CPU 分析与 bootstrap；
- 必要时调用 DeepSeek Flash 提出候选，**本轮总计最多 6 次调用**。

**本轮严禁**

- 启动/恢复旧自主主链：`scripts/runtime/run_instance_native_runtime.py`、
  `run_native_terminal_bridge.py`、`run_native_readmission.py`、共享 worker、
  `run_overnight_canary.py`；不得把 `instance_native_auto_continue` 打开或依赖它；
- 领取、取消、重排、改写或"顺手清理"生产 Job 存储里任何一条记录
  （`/home/os/.local/share/partner/runtime/83d524ab71b932a6/jobs.db`，当前 queued 139 /
  running 20 / completed 71 / failed 33，mtime `2026-09-18 23:46:09`）。它只能被**只读投影**读取；
- 修改 `main` 分支、push、merge、删除 worktree、改全局 `.gitignore`；
- 处理 QQ / Web / PDF / 交付渠道 / 世界模型 / 多 Partner 协同；
- 启动无预算 GPU 训练（本项目也明令禁止）；
- 把 8 分子 QED/SA 隔离切片当成真实项目证据（它只是 fixture 与回归切片，保留不动）。

**遇到任何需要突破上述边界的情况：停下并如实报告，不要"临时放宽一下"。**

---

## 二、开始前固定现场

先读取并记录：

- 内核文档在 **worktree** 里（不在 main 仓库）：
  `~/partner_commitment/docs/architecture/commitment_loop.md`、
  `docs/decisions/0104-commitment-kernel-sidecar.md`、
  `docs/decisions/0105-commitment-semantic-corrections.md`、
  `docs/testing/commitment_kernel_acceptance_20260919.md`；
- 真实项目 `$PARTNER_WORKSPACE/share/projects/molecular_generation/`（`$PARTNER_WORKSPACE`
  默认解析为 `~/partner_workspace`）：
  - `project_brief.md`、`project_contract.json`、`state.md`、`exploration_log.md`；
  - `metrics/method_candidates.jsonl` —— **真实方法候选证据账本**，每条含
    `method_id` / `baseline` / `candidate` / `replicate_seed` / `source_rows_used`，
    候选应优先从这里取，而不是自己发明；
  - `datasets/method_candidates/*.csv`（约 356 个候选 CSV）、
    `datasets/docking_holdouts.jsonl`、`datasets/experimental_synthesis_evidence.jsonl`、
    `datasets/bootstrap/molecular_synth_comparison.csv`；
- 内核现状：`partner/commitment/`、`partner/application/commitment_adapter.py`、
  `benchmark/commitment/`（应 109 passed）。

**数据可用性自检（必须在报告里回答）**：项目简报的 pK/RMSE 主线依赖 TargetDiff
`affinity_info.pkl`（作者 Drive 已 404，本地来自 Zenodo 镜像）。启动 canary 前先确认该数据与
torch/HGB 等依赖在本地是否真的可用；**不可用就如实保留失败**，改用一个项目自己声明、
且本地数据确实支持的动作（例如镜像哈希核对 scout、`method_candidates.jsonl` 的证据重算），
不要用占位数字硬凑一个"通过"。

记录并在报告中给出：

- worktree 与 main 的 HEAD、`git status --short --ignored`；
- 生产进程数（应为 0）；
- 生产 Job DB 的**精确路径**计数与 mtime（**不得用 runtime 目录 glob 猜权威库**）；
- 真实项目 `project_brief.md` 里"当前最佳结果 / 当前瓶颈 / 已证明不行的路线 / 下一步最小动作 /
  禁止跑偏方向"的**逐条摘录**。

---

## 三、必须先完成的三项工程改动

### 改动 1：生产 Job 只读投影

新增模块（建议 `partner/index/job_readonly_projection.py`），要求：

1. 只通过 `sqlite3.connect("file:<db>?mode=ro", uri=True)` 打开权威 Job DB；
2. 只暴露查询方法（如 `counts_by_status()`、`list_queued(limit)`、`recent_terminal(limit)`），
   **不得**存在 `claim_*` / `request_cancel` / `schedule` / `INSERT` / `UPDATE` / `DELETE`
   任何写路径；
3. DB 路径必须**显式传入**或由 `workspace_dir(workspace)` 解析，禁止猜；
4. 投影结果带 `read_at`、`db_path`、`db_mtime`、`counts`，写入内核产物目录用于审计；
5. 测试：写路径不存在；对只读连接执行写语句必须抛错；计数与直接只读查询一致。

### 改动 2：续跑所有权锁（与旧主链互斥）

在 canary 启动前必须满足并**在代码里强制**：

1. 若检测到旧主链进程（`run_instance_native_runtime` / 共享 worker / terminal bridge /
   readmission）在运行，canary **拒绝启动**并记一条 Issue；
2. 获取 `<workspace>/state/commitment_canary/OWNER.lock`（含 owner id、pid、启动时间、方案摘要），
   同一时刻只允许一个 canary owner；陈旧锁（进程已死）可被判为 stale 并记 Issue 后接管，
   **不得静默覆盖有效锁**；
3. 退出时正常释放；异常退出留下的锁必须可被下一次启动识别为 stale；
4. 测试：互斥、stale 接管、旧主链在跑时拒绝启动，三条都要有。

### 改动 3：真实项目领域执行器 + 确定性评测器

**这是本轮最关键的一步。** 现有 `AllowListedMoleculeExecutor` + QED/SA 评测器是 8 分子 fixture，
**不得**用于真实项目结论。为 `molecular_generation` 新增：

- **执行器**：动作必须是**项目自己声明的**科学动作，来自项目候选空间，例如
  （a）镜像/作者来源哈希核对 scout；（b）不使用官方测试折调参的靶点级新特征实验；
  （c）寻找更大带实验 pK 外部测试的检索 scout。每个动作必须真实执行并写出**产物文件**
  （JSON/JSONL/CSV），产物里是原始数字，不含任何"结论"或"自我评价"文本；
- **评测器**：确定性、只读产物、与 agent 输出隔离（沿用 `ArtifactIsolation`）。指标至少包含：
  - `rmse_delta`（候选相对基线在**官方 identity 边界**上的 RMSE 改善，符号约定写进代码注释）；
  - `bootstrap_ci_low` / `bootstrap_ci_high`（靶点组 bootstrap，**必须真实重算或从项目已有
    证据文件读取并校验哈希**，不得编造）；
  - `valid_train` / `valid_test` / `group_intersection`（用于证明没有跨靶点泄漏）；
  - 一个 `guardrail` 指标：`group_intersection == 0`（否则该实验无效）。
- **诚实要求**：如果项目数据/依赖不可用（例如 `affinity_info.pkl` 或 torch 缺失），
  **保留真实失败**：执行器返回 failed、评测器判 `missing`，结算判 `invalid`/`inconclusive`。
  绝不允许用占位数字凑出一个"通过"。

同时给这三项各写行为测试，并入 `benchmark/commitment/`。

---

## 四、canary 的运行定义（两轮 Bet）

在真实项目快照上跑**恰好两轮**，每轮一个 bet，`environment="production_canary"`。

### 第 1 轮：真实项目上的第一个可证伪问题

- `project_id="molecular_generation"`，`question` 必须来自项目简报的**下一步最小动作**，
  例如："在只使用官方 identity 边界、且不调参官方测试折的前提下，候选 M 能否把线性基线的
  RMSE 改善提高到 ≥ <冻结阈值>，同时靶点组 bootstrap 95% CI 下界 > 0？"
- 候选 ≤3，且必须来自项目 `metrics/method_candidates.jsonl`、`datasets/method_candidates/`
  或简报声明的"下一步最小动作"，**不得**自造与项目无关的候选；
- **项目已否定的路线不许重跑**：`project_brief.md` 明写"重复 QED/SA 头部排序不会增加目标活性证据"、
  "把 Vina 同时作为 X 与 y 的身份回归是假进展"。而 `metrics/method_candidates.jsonl` 里存的正是
  这类 QED/SA 对比记录。把它当作"项目进展"重跑一遍，就正好是本轮要防的失败模式；
- 冻结预期用 `kind="delta_over_baseline"`：`threshold` 与 `min_delta` 明确写死；
  另加 `kind="guardrail"` 让 `group_intersection == 0` 成为硬门；
- 失败条件必须包含项目自己的标准：**bootstrap CI 跨零 ⇒ 不许说改善**。
  这是项目简报已经写明的规矩（"95% CI [-0.2084,0.1139] 跨零，禁止生产晋升"），内核必须复现它；
- baseline 必须是**证据**：由项目既有证据文件 + 本次真实重算构成，
  `provenance` 二选一并写清（`fresh_execution` 或 `reused_frozen_evidence` + 兼容性证明）；
- 预算：`wall_clock_seconds ≤ 1800`、`actions ≤ 2`、`rounds = 1`、LLM calls ≤ 3。

### 第 2 轮：检验"无新证据不得转向"与预算边界

第 2 轮**不是**为了再刷一个数字，而是为了验证两条内核不变量在真实环境里成立：

- 若第 1 轮 `supported` 且 `publish_eligible=False`（例如 `replicates<2`）：
  必须**不为凑发布而重复同一动作**——重复无新证据的动作要被判 `repeat_without_new_evidence`；
- 若第 1 轮 `falsified`/`inconclusive`：只有出现**新证据**（新的产物哈希、新的外部来源、
  新的数据切片）才允许转向，且 `earliest_turn_round` 与 `require_new_evidence_to_turn` 必须真的生效；
- 两轮之间必须共享同一 baseline 证据或给出复用证明；
- 总预算：两轮合计 `wall_clock ≤ 5400 秒`、LLM calls ≤ 6、总 actions ≤ 4。
- **绝对 deadline**：canary 进程总运行不超过 90 分钟；到点必须优雅停止（SIGTERM handler），
  不得因为"再跑一轮就好"而延长。

### 停止条件（满足任一即停，不要多跑）

1. 两轮 bet 都已到达终态；
2. 到达绝对 deadline；
3. 遇到禁止边界（旧主链在跑、需要写生产 DB、需要 GPU 训练）；
4. 连续两次真实依赖缺失导致无法测量。

---

## 五、运行编排与安全护栏

- 新增入口 `scripts/run_commitment_canary.py`（薄壳）：读 spec → 取所有权锁 →
  只读投影一次并落盘 → 跑两轮 → 写报告 → 释放锁；
- 支持 `SIGINT`/`SIGTERM` 优雅停止，停止后必须**没有遗留后台进程**；
- 所有产物写在 `<workspace>/state/commitments/<run_id>/...` 与
  `benchmark_runs/commitment_canary/<utc>/`，**不得**写进项目目录或旧主链目录；
- 并发 1：同一时刻只允许一个 bet owner；
- **先跑一遍 `--dry-run`**：只做"取锁 → 只读投影 → 建 bet → 冻结 → 停"，不执行领域动作，
  用来证明冻结与权限链正确；dry-run 通过后才允许真实执行。

---

## 六、真值要求

- 所有数字必须来自真实执行或真实证据文件的真实重算；**不得**手写、估计、或用占位值；
- 真实失败必须保留（failed / missing / invalid / blocked），并在报告里逐条解释；
- LLM 只能提出候选与理由；**选择由声明先验与守卫选择器完成，测量与裁决全部由确定性评测器与
  机器规则完成**；LLM 自评分不得进入结算；
- 记录 LLM 的 provider / model / usage / latency，并区分"本轮总调用"与"最终记录调用"；
- 不得为了让第一轮显得成功而放宽 `min_delta`、`threshold` 或 bootstrap 口径 ——
  冻结之后修改预期，本身就是本项目最该防的问题。

---

## 七、验收清单（必须交付）

1. 三项工程改动的代码 + 对应行为测试，`benchmark/commitment/` 全绿（不少于现有 109 项）；
2. 只读投影的一次真实落盘产物（含 db_path / mtime / counts）；
3. 所有权锁的互斥与 stale 接管证据；
4. 两轮 bet 的完整 append-only 产物：`bet.json`、`revisions/`、`events.jsonl`（哈希链完整）、
   `receipts/`、`measurements/`、`baseline/`、`settlement/`、`experience/`、`manifest.json`；
5. `manifest.json` 的 `verify_manifest()` 通过；
6. canary 报告：每轮的冻结预期、真实测量值、结算类别、`expectations_met` /
   `improvement_over_baseline` / `baseline_already_satisfied` / `supported_claim`、
   `publish_eligible` 与全部 `publish_blockers`；
7. 一个范围清楚的本地提交（只加内核/适配/脚本/测试/文档；不提交运行产物与缓存；
   被 ignore 的 `docs/`、`benchmark/` 用 `git add -f` 精确加入，**不改全局 .gitignore**）；
8. 更新 `docs/architecture/commitment_loop.md`（新增"真实项目 canary"一节）、新增一个 ADR、
   更新验收文档与当日人工评价记录。

---

## 八、最终报告格式

1. 三项改动各自的实现位置与测试名；
2. 固定现场：两 HEAD、进程数、生产 DB 精确计数与 mtime（应仍为 139/20/71/33 与
   `2026-09-18 23:46:09`，即**未被写入**）；
3. dry-run 的结果与它证明了什么；
4. 两轮 bet 的：问题、候选（含被舍弃项与理由）、冻结预期与失败条件、真实执行产物路径、
   真实测量值、结算类别与机器规则、发布阻塞；
5. bootstrap CI 的真实数值与它导致的结论；
6. LLM 调用次数（总尝试 / 最终记录）与 provider/model/usage/latency；
7. 提交 hash、`git show --stat` 摘要、未提交产物；
8. **明确区分四件事**：
   (a) 三项工程改动是否完成；
   (b) 两轮 canary 是否真实跑完；
   (c) 内核是否给出了**正确的**结论（包括正确地判不达标 / 无改善 / 不可发布）；
   (d) 真实项目的科学假设是否得到支持（大概率**没有**，要如实说）；
9. 还缺什么才能让它长期无人值守地跑这个项目。

---

## 九、收尾

完成上述改动、canary 运行、验收与提交后**停止**。不要自行扩大为长期运行、不要接入
`instance_native` 的自动续跑、不要处理积压 Job、不要进入世界模型/多 Partner/QQ/Web。

如果 canary 过程中发现内核本身有语义缺陷：**先修内核、补齐测试、重跑 canary**，
不要绕过内核去改结论。
