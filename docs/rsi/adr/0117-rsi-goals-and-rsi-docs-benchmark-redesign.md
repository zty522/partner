---
id: adr_0117_public
title: 0117 — RSI 目标制路线与 docs/benchmark RSI 化
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [adr, rsi, architecture]
schema_ref: ""
max_chars: 80000
---

# 0117 — RSI 目标制路线：自动进化运行时 · 使用档案 · 进化控制台 · Active Learning · docs/benchmark RSI 化

> 状态：decision（本地决策文档；docs/ 公开化方案见第 2 节）
> 日期：2026-12-10（第二版，合并“自主进化/交互/外部学习”需求）
> 原则（用户给定）：
> 1. **不按优先级，按目标**：每个目标有明确 DoD + 验收证据；一轮只做一个 G，做完再下一个；顺序只看依赖，不看重要性。
> 2. **学 DSH 的基础能力/质量/结构化/规范化，但方向是 RSI**：接口化继续加强；`docs/` 与 `benchmark/`
>    重新设计为“服务自进化”的资产，最终随 GitHub 发布并真实产生作用。
> 3. **RSI 的终局不是 lab 参数**：是**后台、独立、可交互**的自动进化——运行中发现问题/定期回顾，
>    等用户会话结束后才执行，不干扰正在运行的会话；有独立展示让用户看到“何时、改了什么”；
>    进化来自用户使用记录，也能触发外部学习（如 GitHub 有用代码）。

---

## 1. 北极星：RSI 闭环（本文件唯一评判标准）

```
用户使用（对话/任务/反馈/失败）
   ↓ 使用档案（唯一事实源 + 投影 + RSI 读取接口）
发现/回顾（定时或触发）→ 信号→候选（代码/编排/知识/能力）
   ↓ 隔离与门禁（benchmark + 安全/审批 + 证据）
后台进化执行（独立进程/后台队列，静默等待，不干扰用户会话）
   ↓ 晋升 / 回滚（生产应用 + 真实 outcome）
知识/习惯沉淀（docs/rsi/knowledge，可被下一轮读取）
   ↓ 回到“用户使用”
交互：用户随时看到进化在做什么、改了什么，并能暂停/触发/审批/给指令
```

每个目标都必须让这个闭环的至少一环**从“lab 参数/人工触发/不可见”变成“后台自动/可审计/可交互”**。

---

## 2. docs/ 重新设计：RSI 契约 + 使用档案说明 + 知识记忆，且可 GitHub 发布

### 2.1 目标结构

```
docs/                              # 公开、commit、可 GitHub 发布（G1 建立）
  README.md  catalog.yaml          # catalog 由 front matter 生成
  rsi/
    charter.md                     # RSI 定义、不变量、人工角色、晋升/回滚原则
    autonomy.md                    # 后台自主进化：触发/静默/不干扰/预算/失败策略
    usage.md                       # 使用档案与 RSI 读取接口（脱敏、保留期、信号）
    interfaces/
      kernel_ports.md              # kernel port 语义（代码生成）
      event_schema.md              # session/event 版本与迁移
      usage_read_api.md            # 对话/任务档案的只读接口（RSI 用）
      evolution_api.md             # 进化运行时 + 控制台 API（SSE/审批）
      component_protocol.md
      host_api.md
    evolution/
      candidate-lifecycle.md       # proposed/isolated/validated/promoted/rejected/retired
      gates.md                     # 证据/一致性/安全/benchmark/outcome 门禁
      lab-runbook.md               # 手动 lab 与后台 daemon 共用流程
      active-learning.md           # 外部学习（GitHub/论文/文档）来源、许可、隔离、产出
      outcome-schema.json
      knowledge.md                 # 知识条目 schema 与 publish 流程
    knowledge/                     # RSI 输出记忆（append-only，schema 校验，index.json）
    evidence/receipts.md           # job/artifact/sha256/benchmark/evolution-run 引用规范
    adr/                           # 仅公开安全 ADR（脱敏）
  reference/                       # 由代码生成：config/tool/cli catalog（最小版）
docs-local/                        # gitignore：current_status/handoff/sprint/审计/原始实验/用户数据引用
```

### 2.2 运作

- 生成：`tools/build_docs_catalog.py` 从 front matter 生成 catalog；`scripts/check_docs.py` 校验
  路径/tier/authority/链接/字数/公开目录敏感模式，进 CI。
- **RSI 读取**：context_selector 读公开 catalog + `rsi/knowledge/index.json`；
  usage 读取走 `usage_read_api`（脱敏投影，带 ReadReceipt）；autonomy/active-learning 文档由 evolution 提示注入。
- **RSI 写入（受控）**：`knowledge.publish` Event；知识候选经独立 critic + 门禁后落盘；
  `charter/autonomy/interfaces/adr` 冻结，人工维护。
- **发布**：`.gitignore` 从 `/docs/` 改为 `/docs-local/`；AGENTS/prepush 覆盖 docs；公开目录脱敏可 push。

---

## 3. benchmark/ 重新设计：RSI 评测与门禁（含进化效率与 Active Learning），可 GitHub 发布

```
benchmark/                          # 公开、commit、可发布（G1/G9）
  README.md  AGENTS.md              # 按能力路径组织、固定输入、CI 快速集
  tasks/
    tool_use/                       # 确定性工具使用
    deep_research/                   # 检索→综合→引用（期望引用/反证点）
    code_patch/                      # 补丁任务（reproducer/regression/score）
    evolution/                       # 候选质量：隔离、门禁、回滚场景
    active_learning/                 # 外部学习：fixture 仓库片段、许可/安全/提取质量
  runners/                          # run_task / run_suite / record_fixtures（录制不进 CI）
  rsi/
    scorecard.py                    # 通过率/回归率/提升/成本/时延/进化效率
    baselines.json                  # 人工审阅基线（env 不可覆盖）
    gates.py                        # 晋升/daemon 自动应用阈值
  support/                          # fixtures + receipt/report/scorecard schema
  local/                            # gitignore：大录制/真实运行/私有数据
```

运作：CI fast 集（无网络、≤60s）→ 候选/daemon 门禁 → 生产 outcome 用任务集 → report artifact；
Active Learning 任务集评估“外部学到的模式是否真的提升/是否引入回归”；进化任务集评估
“候选是否可隔离、门禁是否可靠、回滚是否有效”。

---

## 4. 新需求对应的机制设计

### 4.1 使用档案与 RSI 读取接口（“根据用户的使用来自进化”）

- **记录**：每条用户消息、agent 回复、Job、工具调用、反馈/纠正、任务结果都进 append-only 事件日志；
  对话层与 Job 层用同一 `conversation_id/job_id` 关联。
- **投影**：`usage` 投影（对话可读视图 + RSI 特征视图）；`docs/rsi/interfaces/usage_read_api.md` 定义只读接口：
  `recent_conversations(window)`、`conversation(job_id)`、`usage_signals(since_seq)`、`search_usage(query)`；
  全部带 ReadPlan/ReadReceipt、脱敏、保留期（默认 180 天，可配），越权/隐私字段不返回。
- **信号**：从使用中抽取（本地确定性规则 + 受控 LLM 辅助）：纠正（“不对/不是/应该是”）、重复提问、
  放弃/超时、任务失败、审批拒绝、回答后追问、延迟抱怨；写入 `usage_signals` 事件与候选 backlog。
- **不干扰**：读取在 daemon 静默期；信号写入不影响前台 Job 路径（异步投影）。

### 4.2 后台自主进化运行时（不干扰会话、等结束）

- **形态**：独立进程 `scripts/runtime/run_evolution_daemon.py` + `state/evolution/daemon/` 状态；
  单实例租约（单主），后台队列/后台 lane，**不占用前台 executor 并发**（或仅在空闲 slot 运行）。
- **触发**：定时（cron-like，例如每 30–60 分钟检查一次）+ 事件触发（失败率/纠正率/特定信号阈值）+ 用户手动“立即进化”。
- **静默门槛（quiescence）**：后台周期开始前检查：无 running/dispatched 用户 Job、无活跃前台对话、
  距最近用户活动 ≥ quiet_window（默认 5 分钟）；运行中若出现新用户活动，在**安全 checkpoint**
  （候选生成/隔离之间，不在 git apply 中途）暂停并让位，用户结束后恢复。
- **状态机**：`idle → observing → triaging → candidate → isolated → gated → (applied|rejected) → learned → idle`；
  每步事件写入 `evolution/run_started/step/run_finished`，可恢复（重启后继续或安全放弃）。
- **预算与安全**：单周期时间/模型调用/成本上限；只在静默期 apply；失败自动回滚；
  周期结束生成用户可见摘要（改了什么/证据/下一步）。
- **与 lab 关系**：lab 是“手动单次”；daemon 是“自动周期”，复用同一 candidate/gate/apply/knowledge 流程。

### 4.3 进化控制台（独立展示 + 互动）

- 入口：顶栏“进化”按钮（与“系统”并列）打开独立面板/页面；带未读徽标（有新进化/待审批时）。
- 内容：
  1. **状态**：daemon 运行/静默/暂停/下次计划时间；当前 step 与耗时；
  2. **时间线**：每次进化周期的 started/step/finished、触发原因（定时/信号/用户）、静默等待情况；
  3. **候选卡片**：diff、目标、隔离/benchmark 证据、风险、决定（promote/reject/inconclusive）；
  4. **已应用变更**：commit/diff、真实 outcome（benchmark score/业务 turn）、回滚按钮/记录；
  5. **知识**：本轮沉淀的 knowledge 条目（可点开、可搜索）；
  6. **互动**：暂停/恢复、立即进化、审批（approve/reject）、给 evolution 留指令（进 inbox）、
     对候选提意见（进入下一轮 triage）。
- API：`GET /api/evolution/status`、`/api/evolution/runs`、`/api/evolution/runs/{id}`（SSE 事件流）、
  `POST /api/evolution/{pause|resume|trigger|approve|reject|instruct}`；版本化契约见 `docs/rsi/interfaces/evolution_api.md`。
- 前端：`src/components/EvolutionPanel.tsx` + 路由/tab；Vitest 覆盖状态/候选/按钮；桌面端复用同一投影。

### 4.4 Active Learning（外部学习）

- **来源**：GitHub 代码搜索/仓库 README、官方文档、arXiv（首批：GitHub + 文档；arXiv 后续）。
- **管线**：触发（用户“学习 X 仓库/主题”、daemon 定时或信号驱动）→ 检索 → 许可检查（允许列表）→
  安全扫描（不执行不可信代码）→ 抽取（模式/实现/测试方法/接口契约）→ 知识卡候选
  （`docs/rsi/knowledge`）与代码候选假设（进 lab，隔离验证）→ 晋升门禁。
- **隔离**：外部内容进 `benchmark/local/external/` 或工作区隔离目录，绝不直接进生产；
  代码候选必须带 reproducer/regression，先 benchmark 后 apply。
- **记录**：每个外部来源的 `url/commit/license/sha256/提取理由` 写进 evolution run 证据与知识条目 front matter；
  失败/无用学习也记录（负知识）。
- **初始版（G13）**：读取 GitHub 搜索/单仓库 + 抽取 pattern + 产出知识条目候选（人工/门禁批准）；
  代码自动改写放到后续迭代。

---

## 5. 目标清单（依赖顺序，不代表重要性；一轮一个）

| 目标 | 名称 | 完成定义（DoD） | 验收证据 |
|---|---|---|---|
| **G1** | RSI 契约与 docs/benchmark 重构基线 | 公开 docs/、benchmark/ 树；catalog 生成器；check_docs + benchmark --fast 进 CI；gitignore/AGENTS/prepush 更新；公开目录可提交无敏感 | `scripts/ci.sh` 绿；公开 docs/benchmark 可 commit；catalog 生成一致；敏感扫描 0 |
| **G2** | 事实源 + 使用档案 + RSI 读取接口 | session 事件 schema/log/投影/迁移；对话+Job 统一档案；`usage_read_api` 只读接口（脱敏/保留期/ReadReceipt） | 旧日志可读且投影一致；10 条 turn 回放；RSI 读取测试；隐私字段不返回 |
| **G3** | 工具执行关卡与审批 | 8 阶段流水线（执行前日志→pre→guards→approval→execute→post→normalize→freeze）；approval provider；fail-closed | 顺序锁死测试；高危写拒绝可见；不可答=拒绝；结果冻结 |
| **G4** | 能力 seam 与接口化 | llm/fs/shell Protocol+默认 provider+契约测试；execute 不 import adapter；cap.* 事件 | 换 provider 不改 flow；架构 0 向上依赖；cap 事件不进模型历史 |
| **G5** | 回复质量流水线 | 检索 fan-out（≥8 候选/≥5 有效）；synthesize claims_table（每条≥2 源）；引用硬门禁；去模板；≤3min | 同题 e2e 目标；answer-quality 评测集通过 |
| **G6** | 声明式组合完整化 | profile/bundle；`dump_config` golden；`--patch` overlay；isolate 不阻断 boot | dump golden；profile 切换；patch 生效；isolate 测试 |
| **G7** | RSI 生产应用闭环 | benchmark 门禁下 apply；失败回滚；outcome 跑 benchmark 任务集；scorecard 写回 | apply→benchmark 通过→commit；回归→revert；apply.json 含 scorecard |
| **G8** | docs 作为 RSI 知识记忆 | `knowledge.publish` Event + schema/门禁；context_selector 读 knowledge index | 知识候选晋升入库；下一轮可检索；无人工直改路径 |
| **G9** | benchmark 作为 RSI 评测 | 三类任务集各 ≥3；scorecard/baselines/gates；promotion 接 benchmark id；report artifact | fast/full 运行；基线/提升/回归判决测试；报告可复现 |
| **G10** | 宿主接口化 | `host_api/v1` + Python SDK + OpenAPI/SSE + 版本化 | SDK e2e；网页与 SDK 同投影；OpenAPI 校验 |
| **G11** | 安全与可运维 | 凭据 ref、沙箱三档+ConfinedArgv、spill、compaction seam、telemetry、有界诊断；外部内容隔离 | 日志无 key；越权写拒绝；spill；启动失败归因 |
| **G12** | 使用信号与候选 backlog | `usage_signals` 投影 + 规则/受控 LLM 抽取（纠正/重复/失败/放弃/追问/延迟）；候选 backlog 与优先级排序（按证据强度而非人工） | 固定对话样本→信号断言；backlog 可查；不阻塞前台 |
| **G13** | Active Learning 外部学习（初版） | GitHub/文档来源、许可/安全、抽取→知识候选；证据含 url/commit/license/sha256；不直接改生产 | fixture 仓库学习 e2e；许可拒绝测试；知识候选入库（人工/门禁） |
| **G14** | 后台自主进化运行时 | 独立 daemon + 单主租约 + 静默门槛（等用户会话结束）+ 状态机/预算/暂停恢复 + 周期事件 | 用户 Job 运行时 daemon 不执行；结束后运行；新活动可 checkpoint 暂停；重启可恢复 |
| **G15** | 进化控制台（交互） | 独立面板：状态/时间线/候选/已应用变更/知识/动作（暂停/立即/审批/指令）；SSE 实时 | 前端 Vitest + e2e（触发→状态变化→审批）；桌面/web 共用投影 |
| **G16** | 发布与版本工程 | 版本/tag/CHANGELOG；docs/benchmark 上 GitHub；CI report artifact；关闭 0116 遗留矛盾 | tag/push 前 prepush；GitHub 可见可跑；CI 绿 |

依赖：G1 → G2 →（G3/G4 先做一条执行链）→ G5 → G6 → G7 → G8 → G9 → G10 → G11 → G12 → G13 → G14 → G15 → G16。
（G12/G13 的“信号/外部学习”可以在 G14 之前先手动触发，daemon 负责把它们自动化。）

### 与旧 G 编号的对应

- 旧 G1–G11 保留为新 G1–G11（内容不变，G2 合并“使用档案+RSI 读取接口”）；
- 新增 **G12 使用信号/backlog**、**G13 Active Learning 初版**、**G14 后台自主进化运行时**、**G15 进化控制台**；
- 旧 G12（发布）→ 新 **G16**。

---

## 6. 学 DSH 的映射（只学基础能力/质量/结构化/规范化）

| DSH 能力 | 目标 | 学什么 | 不学什么 |
|---|---|---|---|
| tool pipeline + approval | G3 | 关卡顺序/执行前日志/fail-closed/结果冻结 | 业务路由不进 pipeline |
| capability seams | G4 | Service Definition+Provider+Consumer；换 provider 换行为 | 一次改 7 个 seam；自造 Cordis |
| session log/projection/migration | G2 | 唯一事实源、投影 seam、相邻迁移 | 日志膨胀成第二数据库 |
| plugin composition | G6 | 装配可诊断（dump-config）、patch by id、isolate | HMR 默认开；运行参数进 profile |
| host API/SDK | G10 | 版本化协议、入口隔离、SSE | 硬套 typert |
| docs/benchmark 纪律 | G1/G8/G9 | 文档-代码一致性、生成目录、确定性 benchmark、报告 artifact | 照搬 30 万行生成目录/双语体系 |
| 凭据/沙箱/spill/诊断 | G11 | ref 不含值、fail-closed、输出有界、可归因 | 平台强依赖 |

---

## 7. 本轮之后的第一步

下一轮从 **G1** 开始（公开 docs/rsi 与 benchmark 骨架、catalog 生成、docs 校验、benchmark --fast 进 CI、
gitignore/AGENTS/prepush 调整）。G1 完成后按依赖继续 G2；**不做优先级排序**。

> docs/benchmark 的“可 GitHub 发布”从 G1 起成立（公开子集 commit、本地证据/用户数据放 docs-local/ 与 benchmark/local/）；
> 实际 push 仍遵守 AGENTS：仅当 owner 在当轮明确要求时执行。用户对话等隐私数据永不进入公开 docs/benchmark。
