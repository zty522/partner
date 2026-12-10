---
id: adr_0116_public
title: 0116 — DSH 可借鉴点、docs/benchmark 对比与回复差距
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [adr, rsi, architecture]
schema_ref: ""
max_chars: 80000
---

# 0116 — DSH 可借鉴点 · docs/benchmark 对比 · 同一问题的回复差距

> 状态：**closed / superseded** — ADR 0117 的 G1–G16 已实现并关闭本文件差距项（2026-12-10）。
> 日期：2026-12-10 · 作者：DSH/partner 编码会话
> 依据：GitHub `deepseek-ai/deepseek-harness`（master，本地安装 0.2.2-rc.5 的 `docs/` 同源）、
> 安装包源码、本轮 partner e2e（job_<redacted> / job_<redacted> 等），
> 以及你提供的 DSH 八条总结与两段同题回答原文。

---

## 0. 一句话结论

DSH 最值得抄的不是功能清单，而是三件事：**装配方式（profile→bundle→patch→HMR）、
事实来源（唯一 session 日志 + 投影 + 迁移）、关卡位置（tool pipeline/approval/sandbox）**。
partner 已经有组合根、任务图、执行器、事件流这些骨架；本轮又补了组合 patch 层、
生产应用、workflow 隔离、产物要点硬约束、前端测试与 1.2.0，但**距离 DSH 的
“装配可诊断 / 日志可迁移 / 关卡可注册”还差三块**，而回复质量的差距主要来自
**检索-综合-引用流水线**，不是模型本身。

---

## 1. 先盘：上一轮还有哪些没做好

| # | 项 | 现状 | 差在哪 |
|---|---|---|---|
| 1 | ⑦ presentation 拆分 | 包内 7 模块，`messages.py` 仍 854 行 | compose/critic/dedupe 仍同模块；`__init__` 全量 re-export 让任何子模块导入都加载全部模块 |
| 2 | ⑦ event_worker 拆分 | 101 行 + 7 个 mixin | mixin 共享 `self` 状态，不是真正解耦；`worker_checkpoint.py` 仍 656 行单函数 |
| 3 | ⑧ 声明式组合 | profile+patch+行+isolate+HMR 已有 | 没有 bundle 层（base/web/desktop）、没有 `--dump-config`、没有 `--patch` overlay CLI、没有依赖校验/preset；HMR 只是 mtime 轮询 |
| 4 | 生产应用 | promoted 可 git apply+commit，测试失败回滚 | opt-in；直接提交 main，只跑候选自带的 reproducer/regression（不是全量 CI）；无分支/评审；自动业务 outcome 是“一个通用 quick turn”，不是领域 KPI |
| 5 | 自动 outcome collector | 等 Job 终态→重启服务→真实 turn→写回执 | 会短暂停服；业务消息默认写死；只测“turn 完成/耗时/产物名”，不测答案质量 |
| 6 | workflow 隔离实跑 | 仓库快照内真实执行 agent/eval step | 仅 inline；无调度派发隔离；LLM 非确定性/成本；执行证据是“跑通”，不是业务质量 |
| 7 | deep 气泡硬约束 | 缺失要点追加“要点（来自本轮产物回读）” | 要点来自逐源 deep_read 笔记，不是跨源综合；中英混排（segment 1 ...）；与正文/报告不校验；触发条件是找到≥2 点 |
| 8 | event flow “JSON 单一真相” | 运行时只读 JSON，CI 加 drift gate | **矛盾**：drift gate 要求 builders==JSON，所以改 JSON 而不改 builders 会失败——builder 仍是作者源。应为“JSON 权威 + schema/语义校验”，builder 只做历史快照，不参与 CI 等值 |
| 9 | docs / 测试 / 版本 | catalog 更新、前端 4 个 Vitest、chat workflow e2e、v1.2.0 本地 tag | docs 只在本地（GitHub 没有）；无浏览器 E2E；无性能/回归 benchmark；tag/17 个提交未 push；approval 超时测试边界被放宽 |
| 10 | 宿主协议 | 只有网页内部 API | 无稳定 Host API/SDK/MCP/webhook/多端协议；桌面端一旦要接就是重写 |

---

## 2. DSH 仓库的 `docs/` 与 `benchmarks/` 是什么，和 partner 的区别

### 2.1 DSH `docs/`：**面向人类/贡献者的“产品文档系统”，且有机器校验**

从 GitHub master 的 `docs/` 目录与 `docs/AGENTS.md` 看，它不是“内部流水账”，而是：

- **分层文档**：根 `AGENTS.md`（常驻规则）→ `architecture.md`（组合/核心包/loop/seam 的有序地图）→
  `subsystems/`（每个子系统一页：类型定义、语义、生成的 Cordis API）→ 包 README（每包契约）；
- **决策记录在 Agent Notes**（`implemented/` 用现在时描述已交付现实），postmortem 只放事故故事；
- **教程/参考分离**：`cordis-primer/tutorial`、`cookbook`（带验证步骤的 how-to）、`upgrade-guide`、
  `user/`（产品向）、`testing.md`、`web-styling.md`、`ui-design-review-cases.md`、`ui-radius.md`、
  `defensive-patterns/`、`core-guidelines/`；
- **自动生成目录**：`config-catalog.md`（316 KB）、`tool-catalog.md`（121 KB）、`dependency-catalog.json`、
  `persistence-catalog/schema.json`、`cli-help.md`、`module-graph.md`——英文源由源码再生成并做新鲜度门禁，
  中文配对通过 i18n 流程更新；
- **文档也有 CI**：`verify-doc-budgets`（字数上限 + 5% 余量）、`verify-type-equiv`（文档里的 `ts` 片段
  与源码类型等价）、`verify-md-links`、`verify-sub-system-pages`、双语配对校验；
- **写作规则**：一段一条物理行、文档描述“当前事实”而不是历史（历史进 commit/Agent Note/postmortem）、
  不手写应由生成器产出的 catalog。

**对比 partner**：`docs/` 是 **本地知识库/证据库**（425 个文件：decisions 117、architecture 56、
operations 54、handoff 21、testing 46、sprints 40、audits 5…），核心是 `current_status.md` +
`catalog.yaml`（本轮 2026-12-10、220 条）+ ADR/交接/审计，**整目录 `.gitignore`**，GitHub 上看不到；
没有双语配对、没有生成式 catalog 校验、没有文档-代码等值门禁；`authority/tier` 只是读取约定，
不是 CI 约束。

### 2.2 DSH `benchmarks/`：**确定性性能回归门禁，不是模型评测**

`benchmarks/AGENTS.md` 与目录结构（11 个按“用户路径”命名的目录：`active-stream-reconnect`、
`agent-continuation`、`conversation-fold`、`historical-image`、`long-session-browser`、
`rightbar-drag-browser`、`session-corpus`、`session-open`、`terminal-io`、`tool-history-browser`、
`user-text`，加 `support/`）规定的要点：

- 归 **repo 级、跨包的用户路径性能门禁**；包内诊断用 `.perf.ts`，不混进 `test:bench`；
- host 用例 `*.bench.ts`，client 用例 `*.bench.client.ts`；worker/fixture/support 不带 bench 后缀；
- `test:bench` 先构建 workspace 库与 `benchmarks/.dsh-build/` worker，**计时在 plain Node worker 中跑**；
- 浏览器用例驱动“已构建的 client bundle + 共享 shipped-composition 脚手架”，两帧只证明渲染机会，
  不冒充硬件表现；每个样本用新浏览器/私有 scaffold world；
- 输入必须是**审阅过的固定常量合成**，禁止录制 session/用户材料/环境仓库/网络；
- 进程级 wall-clock + retained-memory 采样在**全新子进程/私有临时根**里做，必须 await exit、
  无论成败都清理；每个预算端点传给 `recordTimings`，整进程峰值 RSS 传给 `recordPeakMemory`；
- 机器 profile 单独维护（`support/machine-profiles.ts`），reference-machine 期望与共享 CI 时间尺度分开；
- 每次运行写 `.dsh-report/report.html`，CI 把两个 benchmark phase job 合成一个 `benchmark-report` artifact；
- 预算失败**整阶段重跑一次**；环境变量不能覆盖预算；报告要给出原始+聚合数据才能解释判决。

**对比 partner**：`benchmark/`（本地、gitignore）只有 1 个文件
`self_evolution_candidates/test_dod_summary_prefix.py`——它是**自进化 lab 的行为/回归证据**
（LLM 语境下的候选 reproducer），**不在 CI**，没有性能门禁、没有报告 artifact、没有机器基线。
partner 的 `scripts/ci.sh` 是 compileall + pytest + flow drift + architecture，没有 benchmark 阶段。

### 2.3 结论：两种“benchmark/docs”不是一类东西

| 维度 | DSH | partner |
|---|---|---|
| docs 目的 | 产品/开发/用户文档，机器校验，双语，生成目录 | 内部决策/状态/证据知识库，人读为主，本地 |
| docs 是否入库 | 入库，CI 校验 | gitignore，不入库 |
| benchmark 目的 | 确定性用户路径性能回归门禁 | 自进化候选的行为证据（LLM + pytest） |
| benchmark 是否 CI | 是（带预算/重跑/报告 artifact） | 否 |
| 对我们的启示 | 需要“文档-代码一致性 + 生成目录 + 预算”的最小版本；需要性能门禁（launch/p95/长会话） | 保留行为证据，但另建 `benchmarks/perf/` 做确定性门禁，二者分开 |

---

## 3. 八条 DSH 可借鉴点：逐项拆解与 partner 改法

> 每条格式：**DSH 是什么 → 怎么运作 → partner 现状 → 具体怎么抄（文件/接口）→ 坑 + 验收**。
> “已有”指本轮或之前已交付，避免重复建议。

### 3.1 插件/组合根：profile → bundle → patch → HMR

- **DSH 是什么**：具名 profile（web/headless/sdk/sdk-minimal/acp/desktop）列自己的 bundle；
  bundle 是 Cordis 配置项+挂载代码；patch 按 id 替换 config/插入条目；顺序是
  profile bundles → profile `cordis.patch.yml` → home patch → `--patch` overlay，preset 在
  `config.plugins` 内再套一层；HMR 由 YAML 控制；`--dump-config` 打出整棵树，任何条目都能被 patch。
- **怎么运作**：空条目列表上按序叠加；插件注册是副作用，卸载即撤销；没有特权内核。
- **partner 现状**：已有 `partner/boot/composer.py` 组合根 + 本轮 `partner/boot/composition/`
  （PluginRow、ordered patch layers、inject 拓扑、isolate、provides→kernel ports、health/describe、
  HMR mtime 重载、watcher），`composer.install()` 自动接入，无配置 no-op。**缺**：
  profile 注册表与 bundle 复用、`--dump-config`、`--patch` CLI overlay、preset、按依赖/需求校验；
  HMR 默认关（合理）。
- **具体怎么抄**：
  1. `partner/boot/composition/profiles.py`：`PROFILES = {"web": [...], "desktop": [...], "remote": [...]}`，
     每个 profile = `bundle ids + layers`；bundle = 命名的一组 PluginRow 模板（base/web-app/desktop-shell）。
  2. `partner/boot/composition/bundles.py`：`load_bundle(id)` 返回 rows；profile 解析顺序固定。
  3. `python -m partner.boot.dump_config [--profile web]`：输出 `{profile, bundles, rows, provides, ports, warnings}`
     的稳定 JSON（可 golden test）；`--patch file` 追加一层 overlay。
  4. `composer.install()` 从 `PARTNER_PROFILE`（默认 web）读 profile；无文件时保持现状 no-op。
  5. HMR 保持 opt-in（`PARTNER_COMPOSITION_WATCH=1`），只用于 provider 行。
- **坑**：id 必须稳定（port.key 或 `<bundle>.<row>`），否则 patch 一改就断；profile 只管“装什么”，
  executor 并发/端口/凭据仍归 workspace config；bundle 不要跨层 import（组合根仍是唯一知道两侧的地方）。
- **验收**：`dump_config` golden 测试；同一 profile 加 `--patch` 改一行 provider，端口解析结果变化；
  isolate 行失败不阻断 boot；HMR 只重启变化行。

### 3.2 会话日志纪律：唯一事实源 + 投影 + 迁移

- **DSH 是什么**：session 日志只追加（模型可见即已记录），`deriveMessages()` 投影模型历史；
  `assistant/message` 内嵌精确紧凑带时间 stream；`assistant/attempt` 保留失败 settlement 但不进模型历史；
  插件注册 `ProjectionDefinition`；格式 vN 只做相邻迁移，`stat/list` 选最高规范 generation，`open` 拒绝未来版本，
  已提交 generation 绝不改；迁移只在 `turn/start` 封住 restart 后补 `interrupted turn/end`；
  token-meter 记录已消费日志修订号。
- **怎么运作**：Event 是权威，JSON 只是查询投影；读取者显式传同一 handler，避免 UI/模型两套历史。
- **partner 现状**：每个 Job 有 `workspace 的 Job 事件日志`、`workspace 的 Job 元数据`、
  SQLite job repo 三处并存；字段靠约定，无 header/version/校验；web 直接扫 JSON 拼气泡
  （`job_views._delivery_text`），失败/成功事件混在一起。
- **具体怎么抄**：
  1. `partner/session/schema.py`：`SessionEvent`（`seq/ts/type/version/payload`）+ 每种事件
     dataclass；JSON Schema 放 `partner/spec/schemas/session_event.schema.json`，CI 校验写出的每条。
  2. `partner/session/log.py`：`SessionLogV1` 写 `events.v1.jsonl`，首行 header
     `{"version":1,"job_id",created_at}`；`append(event)` 单调 seq；`read()` 校验 header/version。
  3. `partner/projections/{history,bubble,task_board}.py`：纯函数投影，返回 dataclass/JSON；
     web API 只读投影，不再 in-line 拼文案；`_delivery_text` 逻辑收进 bubble projection 并有单测。
  4. `partner/session/migrations/v0_to_v1.py`：只做相邻迁移；旧 JSONL 可读；迁移前备份/新文件；
     冻结旧 fixture 在 `tests/fixtures/session_v0_*`，断言“旧可读、投影一致、旧文件不被改写”。
  5. 窗口策略：投影按 `seq` 分页/窗口（最近 N 事件 + 摘要），避免 O(全部历史)；记录 revision 供未来缓存。
- **坑**：partner 每 Job 事件量比 DSH 大（29 flow 节点 × 多事件），投影必须窗口化；迁移测试要冻结；
  不要把 projection 放进写路径（只读）；事件 schema 与 Event 目录要一起演进。
- **验收**：`open` 旧日志→投影与旧 web 文案一致；写新版本后旧文件 mtime/hash 不变；未来版本被拒绝；
  任一模型输入都能从日志重建（抽 10 条 turn 回放断言）。

### 3.3 三类事件 + capability seam

- **DSH 是什么**：session（持久事实）/ agent（实时协调）/ capability（策略挂点）；
  waterfall（`next()` 委托，可拦截/改写）vs serial（终态检查点）；seam = Service Definition +
  Provider + Consumer，换 fs/subprocess provider 会一起搬走 Bash/PTY/LSP。
- **怎么运作**：插件在 seam 上注册策略；新行为归属有映射表；能力事件不 import 循环。
- **partner 现状**：kernel ports（26 个，架构检查 0 向上依赖）+ `capabilities/` 有 fs/shell/llm 雏形；
  但事件只有业务 flow 事件，没有 `cap.*` 域；`execute` 链路仍直接 import adapter；
  tool pipeline 有 hooks 但没和 cap 事件统一。
- **具体怎么抄**：
  1. `partner/kernel/cap_events.py`：`waterfall(name, value, ctx)`/`serial(name, value)`；
     注册表按 `priority+stable id` 排序；越权 handler 只能 `next()`/`abort/replace`。
  2. 三个真实 seam 先行：`llm`（provider 从组合根注入，execute 不 import adapter）、
     `fs`（本地 vs 远程 workspace，同一接口）、`shell`（本地 vs 沙箱 argv）。
     每对写 Protocol + 默认 provider + 契约测试（同输入同输出）。
  3. 发事件：`cap.fs.write-intent`（写前）、`cap.shell.pre-execute`（执行前）、`cap.llm.request`（脱敏后）；
     策略=waterfall handler；审批=第 3.4 的 approval provider。
  4. 先从 `execute` 一条链验证“换 provider 不改 flow”，再推广。
- **坑**：不要一次改 7 个 seam；Python 没有 Cordis，简单有序 middleware 就够，别自造框架；
  cap 事件不能替代业务事件（两条轨道）；seq/priority 要稳定，否则不可复现。
- **验收**：execute 在 fs/shell 指向 fake 远程 provider 时行为一致（测试）；写拦截/审批 handler 可插拔；
  cap 事件不进模型历史。

### 3.4 工具执行流水线

- **DSH 是什么**：tool/call 先记日志 → pending card → pre-execute waterfall → 单调 guards →
  审批（不可答=拒绝）→ execute waterfall → 工具 execute → fs/write-intent 门 → 工具事件 →
  projectContent → post-execute waterfall → 归一化（isError）→ finalizeContent → tools/result 冻结权威结果 →
  批次 additionalContexts 注入 → UI 展示。PTC 子调用走同一流水线并带父 token。
- **怎么运作**：执行前先记日志；结果先 JSON 快照再观察；三道 waterfall 可转换；monotonic guards 不可重排。
- **partner 现状**：已有 `partner/tools/pipeline.py`（ToolPipeline、hooks、guards、approval=None 参数）、
  `PathGuard/ReadOnlyGuard`、`ToolDescriptor`（side_effects/requires_approval/timeout），
  chat_loop/agent_api 都走它；**缺**：执行前事件、guard 单调顺序的显式锁、结果 JSON 冻结/finalize、
  approval provider 实现、PTC 子调用统一。
- **具体怎么抄**：
  1. 在 pipeline 定义固定 8 阶段并测试顺序：
     `call_logged → pre_execute → monotonic_guards → approval → execute → post_execute → normalize → result_frozen`。
  2. `partner/tools/approval.py`：`ApprovalProvider` 协议 + `WebApproval`（走 `/api/approvals` 卡片）、
     `HeadlessDeny`、`AutoApproveReadOnly`；不可答一律拒绝；记录 approver+decision 事件。
  3. 结果归一：`json` 快照 + `is_error` + `finalize(content)` 只允许改 content；写 `tools/result` 事件。
  4. 写门：`cap.fs.write-intent` 拦截高危写/删；把命令展示给 UI。
  5. 与 flow 解耦：pipeline 不做路由/计划；业务判断留在 flow。
- **坑**：不要在流水线里做业务判断；hook 排序键稳定；错误要结构化（哪道关卡拒绝），否则 UI 只能显示 traceback；
  approval 不可答必须 fail-closed。
- **验收**：一个“顺序锁死”测试（mock 记录 hook 调用顺序）；一次高危写被拒绝并可见原因；
  JSON 不可序列化工具结果被归一为 isError；审批超时=拒绝。

### 3.5 编排原语：agent-loop / subagent / agent-team / goal / schedule / workflow / jobs

- **DSH 是什么**：step=一次模型请求+其工具；turn=0..N step；输入统一 inbox（nextTurn/nextStep），
  steering 经 pre-step；失败装“缺失工具结果”；subagent 是命名 provider 注册表；agent-team 有任务策略+
  共享 DAG+控制工具；goal 持久 id/生命周期/Round 归属；schedule Host 拥有提醒，到点走普通对话；
  todo 事件所有权；workflow Start/Meta/Run/Result/Error；jobs 品牌化 id+producer 约定+ctx.jobs；
  plan-mode 只记日志状态；permission-presets 三档。
- **怎么运作**：所有原语都是“生成 Job/事件”，不各自跑执行逻辑；恢复靠持久状态+事件。
- **partner 现状**：TaskGraph/TaskScheduler/JobTaskBridge/spawn_subagent/team task board/eval ledger/
  workflow（含工具入口）已有；**缺** goal 与 job 绑定、schedule、inbox（注入/续跑/取消统一）、
  plan-mode、permission presets。
- **具体怎么抄**：
  1. `partner/kernel/goals.py` + `state/goals/<id>.json`：goal 生命周期事件、`Round` 字段写进 Job/Task
     metadata；goal 只生成 Job，不跑执行。
  2. `partner/kernel/schedules.py`：提醒表 + 到点 `JobRepository.create`，投递走普通 turn；
     active/finished 两视图；持久转换事件。
  3. inbox：executor 领取时读 `inbox` 事件（steer/cancel/continue），在 checkpoint 边界应用；
     取消/续跑有事件与终态。
  4. plan-mode：`intent_contract.plan_mode=true` 时写操作走 proposal-only policy；`exit_plan_mode` 审批；
     日志留 `plan/mode` 事件。
  5. presets：`read-only/sandboxed/full` 映射到 3.8 的 sandbox 策略 + approval 默认。
- **坑**：goal/schedule 最容易变成“第二个任务系统”；原则：**都生成 Job**；plan-mode 是策略不是新 flow；
  inbox 合并语义要幂等。
- **验收**：重启后 pending/续跑不丢；goal→N Job 的 Round 可查；schedule 到点产出 Job；
  plan-mode 下写操作被拒绝且可审批退出。

### 3.6 UI 组合层：slots / client-modules / projection / deliverables

- **DSH 是什么**：client-modules 插件表（dsh.client/WebBootGraph/bundle 路由/index 挂接）；
  slots 类型化组合（所有权/cardinality/scope/props）；session-projection 纯函数；
  conversation 目标无关组装；deliverables=PresentedFile+git 快照 diff；client-resources dsh-resource 协议；
  right sidebar tab/pane slot。
- **怎么运作**：UI 是插件的组合；同一投影喂不同端；新增面板=注册 slot，不改主界面。
- **partner 现状**：单页写死（聊天/轨迹/产物），Vite 静态；无 slot/插件表/投影快照/增量；
  本轮加了 3 个组件测试（AppTopBar/WorkBubble/SystemPanel）与产物裁剪。
- **具体怎么抄**：
  1. 先做 3.2 的 bubble/task 投影，前端只吃“快照+增量”，不再扫 JSON 拼。
  2. `src/lib/slots.tsx`：注册表 `{name, scope, cardinality, component}`，先内部用；
     slot 清单：`header / chat-list / trace / artifact-list / sidebar / composer / modal`。
  3. deliverables：`PresentedFile`（path/size/hash/preview kind）+ workspace diff 摘要（git snapshot），
     气泡与桌面共用同一模型；现有 artifact 过滤规则进后端投影。
  4. 桌面内容（审批卡片/托盘/更新）只注册到 desktop profile 的 slot，不进 web bundle。
- **坑**：不要先做第三方插件协议；props 必须类型/校验；slot 所有权冲突（两个都声明 single）要报错；
  投影快照必须与事件 seq 对齐。
- **验收**：删除/新增一个 slot 不改主页面代码；同一会话在 web 与 desktop 渲染结果一致；
  deliverables 有 hash 可校验。

### 3.7 连接面：api-gateway / remotes / ACP·SDK / webhook / MCP

- **DSH 是什么**：Host Gateway 与 Client API 边界（typert 描述符，双侧校验）；remotes=SSH+本地隧道+
  认证代理（远程 dock 嵌入完整 web）；ACP/SDK=程序入口 profile（JSON-RPC 稳定协议，Python/TS SDK 同源）；
  webhook=可信外部事件创建会话、不等待；MCP 客户端+服务端；web-server 路由匹配/回退/index 挂接。
- **怎么运作**：协议入口按 profile 隔离；“一个后端、多种前端”靠描述符与版本化 API，不靠页面内部路由。
- **partner 现状**：只有 `/api/turn`、`/api/submit`、`/api/tasks` 等页面内部 API；无版本前缀/SSE/SDK/MCP；
  远程模式靠 SSH 隧道手工（这正是你现在浏览器 127.0.0.1 拒绝连接的根因之一）。
- **具体怎么抄**：
  1. `partner/host_api/v1/`：收敛 `POST /v1/turns`、`GET /v1/jobs/{id}`、`GET /v1/events?since=`
     （SSE）、`POST /v1/jobs/{id}/cancel`、`GET /v1/tasks`；Pydantic 模型 + OpenAPI 生成客户端。
  2. 鉴权：桌面 token（Header）与 web cookie 双轨；SSE 事件按 seq；错误结构化。
  3. 远程：沿用现有 SSH 隧道 + token URL，把“隧道管理”做成 `dsh-remote` 式小工具（本地代理+健康检查）。
  4. `partner/sdk/client.py`：`create_turn/watch/events/cancel/tasks` 四方法 + 超时/重连。
  5. MCP 先做 client（`partner/tools/mcp.py`）；webhook 只做“可信来源→创建 Job”，不等待结果。
- **坑**：协议必须版本化，与页面内部 API 分离；不要硬套 typert，Pydantic+OpenAPI 等价；
  SSE 要断线重连（since=seq）；token 不能进 URL 日志。
- **验收**：Python SDK 完成一次 turn+事件流；网页与 SDK 看到同一投影；远程模式一条命令起隧道；
  webhook 创建 Job 有幂等键。

### 3.8 工程细节：凭据 / 沙箱 / spill / compaction / telemetry / 诊断 / 测试

| 项 | DSH 做法 | partner 现状 | 改法（文件/接口） | 坑/验收 |
|---|---|---|---|---|
| 凭据 | `CredentialRef` 绝不含值；按操作解析；UI 只见 info；env/config/keyring | key 明文在 `workspace/config/api.json` | `partner/llm/credentials.py`：config 存 ref，`resolve(ref)` 在 seam 内；事件/日志脱敏；UI 不返回 | 迁移测试；日志扫描断言无 key |
| 沙箱 | 每会话策略+进程约束 seam（文件效果模式/执行策略/ConfinedArgv/fail-closed） | 单档 danger-full-access | `partner/kernel/sandbox.py`：`read_only/sandboxed/full` + `ConfinedArgv(argv)`；Windows 用 Job Object/受限 token；默认最严 | 越权写测试；失败关闭 |
| spill | 大输出 `SpillRef`/`SpillLocator` 落盘，不塞上下文 | 简单截断 | `partner/tools/spill.py`：超阈值写 workspace/spill/<id>，结果只拿引用；spill 生命周期清理 | 上下文大小断言；引用可回读 |
| compaction | `compaction/*` 事件 + engine seam；只前进一代 | summary 机制不统一 | `partner/presentation/compaction.py` 升级现有 reflect/summary；压缩前后事件；测试“只前进一代” | 不进模型历史；可回放 |
| telemetry | session-telemetry 脱敏 + OTLP + product-telemetry 三类 | 无 | `partner/telemetry/`：本地 JSONL（脱敏在出口）+ 可选 OTLP；产品分析独立命名 | 不进主日志；采样可关 |
| 诊断 | `formatFatalDiagnostic` 有界（64KB/8KB）+ composition 归因 + crashReporter + 有界 IPC | 启动失败只有 traceback | `partner/boot/diagnostics.py`：按“配置树/composition/缺服务”归因，输出有界；桌面壳 crash reporter | 日志大小上限；归因可测试 |
| 测试纪律 | verify-type-equiv/双语配对/契约冻结/性能门禁 | pytest+ci.sh+frozen contracts+架构 baseline；无性能门禁、docs 校验 | 扩 frozen 到事件 schema/迁移/Host API；新增 `benchmarks/perf/`（确定性输入、p95/launch/长会话、report artifact、失败重跑一次） | 预算不得被 env 覆盖；报告原始+聚合 |
| docs | 分层+生成目录+预算+类型等价+双语 | 本地知识库，无校验 | 最小版：`docs/catalog.yaml` 已有；加 `scripts/check_docs.py`（catalog 路径存在、tier/authority 合法、链接有效、字数上限）；生成 `docs/reference/config_catalog.md`/`tool_catalog.md` | 不入库的目录无法 CI，需在本地 hook 或 pre-push 跑 |

---

## 4. partner 与 DSH 对同一问题的回答差距

**同题**：检索并综述 2026 年 RSI（递归自我改进）在 coding agent 上的代表性工作与风险控制做法，给出 3 条要点。

### 4.1 并排事实

| 维度 | partner（job_<redacted>） | DSH 回复 |
|---|---|---|
| 时延 | **10 分 09 秒**，29 events | **43 秒** |
| 产出 | 1 篇 review.md + 执行结果/调研结论/evidence_extract（后两者是运行文档） | 1 条结构化长回答（内嵌链接），无临时运行文档 |
| 来源 | 实际纳入核验 2 篇；deep_read 1 篇 139k 字符、覆盖 0.5、1 个 segment | 至少 8 篇具名工作（DGM、HyperAgents/DGM-H、meta^n、VALVE、OASIS、3 篇审计）+ 博客/综述链接 |
| 引用 | 正文无链接；“要点回读”里是 `segment 1: ...` 英文括号 | 每条要点带原文链接；数字标注来自哪篇 benchmark，并声明不可横向比较 |
| 结构 | 单段+“阶段总结”+“要点（产物回读）”模板 | 检索说明 → 要点一/二/三（每点分小标题+bullet+“含义”）→ 压成一句话 → 下一步选项 |
| 反证/审计 | 无；把单篇 SWE-Trail 的笔记扩成“三条代表性做法” | 专门用“要点二”呈现 3 篇审计的**证伪**证据（held-out/compute-matched/placebo），这是 2026 年最重要的结论 |
| 自我指涉 | “上一轮因为执行超时…”“本轮裁决与执行说明存在差异” | 无；只对来源与结论不确定性作说明 |
| 内部泄漏 | 出现“阶段总结/适用范围/settlement_class”等内部词 | 无内部流程词 |
| 结论强度 | “下面代表性综述，不是全量普查”有保留，但三条其实是单源推论 | 明确区分“2026 年工程化进展”与“收益被高估”的张力，给出一句话结论与可行动的下一步 |

### 4.2 差距清单

1. **检索深度**：partner 2 篇（1 篇深读一半）vs DSH 多篇；partner 的 `source_retrieve` 命中率/相关性筛选弱，
   跑题来源被保留过又剔除，浪费轮次。
2. **综合缺失**：partner 的“三条”来自单篇 `deep_read.transferable` 笔记的机械展开；
   没有“跨来源主张-证据表 → 聚类 → 冲突/反证 → 结论”的综合步骤。
3. **引用纪律**：partner 正文无 URL/论文名/年份，数字（64 次/192 次评审）无出处；
   DSH 每个数字绑定来源并说明可比性。
4. **反证意识**：partner 只总结“代表性做法”，漏掉审计/证伪这一 2026 年最重要的一类工作；
   DSH 把它作为第二条要点。
5. **消息流水线污染**：partner 把运行说明/阶段总结/裁决差异写进用户气泡；DSH 只给结果与过程说明。
6. **模板化**：partner 受 DoD/字数/“一句话总结”模板约束，产生“要点（来自本轮产物回读）”这种机械段落；
   DSH 按内容分段，长度服从信息量。
7. **流程开销**：partner 29 events/10 分钟（含上一轮重试与多轮 critic），DSH 单 loop 43 秒；
   partner 每轮都跑 compose/critic/factcheck/dedupe，研究型任务本可更短。
8. **产物噪音**：partner 把运行文档当交付产物列出（本轮已过滤部分，但 review 之外仍可能混入）；
   DSH 只给回答，不列临时文件。
9. **没有回复质量评测**：partner 没有“同一问题 vs 参考答案”的回归集；DSH 有 benchmark discipline
   （虽然它是性能门禁，但同样体现“可度量”思想）。

### 4.3 根因（对应到 partner 代码）

- `source_retrieve` 的 query fan-out 少、relevance 阈值/重排弱 → 只有 2 篇有效；
- deep_read 只读 1 segment（0.5 coverage）→ 结论只来自一篇的笔记；
- flow 里没有独立的 `synthesize` 节点，`report_draft`/`compose` 直接吃单源笔记；
- `message_critic`/`delivery` 的 DoD 模板 + 字数上限 + “一句话总结”规则 → 机械收束；
- `turn.py` 气泡直接拼运行文档与 stage 总结 → 内部词泄漏（本轮修了产物过滤，尚未修文案模板）；
- 29 节点串行 + 重试/超时 → 10 分钟；研究任务不需要完整 project_iteration 链路。

### 4.4 具体改法（按收益排序）

1. **检索升级**（`partner/events/research/source_retrieve.py` 或 deep flow 节点）：
   - query 扩到 6–10 条（主题词 × 方法词 × 审计词），并行 fetch，至少 8–12 个候选源；
   - 每源抽取 `title/year/url/claims[]`，按 claim 去重；记录 `coverage=read_chars/total_chars`；
   - 目标：≥5 个有效源、≥3 个独立来源支撑每条结论。
2. **新增综合节点**（新 Event handler，例如 `research.synthesize`）：
   - 输入：sources + claims；输出：`claims_table`（claim, support[], contradict[], confidence）；
   - 规则：每条结论必须 ≥2 源支持；冲突必须显式列出；审计/反证类来源单独标记；
   - 产物：`citations.json` + `synthesis.md`（内部），用户气泡只吃投影。
3. **引用硬门禁**（`critic_guard`/delivery）：
   - 每个数字/年份/论文名必须带 `[来源](https://example.org)` 或明确“未核验”；
   - 无引用的事实陈述 → 降级/删除；输出“检索说明+要点+含义”三段式；
   - 禁止内部词（阶段总结/裁决/settlement/flow）进气泡：已有 sanitizer，加回归断言。
4. **模板松绑**（`presentation/messages.py`）：研究型消息不套“一句话总结/阶段总结”；长度按信息量，
   保留 1 句总览即可；critic 对“模板句”扣分。
5. **时延**：研究型 flow 并行化 source_retrieve/deep_read；跳过与任务无关的 inspect/report 节点；
   critic 只跑一轮；目标 ≤3 分钟（DSH 43 秒，但不必完全对齐）。
6. **评测**：建立 `benchmarks/answer_quality/`：固定 10 个研究问题 + 期望引用集合/必须包含的
   反证点；用确定性规则评分（引用数、来源数、禁止内部词、时延），进 CI 快跑；人工抽检。
7. **产物清理**：气泡只留 `review.md`（+可选 citations）；运行文档/证据全进 trace/系统面板。

**验收**：同题重跑 ≤3 分钟；≥5 个来源、每条要点 ≥2 来源、至少 1 条审计/反证；正文含链接；
无内部流程词；气泡产物 ≤2 个且均为交付物。

---

> 注：本文件的优先级表已被 `0117-rsi-goals-and-rsi-docs-benchmark-redesign.md` 的“目标制”计划取代；
> 0117 以“目标 + 完成定义 + 验收证据”组织，不再按优先级排序。

## 5. 优先级与落地顺序（建议）

| 优先级 | 事项 | 理由 | 工作量估计 |
|---|---|---|---|
| P0 | 回复质量流水线（检索→synthesize→引用门禁→模板松绑） + 质量评测集 | 用户直接感知，差距最大 | 3–5 天 |
| P0 | 修正 event flow “单一真相”矛盾：JSON 权威 + schema/语义校验，builder 退出 CI 等值；或明确 builder 仍作者源并撤回说法 | 当前文档/CI 自相矛盾 | 0.5 天 |
| P1 | session 投影 + 事件 schema/迁移（3.2） | 所有端读取历史的基础 | 3–4 天 |
| P1 | tool pipeline 关卡 + approval（3.4） | 桌面/远程必须审批高危动作 | 2–3 天 |
| P1 | `dump_config` + profile/bundle（3.1 剩余） | 装配可诊断，多端组合 | 2 天 |
| P2 | capability seams（3.3，先 llm/fs/shell） | 远程/沙箱/换模型 | 3–4 天 |
| P2 | goal/schedule/inbox/plan-mode（3.5） | 恢复性与“接着做” | 3–5 天 |
| P2 | UI slots + deliverables（3.6） | 桌面/多端 | 3 天 |
| P3 | Host API/SDK/远程 dock 工具（3.7） | 外部集成 | 3–5 天 |
| P3 | 凭据 ref/沙箱三档/spill/telemetry/诊断（3.8） | 产品化安全 | 4–6 天 |
| P3 | DSH 式 perf benchmarks + docs 校验 | 长期工程质量 | 2–3 天 |

---

## 6. 我可以立刻做的三件事（等你选）

1. 把 4.4 的回复质量流水线落成第一版（改 source_retrieve/synthesize/引用门禁 + 评测集）；
2. 修正 event flow 单一真相的 CI 矛盾（JSON schema 校验 + builder 退出 drift gate）；
3. 做 `dump_config` + profile/bundle（组合根可诊断）作为桌面/多端第一步。

> 附：本文件的 docs catalog 登记见 `docs/catalog.yaml`（id `adr_0116_dsh_borrowables`）。

## 结项：0116 差距项关闭（2026-12-10）

| 0116 差距 | 关闭方式 |
|---|---|
| ⑧ 声明式组合缺 bundle/dump-config/patch CLI | G6 profiles/bundles/markers、`python -m partner.boot.dump_config`、`--patch` overlay、isolate-safe boot |
| 生产应用/outcome 只有候选测试与通用 turn | G7 benchmark preflight+candidate 门禁、失败自动 revert、benchmark scorecard 写回 apply 回执 |
| deep 气泡要点来自逐源笔记、无跨源综合/引用 | G5 claims table + 引用/模板门禁（与 flow 无关，任何 flow 无特例） |
| event flow “JSON 单一真相”与 builder drift gate 矛盾 | G1 改为 JSON 权威 + schema/语义校验，builder 只做历史快照（CI drift check 针对 JSON 快照） |
| 宿主协议只有网页内部 API | G10 token 鉴权 Host API + SDK |
| docs/benchmark 只在本地、无 CI artifact | G1/G9 公开 docs/rsi 与 benchmark、生成目录/校验、G16 CI workflow 上传 benchmark artifact |
| 无使用信号/候选 backlog/后台自主进化/控制台 | G12/G13/G14/G15 |
