---
id: rsi_interface_review_console
title: 评审台（/review）交互协议接口：批准、不批准、撤销与讨论
tier: L2
authority: canonical
updated_at: 2026-12-16
owner: partner
tags: [rsi, interface, protocol, review, console, approval, discussion]
schema_ref: ""
max_chars: 40000
---

> **2026-12-16 v2 更新**：评审页已合并进「改进台」`/improve`（检查项/改进项/待办队列/实验/历史），
> 新契约见 `docs/rsi/interfaces/improve-console.md`；本文件记录 2026-12-16 上午的单卡评审台（`/review`）
> 及批准/不批准/撤销/讨论 API，全部保留兼容。`/review` 链接 302 到 `/improve`；旧单卡台保留在 `/review/legacy`。
> 2026-12-16 导航统一：对话/改进/系统共用 DSH 标题栏；旧对话页「进化」面板内容迁到 `/improve` 的「自进化」视图，旧「系统」面板内容迁到 `/system` 页（见 `improve-console.md` §0）。
>


# 评审台（/review）

评审台是用户唯一批准/拒绝/讨论**交互协议**的界面。协议包括三条已批准的回复规则
（`rules/rules_*.md`）、太简略 rubric（`share/review/rubric_too_brief.md`）、协议补丁
（`share/review/patches/<patch_id>/`）以及等待用户确认标签的案例（`share/review/case_sets/`）。
页面把全部条目投影成**一列词条卡片**，只按完成状态分组（未完成 / 已完成 / 已不批准），
不再有上下分区或多个审批面板。Agent 只能提议，不能自批、自标。

## 页面

- 地址：`http://<host>:8765/review`（与对话页同一 web 进程与 session；页面尺寸按 DSH 窗口
  1296×828 设计，标题栏左侧为 Partner 图标）。
- 顶栏：Partner 图标 + 「评审台」+ 协议版本 pill + 对话页链接 + 窗口状态。
- 左侧栏：完成进度、三组导航（未完成 / 已完成 / 已不批准）、类型筛选（全部 / 规则 / rubric /
  补丁 / 案例）、协议版本、最近评审时间、导出标签按钮。
- 主区：词条卡片流，每项一张卡：
  - 规则卡：标题、状态、元信息行、「生效后」说明、规则正文（markdown）、`[批准]` 或
    `[撤销批准]`、`[不批准]`、`[讨论]`。
  - rubric 卡：4 条 rubric 说明、`[批准]` / `[不批准]`、`[讨论]`。
  - 补丁卡：关联 claim、目标文件、diff 摘要、`[批准]` / `[不批准]`、`[讨论]`。
  - 案例卡：用户消息、Partner 回复（长文折叠）、产物提示、仅用于排序的预判标签、二选一
    选项（`attached_artifact`：该附/不该附；`too_brief_reply`：太简略/够了）、
    `[确认本条]`（一次性，确认后不可更改）、观察重评状态。
- 讨论：每张卡下有讨论按钮，点开为消息线程（用户/助手/协议 agent），Enter 发送；用户消息
  发出后后台自动生成一条中文助手回复（结论、生效后效果、证据与数据、可做动作）；失败可重试。
- 轮询：主区 3 秒刷新（输入中不重渲染当前卡），打开中的讨论 1.5–2 秒刷新。

## 状态与分组

| 分组 | 含义 |
| --- | --- |
| 未完成 | 规则/rubric/补丁 `proposed`；案例 `pending_label` / `open` / `needs_review` / `regressed` |
| 已完成 | 规则/rubric 在 `protocol.json` 的 `approved_rules`；补丁 `approved`；案例 `fixed` |
| 已不批准 | 规则/rubric/补丁 `rejected`（可重新批准，或已批准规则被撤销后回到未完成） |

`review_store.status_for` 维护案例状态机；规则/rubric/补丁状态由 `protocol_approval` /
`protocol_patch` 与 front matter / meta.json 决定。

## 语义

- **批准**（`approve_rules` / `approve_rubric` / `approve_patch`）：先过 T11 锚定回归；
  `regressed` 返回 `ValueError` 并写 audit `protocol.rules_approval_blocked` /
  `protocol.patch_approval_blocked`；无用户标签时 anchor 结果为 `no_user_labels`（不阻塞）。
  规则写入 front matter `status: approved`、`approved_by`、`approved_at`，`protocol.json`
  版本 +1 并记录 `history`（`approved_rules`、`newly_approved`、`rule_hashes`、
  `anchor_regression`），追加 ledger `governance.protocol_approval` 与
  audit `protocol.rules_approved`。补丁在 `base_sha256` 校验与锚定回归后把 proposal 写入
  target，版本 +1，ledger `governance.protocol_patch_approval`，audit
  `protocol.patch_approved`。
- **不批准 / 撤销批准**（`reject_rules` / `reject_rubric` / `reject_patch`）：
  - 未批准的规则：front matter `status: rejected`（`rejected_by` / `rejected_at` /
    `reject_reason`），**不改协议版本、不改规则文本**，ledger
    `governance.protocol_rejection`，audit `protocol.rules_rejected`。
  - 已批准的规则（撤销）：同样先过 T11 锚定回归（与批准共用 `_anchor_gate`；`regressed`
    返回 `ValueError` 并写 audit `protocol.rules_rejection_blocked`，撤销不生效）；
    从 `approved_rules` 移除，协议版本 +1，`history` 追加 `revoked_rules` 与
    `anchor_regression`，ledger `governance.protocol_revocation`，audit
    `protocol.rules_rejected`（带 `revoked` 与 `anchor_regression`）。撤销后规则不再注入
    prompt（`load_rules` 只注入 `status==approved` 且在 `approved_rules` 里的规则）。
  - rubric：`share/review/rubric_approval.json` 写 `status: rejected`，ledger
    `governance.rubric_rejection`（批准为 `governance.rubric_approval`），audit
    `protocol.rubric_rejected`。
  - 补丁：`meta.json` 写 `status: rejected`，**不改 target、不改版本**，ledger
    `governance.protocol_patch_rejection`，audit `protocol.patch_rejected`；已批准的补丁不
    可拒绝（`ValueError`）。
  - 再次批准会清掉 `rejected*` 字段并走正常批准流程。
- **讨论**（`review_discuss`）：线程持久化在
  `share/review/discussions/<key>.jsonl`（`key` 由 item 派生：`rule:<id>`、`rubric`、
  `patch:<id>`、`case:<id>`）。消息字段：`role`（`user` / `assistant` / `agent`）、`text`、
  `at`、`author`、`item`。`post_message` 写 audit `review.discussion_posted`；
  `generate_reply` 用 `partner.llm.seam.build_provider` 的 adream 模型生成回复（上下文含条目
  正文/元信息、`review_metrics` 效果数据、REPORT 摘要与「生效后」说明），成功写 audit
  `review.discussion_replied`，失败写 `review.discussion_reply_failed`。助手回复只做解释与
  建议，不修改任何规则、不冒充批准。

## HTTP API

全部写请求需 `X-CSRF`（值来自 `GET /api/session` 的 `csrf_token`）；未登录返回 401。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/review/board` | 统一词条流：`protocol_version`、`approved_rules`、`groups`（`todo`/`done`/`rejected`）、`counts`、`classes`、`metrics`、`discussions`、`last_reviewed_at`、`config` |
| GET | `/api/review/overview` | 旧版总览（按状态 tab 查询案例） |
| GET | `/api/review/rules` | 规则草稿列表（含 `rejected_*`）与 rubric |
| POST | `/api/review/rules/approve` | `{rule_ids, note?}` 批准规则 |
| POST | `/api/review/rules/reject` | `{rule_ids, reason?}` 不批准/撤销规则 |
| POST | `/api/review/rubric/approve` | 批准太简略 rubric |
| POST | `/api/review/rubric/reject` | `{reason?}` 不批准 rubric |
| GET | `/api/review/patches` | 补丁列表 |
| POST | `/api/review/patches/<patch_id>/approve` | 批准补丁 |
| POST | `/api/review/patches/<patch_id>/reject` | `{reason?}` 不批准补丁 |
| GET | `/api/review/discuss?item=<item>` | 读取讨论线程与待重试状态 |
| POST | `/api/review/discuss` | `{item, message, role?}` 追加消息；缺省后台生成助手回复 |
| POST | `/api/review/discuss/retry` | `{item}` 重试未回复的用户消息（无待重试 409） |
| POST | `/api/review/labels`、`/api/review/run`、`/api/review/scan`、`/api/review/replay`、`/api/review/export`、`/api/review/classes/select` | 既有标注/运行/导出接口（见 `review_api.py`） |

返回的规则/rubric/补丁卡片动作：未批准规则 `{approve: true, reject: true, revoke: false}`；
已批准规则 `{approve: false, reject: true, revoke: true}`；补丁 `approve: status != "approved"`、
`reject: status == "proposed"`。

## CLI

`scripts/review_cli.py` 与接口同源（需要 `PARTNER_WORKSPACE` 或 `--workspace`）：

- `board`：输出统一词条流
- `rules`、`rules-approve <ids...>`、`rules-reject <ids...> --reason ...`
- `rubric-approve`、`rubric-reject --reason ...`
- `patches`、`patch-approve <id>`、`patch-reject <id> --reason ...`
- `discuss <item> --message ... [--role user|agent] [--reply|--no-reply]`
- 既有：`status`、`list`、`scan`、`replay`、`label`、`export`、`run-once`、`select-classes`、
  `experiment`、`anchor-check`、`rubric-check`

## 模块边界

- `partner/evolution/review_metrics.py`：评审效果数据的**单源**（案例确认/基线、rounds、
  gate、rubric、协议状态）；`evolution` 层可依赖 `partner.protocol`，不依赖 `web`。
- `partner/web/review_api.py`：HTTP 薄层，`review_metrics` 只是对 `review_metrics.py` 的
  重导出；`review_board`/`register_review_routes`/`register_protocol_approval_routes`。
- `partner/evolution/review_discuss.py`：讨论线程与 LLM 回复（仅依赖 evolution/protocol/llm）。
- `partner/evolution/protocol_approval.py` / `protocol_patch.py`：批准与拒绝/撤销状态机与
  ledger/audit 写入。
- `partner/web/review_static.html`：页面（无构建步骤，原生 JS）。
- 架构检查 `scripts/check_architecture.py` 必须保持 0 upward violations、cycles ≤ 3。
- `scripts/check_review_boundaries.py`：除 hash 链外，校验每条 protocol 批准/撤销/补丁
  audit 事件与 `protocol.json` history 一致（版本、规则集合、anchor_regression；草稿/补丁
  拒绝不得 bump 版本）。

## 测试

- `tests/test_review_redesign.py`：统一卡片流与分组、批准/不批准/撤销/重批准、rubric 拒绝、
  补丁拒绝不动 target、讨论持久化与 LLM 自动回复（mock provider，防真实调用）、重试与
  agent 消息。
- `tests/test_review_api.py`：页面结构断言与既有接口。
- `tests/test_protocol_approval.py`、`tests/test_protocol_patch.py`：批准/锚定/上限。

## 审计与账本事件

`protocol.rules_approved`、`protocol.rules_rejected`、`protocol.rules_approval_blocked`、
`protocol.rules_rejection_blocked`、
`protocol.rubric_approved`、`protocol.rubric_rejected`、`protocol.patch_proposed`、
`protocol.patch_approved`、`protocol.patch_rejected`、`protocol.patch_approval_blocked`、
`review.discussion_posted`、`review.discussion_replied`、`review.discussion_reply_failed`；
ledger：`governance.protocol_approval`、`governance.protocol_rejection`、
`governance.protocol_revocation`、`governance.rubric_approval`、`governance.rubric_rejection`、
`governance.protocol_patch_approval`、`governance.protocol_patch_rejection`。

> 2026-12-16 统一壳：`/review` 仍 302 → `/improve`；统一壳左侧栏的「改进」六视图（待办/改进项/检查项/实验/历史/自进化）
> 即当前评审入口。`/review/legacy` 保留旧卡片控制台 200（不经统一壳）；`/review/round_*` 等仍 302 → `/improve`。
> 新协议面仍为 `review.*` 事件与 `/api/review/*`，本轮未改 API；详见 `improve-console.md` §0。

> 2026-12-16 v3：左栏精简为 `新对话 / 待办 / 改进 / 对话记录 / 系统`；`改进` 页内 3 标签为 `改进项 / 检查项 / 自进化`。
> `自进化` 含运行中/排队步骤、可展开历史卡片（要求+步骤+效果）、对照实验段与折叠技术记录；`/review/legacy` 保留旧评审页。
