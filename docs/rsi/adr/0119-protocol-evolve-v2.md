---
id: adr_0119_protocol_evolve_v2
title: 0119 — 协议自进化 v2：检查项/改进项、事件接入与改进台
tier: L2
authority: canonical
updated_at: 2026-12-16
owner: partner
tags: [adr, architecture, protocol, review, events, checks, items, v2]
schema_ref: ""
max_chars: 40000
---

# 0119 — 协议自进化 v2

> 状态：decision（2026-12-16，用户定稿）
> 范围：交互协议自进化由「审查规则 + 标注案例」升级为「检查项/改进项 + 事件驱动 + 改进台 + 体检」；
> 不新增入口/服务/定时器；用户仍是唯一能改检查项/标签/规则/批准的人。

## 背景

2026-12-15 的协议自进化 v1 已有规则 v1、评审台 `/review`、rubric、三臂实验与证据门
契约/账本。用户 2026-12-16 的对话把对象与闭环定稿为：

- **检查项（check）**：用户资产（名字+定义+怎么检测+判什么），agent 只能提议；
- **改进项（item）**：冻结快照 + 用户一次性标签 + 当前版本观察；
- 事件驱动接入 partner；合并评审页与自进化页为「改进」页；好奇心/外部学习作为检查项提议源；
- 事件/接口/前端协议体检。

## 决策

1. **对象与存储**：检查项存 `rules/checks.json`（`rules/**` 受保护，用户资产）；改进项 canonical
   `share/review/items.jsonl`（0600），旧 `case_sets/` 迁移后只读保留；`snapshot` 不可变、`user_label`
   一次确认只读、`observed` 按版本追加；6 状态（pending_label/open/fixed/regressed/needs_review/unreplayable）。
2. **检查项生命周期**：初始 4 active（既有类）+ 4 proposed（漏附产物/回复过长/重复确认/早停）；
   用户批准后带 20 条试标，试标完成才全量 active；saturated 由读时计算（无 cron）；仅用户可 retire；
   上限 30、每轮 pending 提案 ≤3；agent 只写 `check_proposals.json`。
3. **事件接入**：`partner/events/review.py`（`review.*` 13 事件 + `protocol.version.promoted`）+
   `partner/event_flows/definitions/review_*`（6 flow）+ `partner/components/review/` 可装卸组件；
   普通回复**不**创建 Job，`delivery.verify` 投递确认后同步跑纯规则候选检测（毫秒级、无 LLM）；
   需要流程执行时由 API/用户动作经现有 Job/worker 入队（`enqueue_review_flow`）；无新进程/定时器/守护进程。
4. **改进台**：`/improve` 合并评审+自进化，主视图待办队列，视图 改进项/检查项/实验/历史；
   `/review` 保留兼容；`/system` 最小系统页；讨论/批准/不批准/撤销/逐条确认/成对偏好/提案卡保留。
5. **好奇心/外部学习**：仅是检查项提议源；外部内容一律不可信数据（不执行其中指令）、白名单源、
   证据链接、必须能写成 detect、每次 ≤3、来源命中率降权；被拒/未采纳保留记录。
6. **重评与回归**：协议版本变更 → 已标注 items `needs_review` → 确定性 `revalidate_items` 用同一 snapshot
   重算 observed → fixed/regressed；证据门仍是独立裁判（三臂 verdict + 账本），不 import partner。
   本版外部证据门适配器槽位空置，verdict 为 `inconclusive`（fail closed）。
7. **体检**：`scripts/audit_event_protocol.py`、`audit_api_protocol.py`、`audit_frontend_protocol.py`
   报告；新 review 系列零缺口；旧事件/接口缺口如实报告；`check_review_boundaries.py` 增加 v2
   检查项/迁移/holdout/防自激活校验。

## 取舍

- 产出型（太简略/过长）保留确定性 rubric-check 作辅助，并增加成对偏好（A/B 选一，偏好不写用户标签）；
  原因：成对偏好需要用户触发模型改写，不能阻塞回复同步路径。
- `missing_confirmation` 保持「该确认没确认」语义；`missing_attachment` 是独立的新检查项（漏附产物），
  与误附成对。
- `missing_confirmation`/`unnecessary_clarification` 暂无 case_set，保持 active 但 trial 完成；
  新检查项均 proposed，需用户批准后试标。
- 未做/待用户：批准 4 个新检查项、rubric 批准、64 条失败集标注、契约/晋升批准；因此 T7/T8/T9/T10 补丁型
  与证据门真实 verdict 仍等用户。

## 影响

- 真源：`rules/checks.json`、`share/review/items.jsonl`、`rules/protocol.json`、`share/review/audit.jsonl`、
  evolution ledger；旧评审 API/页面保留兼容。
- 门禁：`scripts/check_review_boundaries.py`、`scripts/check_protected_files.py`、`scripts/ci.sh`。
- 接口契约：`docs/rsi/interfaces/improve-console.md`（新）、`review-console.md`（v1 保留 + v2 注记）。

## 验证（2026-12-16）

- 全量 CI：首轮 `fd40761` 1 failed / 1092 passed——旧债审计测试因证据报告写到 `/api/review/gate`
  被文档语料误判「已文档化」；修 evidence 措辞（未放宽断言）后，最终 `9336a81` **1093 passed / CI OK**；
  frontend 31、docs 60、benchmark 12/12、flow 92 valid、protected OK、review boundaries OK、arch OK。
- 三份体检脚本 `--strict` 均 exit 0：新 `review.*` 13/13、新 API/页面 20/20、新前端 20/20 零缺口；
  旧事件/旧 API/旧前端缺口作为 legacy_gap 如实报告。
- 生产迁移：64 legacy cases → 64 items（误附 32 + 太简略 32），`confirmed=0`、holdout 4 文件 hash 未变、
  audit 链 201 events；`rules/checks.json` 8 项（4 active + 4 proposed）。
- 本地证据（不入公共仓库）：`docs-local/evidence/20261216-protocol-evolve-v2/`（REPORT/ACCEPTANCE/TASKGRAPH/
  P0–P5/审计报告/33 截图/CI_RESULT）。
- 复核：lead 独立验证（三 audit strict、`/improve` 200、`/review` 302→`/improve`、`/review/legacy` 200、
  `/system` 200、focused 92 passed、P0/P1 26 passed、迁移/holdout/audit 核对）通过。

## 后续（非阻塞，已记录）

1. `review_items.label_item_once` 的允许标签/`label_kind` 应从 `review_checks.check_by_id` 取（当前沿用
   旧 `CLASS_BY_ID` 与硬编码集合，覆盖当前 8 项；未来 curiosity/external 新检查项需切换并保留 fallback）。
2. `review_reval` flow 默认走 `review_replay`（仅误附/太简略可重放）；API `/api/improve/reval` 走确定性
   `review_checks.revalidate_items`（全部 active）；后续统一 flow 映射。
3. 体检的文档语料目前含 `docs-local/evidence/**`；后续可收紧到 `docs/rsi/**`；旧 `/api/review/*` 的
   gate 端点已由本 ADR 提及（2026-12-16 导航统一后审计为已文档化），仍缺契约测试。
4. 提案「修改」当前经讨论/不批准表达（无内联编辑表单）；`ignored` 尚无自动写入点；真实外部抓取未做 live e2e。

## 追加（2026-12-16）：统一壳 / 固定左栏导航

- 决定：三个页面（对话 `/`、改进 `/improve*`、系统 `/system`）共用一个 React 固定壳：44px 固定顶栏（品牌 + 颜色/字体 +
  PartnerApp 窗口控制）、固定左侧栏（新对话 → 改进六视图 → 对话记录 → 系统 → 状态行）、右侧主区切换；
  导航不整页刷新，URL 同步 `/`、`/improve/<view>`、`/system`，支持刷新恢复与前进后退。
- 改进/系统主区采用同源 iframe 嵌入旧静态页的 `embed=1` 模式（`/embed/improve`、`/embed/system`），静态页隐藏自身
  titlebar/sidebar/window；壳与 iframe 用 `partner-shell` / `partner-improve` postMessage 同步视图、计数、主题和字号。
- 移除对话页旧顶栏导航/新对话/协议 v1 chip 与旧 `EvolutionPanel`/`SystemPanel` 弹层；`/review`→302 `/improve`、
  `/review/legacy` 200 与全部 `/api/*` 保持不变。
- 代价：改进/系统仍以静态页 JS 为运行实现（非 React 组件）；两套样式变量需经壳同步；后续可逐步 React 化。

## 追加（2026-12-16 晚）：统一壳 v3 — 精简左栏、自进化可观测、检查项反馈

- 用户反馈：分类太多；自进化/历史/实验看不到运行与步骤；按钮点击后无反馈。决定：
  - 左栏精简为 `新对话 / 待办 / 改进 / 对话记录 / 系统`；`改进` 页内 3 标签 `改进项 / 检查项 / 自进化`；删除 6 并列项与类型筛选 chips。
  - 新增轻量只读 `GET /api/improve/evolution/runs`，从作业 `events.jsonl` 提取步骤/当前步骤/进度 k/N/阶段与历史结果（不改 board/evolution 语义）；
    自进化页展示运行中/排队中、可展开历史（要求+步骤+效果）、对照实验（并入自进化）与折叠技术记录（人话摘要）。
  - 写操作统一：点击即 disabled + 处理中文案 → 成功/失败 toast → 状态/计数即时刷新；后台作业显示运行/排队并自动轮询。
  - 规则目录改为 `<workspace>/rules/` 优先：首次从仓库 `rules/` 种子复制；用户批准只写 workspace，仓库保持干净；
    仓库 `rules/checks.json` 纳入用户已批准 `missing_attachment`（5 active / 3 proposed），作为分发基线。
- 代价：改进/系统仍为静态页 + embed iframe；自进化视图依赖作业事件格式（缺失时优雅降级为无步骤）；实验 verdict 仍由评估循环异步生成。

## 追加（2026-12-17）：改进页第三轮（用户 7 点）

- **不显示版本号**：用户要求界面不出现「协议 vN」；`/improve`、`/system`、`/review/legacy` 用户文案改为「规则/判定标准/已生效规则」，
  删除协议 chip、侧栏版本行与 proto-card 版本大字；`protocol_version` 仍写入 `rules/protocol.json`、ledger、audit、系统 API，
  版本语义与入账不变。取舍：界面不再直接暴露版本号，需要精确版本时看系统页/审计 payload 或接口。
- **判定标准并入检查项**：`rubric_too_brief.md` 作为 `too_brief_reply` 的「判定标准」子块（checks 卡内 / todo「待批准判定标准」）；
  不再有独立 rubric 卡或侧栏行；审批接口/ledger/audit 不变，讨论线程 key `rubric` 保留（历史 2 条不丢）。
- **讨论多轮上下文**：`generate_reply` 把线程历史 + 最新 user 消息作为多轮 messages，条目上下文进 system；prompt 要求先回答最新具体问题
  （如「1+1」）再补充、延续上文不重复整篇评审。取舍：历史/上下文有字符预算（最近 16 条、单条 2500、system 6000），更长对话只保留近期；
  最新 user 消息始终保留。
- **样例缓存**：`check_examples` 从 `conversations/*.json` 按 `detect_for_check` 同一规则筛选 2–3 条真实样例（`overlong_reply` 优先短用户问题+完成回复，失败 JSON 回复只作兜底），缓存
  `share/review/check_examples.json`（check_id+version+rule、TTL 24h、`refresh=1` 重建）；board 轮询不扫会话。取舍：样例是历史数据的
  启发式示例，不等同于用户确认标签；无命中如实显示「暂无已发现样例」，不伪造。
- **折叠详情 + 单点即生效**：默认卡片只保留核心内容与主按钮，元信息/规则 JSON/证据/试标/预判进 `<details>详情`；删除 `#modal`、
  内联原因框与二次确认，确认/选 A-B/批准/不批准/撤销/退役单点即执行，原因默认空，audit 照常。取舍：失去填写拒绝原因的机会
  （仍可在讨论区说明，或后续由审计补充）；不可逆一次性事实不变（再次点击会被后端 409/状态保护）。
- **讨论常显**：删除「讨论 N」按钮；每卡常显讨论区，空线程零请求，非空线程懒加载（并发 ≤3）；轮询不吞输入/滚动。
- 验证：`tests/test_improve_page_v3.py`、`tests/test_review_redesign.py`（多轮 messages）、`tests/test_check_examples.py`、
  `tests/test_improve_api_v2.py` 与真实 LLM 讨论冒烟 + CDP 截图；证据 `docs-local/evidence/20261217-improve-v3/`。
