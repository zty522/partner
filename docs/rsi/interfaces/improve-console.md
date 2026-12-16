---
id: rsi_interface_improve_console
title: 改进台（/improve）：检查项、改进项、事件协议与体检契约（v2）
tier: L2
authority: canonical
updated_at: 2026-12-16
owner: partner
tags: [rsi, interfaces, review, checks, items, events, v2]
schema_ref: ""
max_chars: 40000
---

# 改进台（/improve）— 协议自进化 v2 接口契约

`/improve` 合并原「评审页」与「自进化页」：主视图是**待办队列**（现在要你做什么），
下方按 **改进项 / 检查项 / 实验 / 历史 / 自进化** 切换；`/system` 为系统页（协议/检查项/审计/服务/
架构/组件/契约/运行时/团队/任务图）；旧 `/review` 链接仍可达（评审 API 全部保留）。cf-gate 仍是独立裁判
（`~/cf-gate` 不 import partner）。

## 0. 统一壳与导航（2026-12-16，取代旧三页标题栏导航）

桌面端与浏览器共用一个 **DSH 式固定壳**（React SPA；`/`、`/improve*`、`/system` 返回同一 `index.html`）：

- **固定顶栏（44px）**：左 = 品牌 favicon + `Partner`（无页名副标题、无协议 v1 chip、无顶部 nav、无新对话）；
  右 = 颜色（ThemeControl）+ 字体（FontSizeControl）+（`window.__PARTNER_APP__` 时）— □ ✕ 窗口控制。
  PartnerApp 下顶栏空白处可拖动、双击最大化；非 app 模式无控制/无拖动。
- **固定左侧栏**（不随视图重建、滚动位置保持），自上而下：
  1. `＋ 新对话`（整行）→ 切到对话并开新会话；
  2. 改进视图 nav：**待办、改进项、检查项、实验、历史、自进化**（图标/计数 badge；当前项高亮）；
  3. **对话记录** + 总数；会话列表（标题/时间/运行中/重命名/加载更多；点会话切到对话并打开；当前会话高亮）；
  4. 底部 **系统** nav + 最底状态行（后端在线 · CPU-3 · 服务器，来自 `/api/session` + `/healthz`）。
  旧 improve 侧栏的待办进度、类型筛选保留在改进主区（待办视图头部）；导出/最近评审/协议版本在改进/系统主区。
- **主区只切换右侧**：对话（Chat 始终挂载，非当前视图 `display:none`，发送/流式/滚动状态不丢；去掉自身顶栏/侧栏）、
  改进 6 视图、系统；不整页刷新、无白屏。URL 同步：`/`（对话）、`/improve` 或 `/improve/<view>`
  （`todo|items|checks|experiments|history|evolution`，也接受 `?view=`）、`/system`；刷新/直达恢复视图，前进后退可用
  （`history.pushState` + `popstate`）。服务端 `/improve*`、`/system` 均 SPA fallback 到同一壳。
- **改进/系统主区 = 同源 iframe 嵌入旧静态页的 embed 模式**：
  - 资源路由 `GET /embed/improve?embed=1&view=<view>`、`GET /embed/system?embed=1`；旧静态页在 `embed=1` 时
    `html.embed` 隐藏自身 `.titlebar` / `.sidebar` / `.window` 外框，主区填满 iframe，无双重框/双滚动条。
  - 壳 → iframe：`postMessage({type:"partner-shell", action:"view", view})` 切换改进视图（iframe 不重载）；
    iframe → 壳：`postMessage({type:"partner-improve", event:"state", view, counts:{todo,items,checks,experiments,history,evolution}})`
    更新侧栏 badge（约 0.8s 节流）；iframe 通过 URL `view` 恢复直达视图。
  - 主题/字体：壳把当前 `--accent*` 变量与字号（`zoom = font-size/16`）同步进 iframe 文档；主题/字号切换即时生效并持久化。
  - 旧直接访问 `/improve`、`/system` 的静态页不再对用户可见；只保留 `/embed/*` 嵌入资源。`/review`→302 `/improve`；
    `/review/legacy` 旧评审页保留 200；API 全部不变。
- **测试**：`src/test/Shell.test.tsx`（侧栏顺序、只切主区/不重建、URL 同步、直达恢复、popstate、新对话/会话/重命名/加载更多、抽屉）；
  `src/test/AppTopBar.test.tsx`（无 nav/新对话/协议 chip；品牌/主题/字体；app 窗口控制/拖动）；`tests/test_improve_api_v2.py`
  （SPA 路由同壳、embed 资源、shell bundle token）。
- 证据：`docs-local/evidence/20261216-unified-shell/`。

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
| GET | `/api/improve/system` | 最小系统摘要（协议版本、recent jobs、checks、audit、services） |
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

不训练模型、不接公开榜单、不建网站、不加新入口/新服务/新定时器/守护进程；不弱化 cf-gate、证据门、
锚定回归、受保护文件、holdout；agent 只提议，用户唯一批准/标签/检查项定义；不 push。
