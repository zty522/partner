---
id: rsi_interface_evolution_console
title: 进化控制台（面板 / API / SSE / 动作）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, evolution, console, ui, sse, actions]
schema_ref: ""
max_chars: 16000
---

# 进化控制台（G15）

前台页面内的**独立面板**（顶栏「◎ 进化」），展示后台自进化状态并执行显式动作。
数据来自同一份 workspace 状态投影，Web 与未来桌面壳复用；不新增入口页面。

## 后端投影

`partner/evolution/console.py::evolution_snapshot(workspace)` 汇总：

- `daemon`：状态 / owner / 累计与今日 cycle / 预算 / 最近 cycle / checkpoint / lease；
- `timeline`：`daemon_events.jsonl` 最近事件（可增量拉取）；
- `candidates`：usage backlog，按证据强度排序（G12）；
- `applied`：生产 apply 回执（applied/rolled_back/production_effective/benchmark_ok/business）；
- `knowledge`：`docs/rsi/knowledge` 索引（G8）；
- `active_learning`：外部学习候选（G13，待审批）；
- `instructions`：控制台指令历史。

API（浏览器 session + CSRF）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/evolution` | 完整快照 |
| GET | `/api/evolution/events?since_seq=&limit=` | 时间线增量 |
| GET | `/api/evolution/events/stream` | SSE 回放（`id/data` + `event: end`） |
| POST | `/api/evolution/actions` | `{action}`：pause / resume / run_now / instruct / approve |

动作语义：

- `pause{reason}` / `resume`：写入 daemon 状态，面板立即反映；
- `run_now`：daemon 线程执行一次 tick（守护线程，不阻塞 HTTP）；
- `instruct{text}`：append `state/evolution/instructions.jsonl`，供 daemon/运维读取；
- `approve{kind:"backlog"|"knowledge", target}`：backlog 候选置 accepted；外部知识候选
  经 `promote_candidate(approved=True)` 走知识门禁发布（唯一写入口不变）。

## 前端

- `frontend_src/src/components/EvolutionPanel.tsx`：全屏 overlay；打开时拉快照、每 5s 轮询，
  并在有 `EventSource` 时用 SSE 刷新；失败显示可重试错误块；
- 顶栏新增「◎ 进化」按钮（与「系统」并列），Chat 页面渲染面板；
- 动作按钮带 CSRF；指令输入框；候选「审批通过」；已应用/知识/主动学习列表。

## 验证

- 后端 `tests/test_evolution_console.py`：快照/时间线、pause→状态变化→resume、instruct、
  approve backlog→accepted、run_now、SSE、未登录 401、非法动作 400；
- 前端 `src/test/EvolutionPanel.test.tsx`（Vitest）：快照渲染、pause/approve 带 CSRF、
  instruct/run_now；`AppTopBar` 新增进化入口；
- 真实服务 e2e：`/api/evolution` 返回 daemon/候选/已应用/知识，`pause` 后快照状态 `paused`，
  `resume` 恢复，SSE 返回事件；`/` 引用新构建的前端 bundle。
