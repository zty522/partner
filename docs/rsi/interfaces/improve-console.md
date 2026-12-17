---
id: rsi_interface_improve_console
title: 改进台（/improve）：检查项、改进项、事件协议与体检契约（v2）
tier: L2
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, interfaces, review, checks, items, events, v2]
schema_ref: ""
max_chars: 40000
---

# 改进台（/improve）— 协议自进化 v2 接口契约

`/improve` 合并原「评审页」与「自进化页」：主视图是**待办队列**（现在要你做什么），
下方按 **改进项 / 检查项 / 实验（实验性 RSI/证据门，次级入口）** 切换；`/system` 为系统页（协议/检查项/审计/服务/
架构/组件/契约/运行时/团队/任务图）；旧 `/review` 链接仍可达（评审 API 全部保留）。证据门裁判由独立的外部
适配器承担（不 import partner）；本版该适配器槽位空置，verdict 为 `inconclusive`。

## 0. 统一壳与导航（v3，2026-12-16 重新设计）

桌面端与浏览器共用一个 **DSH 式固定壳**（React SPA；`/`、`/todo`、`/improve*`、`/system` 返回同一 `index.html`）：

- **固定顶栏（44px）**：左 = 品牌 favicon + `Partner`（无页名副标题、无协议 chip、无顶部 nav、无新对话）；
  右 = 颜色 + 字体 +（`window.__PARTNER_APP__` 时）— □ ✕ 窗口控制（拖动/双击最大化仅在 app 模式）。
- **固定左栏**（不随视图重建、滚动位置保持），严格顺序：
  1. `＋ 新对话`（整行）→ 切到对话并开新会话；
  2. `待办 (n)` → 「现在要你做什么」：一页行动队列（rubric / 检查项提案 / 待确认改进项 / 成对偏好 / 规则补丁；每卡操作后按钮处理中 →
     成功/失败提示 → 卡片与计数即时更新）；
  3. `改进` → 页内 3 个标签：**改进项 / 检查项 / 实验**（实验为 RSI/证据门次级入口；不再有 6 个并列项、不再有类型筛选 chips、无第二个侧栏）；
  4. `对话记录 (n)` + 会话列表（标题/时间/运行中/重命名/加载更多；点击切对话并打开；当前高亮）；
  5. 底部 `系统` + 状态行（后端在线 · CPU-3 · 服务器）。
- **主区只切换右侧**：对话（Chat 始终挂载，非当前视图 `display:none`，状态/滚动保留）；待办与改进共用一个 embed iframe；
  系统独立 embed iframe；不整页刷新、无白屏。URL 同步：`/`（对话）、`/todo`（待办）、`/improve`（改进·改进项）、
  `/improve/items|checks|evolution`、`/system`；刷新/直达恢复，前进后退可用（`pushState` + `popstate`）。
  旧地址映射：`/improve/todo` → `/todo`；`/improve/experiments`、`/improve/history` → `/improve/evolution`；`/review`→302 `/improve`；
  `/review/legacy` 保留 200；`/review/round_*` 等 302 保持。
- **改进/系统主区 = 同源 iframe embed**：`GET /embed/improve?embed=1&view=<todo|items|checks|evolution>`、`GET /embed/system?embed=1`；
  旧静态页在 `embed=1` 时 `html.embed` 隐藏自身 `.titlebar`/`.sidebar`/`.window`，主区填满。壳 → iframe
  `postMessage({type:"partner-shell", action:"view", view})`（切视图不重载）；iframe → 壳
  `postMessage({type:"partner-improve", event:"state", view, counts:{todo,items,checks,experiments,history,evolution}})` 更新侧栏/标签计数。
  壳把 `--accent*` 变量与字号（`zoom = font-size/16`）同步进 iframe。
- **自进化（重点）**：状态区（空闲 / 运行中 / 排队中；运行中显示发起时间、已用时、正在做什么（阶段）、步骤 k/N、步骤列表，每 2.5s 轮询）→
  发要求（提交中… → 成功后立即在状态区出现运行/排队条目并持续轮询；失败提示）→ 历史卡片（可展开：要求原文 + 运行步骤/事件 +
  结果 summary/outcome/是否 `production_effective`/改动文件 + 技术细节/作业 id）→ 「对照实验」段（并入自进化，不再单独成页：
  0 条时说明门槛；点「跑一次」→ 提交中… → 实验运行中… → verdict/结果）→ 底部折叠「技术记录 (n)」（审计事件人话摘要：
  时间/中文事件名/一句话；点开才看 payload JSON）。时间统一本地 `Asia/Shanghai`（`今天 HH:mm` / `MM-DD HH:mm`，hover 给完整时间），
  不显示 epoch/UTC 裸串。
- **后端数据**：`GET /api/improve/evolution/runs?limit=12`（轻量只读；从自进化 job 的 `state/run_logs/<job_id>/events.jsonl` 提取步骤、
  当前步骤、进度 k/N、阶段、结果/落地/文件，并合并队列/历史）；不改 `/api/improve/board` 体积与 `/api/evolution` 语义；
  发要求/批准/标注/跑一次等复用既有写 API。
- **检查项**：卡片保留 名称/状态/定义/检测规则/试标进度/关联改进项/讨论；批准/不批准/退役按钮点击即 `disabled` + 文案
  （批准中…/不批准中…/退役中…）→ 成功/失败 toast/行内 → 卡片状态与计数即时更新。
- **规则目录**：`<workspace>/rules/` 首次使用时从仓库 `rules/` 复制（含用户已批准的检查项/规则）；之后用户批准/撤销等写操作只写
  workspace 副本，**不再把 git checkout 弄脏**；仓库 `rules/` 作为分发基线与回退（`PARTNER_RULES_DIR` 仍可覆盖）。
- **测试**：`src/test/Shell.test.tsx`（左栏顺序、待办/改进/3 标签、共享 iframe 不重载、URL/直达/popstate、会话操作、计数、抽屉）；
  `src/test/AppTopBar.test.tsx`；`tests/test_improve_api_v2.py`（SPA 路由同壳、embed 资源与 v3 token）；`tests/test_rules_workspace.py`
  （workspace rules 种子与写隔离）；`tests/test_evolution_runs_api.py`（runs 接口与步骤/进度）。
- 证据：`docs-local/evidence/20261216-unified-shell-v3/`。


## 0.1 PartnerApp 窗口外壳 / 标题栏窗口控制（2026-12-16）

桌面端由 WinForms + WebView2 的原生窗口外壳 `PartnerApp.exe` 承载（本地 `partner-win`，无浏览器标题栏/框），
加载 `http://127.0.0.1:8765/...`；窗口标题跟随 `document.title`，宿主在文档创建时注入
`window.__PARTNER_APP__ = true`（并提供 `window.chrome.webview.postMessage`）。统一壳下窗口控制仍在固定顶栏最右端，
三视图共用同一顶栏，因此最小化/最大化/关闭/拖动在对话、改进、系统全部可用。

- 启用条件：`window.__PARTNER_APP__ === true` 且 `window.chrome.webview.postMessage` 为函数。
- 顶栏最右端（主题/字号之后）显示 `class="win-controls"`：`data-win="minimize"`（—，aria-label 最小化）、
  `data-win="maximize"`（□，最大化/还原，aria-label 最大化）、`data-win="close"`（✕，aria-label 关闭）；
  每钮 46px×44px，hover 浅灰、关闭 hover `#e81123` 白字；app 模式顶栏 `padding-right` 归零。
- 点击按钮 / 顶栏空白处（排除 `a, button, input, select, textarea, .win-controls`）：`mousedown` → `drag`，
  `dblclick` → `maximize`；消息为 `window.chrome.webview.postMessage(JSON.stringify({type:"partner-window",
  action:"minimize"|"maximize"|"close"|"drag"}))`；宿主执行最小化/最大化切换/关闭/拖动。
- 普通浏览器标签页：不显示窗口控制、不注册拖动/双击（`AppTopBar` 仅 app 模式渲染 controls），行为不变。

## 0.2 改进页第三轮（2026-12-17）：去版本号 / 判定标准并入检查项 / 讨论上下文 / 样例 / 折叠详情 / 常显讨论 / 无确认框

用户 2026-12-17 的 7 点要求与落地：

1. **界面不显示「协议 vN」**：`/improve`、`/system`、`/review/legacy` 删除 titlebar 协议 chip、侧栏「协议版本/太简略 rubric」行、
   待办摘要「协议 vN ·」、历史 proto-card 版本大字与「协议版本 +1」类文案；用户可见文案统一改叫「规则 / 判定标准 / 已生效规则」。
   后端 `protocol_version`、`/api/improve/system` 字段、ledger/audit 原样保留；审计历史行改用中文人话摘要（如「规则已生效」），
   不再把版本号当主文案。
2. **判定标准并入 `too_brief_reply` 检查项**：`rubric_too_brief.md` 不再有独立 `rubric` 卡片/待办区块/侧栏行；在 `checks` 视图中
   作为「回复太简略 · 判定标准」子块渲染在 `too_brief_reply` 检查项卡内；待办视图只在未批准时显示「待批准判定标准」区块
   （批准后只在检查项卡内显示已生效）。批准/不批准/撤销仍走 `/api/review/rubric/{approve,reject}`，写 ledger/audit 语义不变；
   讨论线程 key 仍为 `rubric`，`share/review/discussions/rubric.jsonl` 两条历史原样保留并显示在判定标准子块下。
   `views.rubric` 字段为兼容保留（页面不再独立渲染）。
3. **讨论自动回复上下文**：`review_discuss.generate_reply` 现在把 `load_thread()` 的全部/最近历史（按时间序，user/assistant）作为多轮
   `messages`，**最新 user 消息必须原样作为最后一条**；条目原文/状态/效果/元信息/背景/REPORT 摘录放入 system 消息（有界）；
   历史过长时保留最近 `HISTORY_MAX_MESSAGES=16` 条并截断单条 `HISTORY_MESSAGE_MAX_CHARS=2500`，最新 user 最多 4000 字不变。
   Prompt 要求：先直接回答用户最新问题/具体场景（如「1+1」例子），延续上文、不整篇复述评审、引用具体条款/数据、不确定就明说、
   不堆内部字段/ID。回复成功写 `review.discussion_replied` 审计，失败保留「重试回复」。
4. **检查项真实样例**：新增 `partner/evolution/check_examples.py` 与 `GET /api/improve/check-examples`（会话保护）：
   从 `<workspace>/conversations/*.json` 用与 `review_checks.detect_for_check` 相同的规则筛出 2–3 条真实样例；缓存到
   `share/review/check_examples.json`（按 check_id+版本+规则，TTL 24h；缺失/过期/版本变化时惰性重建；`refresh=1` 强制重建；
   不扫 holdout）。响应：`{generated_at, cache:"hit"|"rebuilt", checks:{<check_id>:{check_id,name,version,rule,examples:[{conv_id,message_id,
   user_message_id,title,at,user_msg,reply,reply_chars,reply_sentences,user_chars,reason,status,is_error}]}}, total}`；`check_id=` 过滤；无样例为 `[]`。
   `overlong_reply` 样例优先「短用户问题（≤80 字）+ 完成回复」，再补失败回复/长用户问题命中，保证卡片展示的是清晰的「短问长答」案例。
   页面检查项卡（含 `overlong_reply`、`repeated_confirmation`、`premature_stop` 等）显示「样例」块：用户消息、回复全文
   （默认前 300 字 +「展开完整回复」）、字数/句数、来源 conv/message +「复制引用」；无样例显示「暂无已发现样例」。刷新按钮触发
   `refresh=1`；board 轮询不触发重扫。
5. **标签减负**：卡片默认只留类型/名称、标题、状态、核心正文（定义/用户消息+回复/判定标准/补丁 diff）与主按钮；元信息
   （ID、标签类型/方向/粒度/归因/可复现、来源、版本、批准/不批准人/时间/原因、检测规则 JSON、证据 chips、试标进度、预判、观察值、
   产物、时间等）收进默认收束的 `<details class="card-details"><summary>详情</summary>…`。
6. **讨论框常显**：删除「讨论 N」按钮（无 `thread-btn` / `data-act="toggle-thread"` / `state.open`）；每张可讨论卡（改进项、检查项/提案、
   判定标准、规则、补丁）底部直接渲染讨论区（消息列表 + 输入框 + 发送；Enter 发送 / Shift+Enter 换行、思考中提示、失败「重试回复」）。
   性能：空线程零请求；仅对 `board.discussions` 中非空/待回复线程懒加载（并发 ≤3），输入框先渲染；轮询只在非输入态重绘，
   输入草稿（`state.drafts`）、已加载线程与滚动位置保持。
7. **无确认框**：删除 `#modal` 与 `rejectBoxHtml`/内联原因框/二次确认；「确认本条」「选 A/B」「批准/不批准/撤销/退役」点击即执行
   （`data-act="confirm-label|choose-pair|rule-reject|rubric-reject|patch-reject|check-reject|check-retire"`），原因默认空字符串，
   不再有「确认前会再问一次 / 选 A/B 前会再确认一次 / 确认后不可更改」等压力文案；操作后 toast + 状态更新，audit 照常写入。
   `tests/test_improve_page_v3.py` 守卫页面无 `#modal`/`thread-btn`/旧文案与旧可见「rubric/协议」字样。

接口新增：`GET /api/improve/check-examples`（见 §3）。

## 1. 两个对象

### 检查项（check，用户资产）
存储 `rules/checks.json`（`rules/**` 受保护；仅用户能改；agent 只能提议）。
字段：`check_id,name,definition,detect,label_kind(decision|preference),direction(false_positive|false_negative|output),
granularity(single_turn|multi_turn),attribution(prompt|tool|flow|rule|weight),reproducible(replayable|unreplayable),
status(active|proposed|saturated|retired),version,source(user|curiosity|external|residual),evidence[],labels[],
trial{required,labeled,completed},created_by,approved_by,approved_at`。

- 生命周期：`proposed → active`（用户批准；`trial.required=20`；确认标签 ≥20 后 `trial.completed=true`）
  `→ saturated`（trial 完成、无 open/regressed、最近失败 >14 天；读时 `refresh_lifecycle` 计算，无 cron）
  `→ retired`（仅用户）。上限 30；每轮 pending 提案 ≤3；超限先退役。
- 初始 8 项：4 active（`misattached_artifact`、`too_brief_reply`、`missing_confirmation`、
  `unnecessary_clarification`）+ 4 proposed（`missing_attachment`、`overlong_reply`、
  `repeated_confirmation`、`premature_stop`）。proposed 不运行 detect。
- 提案存储 `share/review/check_proposals.json`（`propose_check` 仅 agent 路径）；用户
  `approve_check` 才写入 `rules/checks.json`，`reject_check`/`retire_check` 均记审计/账本；
  来源降权记录在 `share/review/curiosity_stats.json`。

### 改进项（item，由事件投影）
canonical 存储 `share/review/items.jsonl`（0600）；旧 `case_sets/*.jsonl` 迁移后保留为只读 legacy 快照。
字段 = 旧 case 字段 + `item_id(=case_id),check_id(=class_id),snapshot_ref,snapshot_hash,label_kind,created_at`。
`snapshot` 永不改；`user_label` 只有用户能确认一次（`label_source=user|user_cli`，确认后只读）；
`observed` 按当前版本重算追加（`protocol_version/protocol_fingerprint/code_fingerprint` 匹配）。
状态：`pending_label → open/fixed/regressed`；版本变更/规则变化 → `needs_review`（不参与统计）；
`unreplayable` 明示。`regressed`（曾 fixed 又坏）优先展示。失败判据：`label != observed`。

- 迁移：`python scripts/review_cli.py migrate-items` / `review_items.migrate_items(ws)`；幂等；不改
  `case_sets`、holdout、labels；64 条待确认案例 → 64 items，`confirmed=0`、holdout 不进 items。
- 重评：`review_checks.replay_item/revalidate_items`（确定性规则，无 LLM）；版本变更由
  protocol approval/revoke/patch 触发 `needs_review` + audit `review.reval_requested`；`/api/improve/reval`。
- 成对偏好（产出型检查项）：`review_pairwise.generate_pair/choose_pair`；A=当前回复，B=rubric/简洁改写；
  用户选 A/B 是**偏好**，不写 `item.user_label`；`share/review/pairwise.json`；`/api/improve/items/<id>/pair`、
  `/api/improve/pairs/<pair_id>/choose`。rubric-check 保留作确定性辅助/过渡。

## 2. 事件与 Flow（`partner/events/review.py` + `partner/components/review/`）

事件（`event_id, correlation_id, actor(user|agent|runner), version`；consumer 以 `event_id` 幂等）：
`review.signal`、`review.item.created`、`review.item.labeled`、`review.item.reval_requested`、
`review.item.reval_done`、`review.contract.requested`、`review.verdict.recorded`、
`review.check.proposed`、`review.check.approved`、`review.check.saturated`、
`protocol.version.promoted`、`review.curiosity.requested`、`review.external.requested`。

Flow（`partner/event_flows/definitions/review_*__1.0.0.json`；registry + index）：
`review_candidate`、`review_label_gate`、`review_contract`、`review_promote`、`review_reval`、
`review_check_proposal`。普通回复**不**为每个消息创建 Job；`delivery.verify` 在投递确认后以纯规则
`review_after_delivery` 同步做候选检测（毫秒级、无 LLM）并把 `review_candidate` 元数据附着在 verify 输出；
需要流程执行时由 API/用户动作经 `enqueue_review_flow` 使用现有 Job/worker（不加进程/定时器）。

组件：`partner/components/review/{manifest.json,component.py,README.md}`（可装卸；`PARTNER_REVIEW_EVENTS=0`
或 `config/review.json {"events_enabled": false}` 关闭后 partner 行为保持原样，仅不发事件/不建候选）。

## 3. API（用户会话 + 写接口 CSRF；`X-CSRF`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/improve`、`/system` | 改进台/系统页（无 holdout） |
| GET | `/review` | 302 → `/improve`（旧链接可达改进台）；`/review/<round_id>` 同样 302 → `/improve` |
| GET | `/review/legacy`、`/review?legacy=1` | 保留 2026-12-16 上午单卡评审台（旧 `/api/review/*` 兼容/对照）；无 holdout |
| GET | `/api/improve/board` | 待办队列 + `views.{items,checks,rules,patches,rubric,experiments,history,pairs,preference}` + counts/metrics/discussions |
| GET | `/api/improve/system` | 最小系统摘要（协议版本字段保留、recent jobs、checks、audit、services） |
| GET | `/api/improve/check-examples` | 检查项真实样例缓存：`?refresh=1` 强制重建、`?check_id=` 过滤；返回 `{generated_at,cache,checks,total}`（见 §0.2） |
| POST | `/api/improve/checks/propose` | `{mode:curiosity|external, reason}` → 提案（≤3；不自动 active；失败如实报错） |
| POST | `/api/improve/checks/<id>/approve` | 用户批准检查项/提案（trial=20；写 checks.json + ledger + audit） |
| POST | `/api/improve/checks/<id>/reject` | 用户拒绝/不批准（`{reason}`；保留记录） |
| POST | `/api/improve/checks/<id>/retire` | 用户退役 active 检查项（`{reason}`） |
| POST | `/api/improve/items/<id>/label` | 用户一次确认标签（`{label}`）；409 若已确认 |
| POST | `/api/improve/items/<id>/reval` | 单条重评（确定性） |
| POST | `/api/improve/reval` | 批量重评（`{check_id?}`） |
| POST | `/api/improve/items/<id>/pair` | 生成成对偏好（用户触发 LLM；失败如实报错，不伪造 B） |
| POST | `/api/improve/pairs/<id>/choose` | 用户选 A/B（一次性） |
| GET/POST | `/api/improve/discuss` | 条目讨论（`item=check:<id>|item:<id>|proposal:<id>|rule:<id>|rubric|patch:<id>|case:<id>`）；POST 后异步 LLM 回复，GET 返回 `pending/inflight/last_error` |
| POST | `/api/improve/discuss/retry` | 重试自动回复 |
| 旧接口 | `/api/review/*` | 全部保留（board/discuss/reject/approve/labels/scan/replay/experiments 等） |

## 4. 健康体检

- `python scripts/audit_event_protocol.py`：每事件 producer/consumer/schema/docs/payload 字段/幂等/直接写状态
  覆盖报告；`--strict` 要求新 `review.*` 系列零缺口；旧事件缺口如实报告。
- `python scripts/audit_api_protocol.py`：API 文档/CSRF/错误结构/契约测试覆盖；旧接口如实报告。
- `python scripts/audit_frontend_protocol.py`：前端 fetch 白名单/未文档化接口/轮询；旧代码如实报告。
- `scripts/check_review_boundaries.py`：rules/checks、items 迁移无损、holdout 隔离、标签只读、audit 链、
  reject/revoke 与协议历史一致性、≤30 检查项/≤3 提案；`scripts/check_protected_files.py` 保护
  `rules/**`、`review_*.py`、`improve_*`、`events/review.py`、`components/review/**` 等。

## 5. 不做 / 边界

不训练模型、不接公开榜单、不建网站、不加新入口/新服务/新定时器/守护进程；不弱化证据门、
锚定回归、受保护文件、holdout；agent 只提议，用户唯一批准/标签/检查项定义；不 push。
