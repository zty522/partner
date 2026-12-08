# 外层监控·汇报·自进化一体化环（Monitor–Report–Evolve Loop）

状态：active（2026-10-18 设计 v1）
authority: canonical
updated_at: 2026-10-18

## 一句话定义

把**消息机制**与**自进化**同时放到**最外层**，合并为一个独立于内层运行的监控环：
它实时读取所有实例/任务的运行痕迹，由 LLM 判断「该向用户汇报什么、该修什么」，
统一负责**进度汇报、异常告警、结果汇报**与**问题发现→修复→验证→晋升**；
内层（各实例的轮级迭代与 flow）专注执行，不再各自零散地发消息。

## 为什么改（2026-10-18 实测暴露）

- 用户 QQ 上只看到"已收到任务"，全程没有执行进度消息——内层 flow 的消息节点在
  judge 之后才发，flow 卡在 judge 就一条执行消息都没有；"收到"回执是 submit 快路径
  发的，永远能发，形成"只有收到、没有执行"的观感。
- 消息触发点分散在各 flow 内部（compose/report 节点），依赖 worker 存活、依赖 flow
  走到收尾；任何一环断掉，用户就失明。
- 自进化（外层监督环 supervise.live_scan）与消息机制是两个独立系统：监督环只在自己
  发现问题时才发"监督简报"，不负责日常进度汇报；消息机制又不负责发现问题。
- 用户方向（2026-10-18 拍板）：**最外层 = 自进化 + 消息机制，负责监控运行情况并汇报**；
  内层专注轮级执行；每条事件完成都应成为可汇报的素材。

## 架构图

```
┌────────────────────────────────────────────────────────────────┐
│ 外层：Monitor–Report–Evolve 环（独立进程，高频扫描，cron 保活）  │
│                                                                  │
│  ①收集增量痕迹（确定性）   ②LLM 判定（monitor_judge）             │
│  ┌──────────────────┐   ┌───────────────────────────────┐       │
│  │ ·事件游标(每job)  │ → │ updates: 该汇报的进展(带证据)  │       │
│  │ ·实例/job/卡死    │   │ problems: 该修的问题(分级)     │       │
│  │ ·round_plan 预期  │   │ message_plan: 发不发/发几条   │       │
│  │ ·产出/PDF/已发消息│   │ summary: 用户可读总结          │       │
│  └──────────────────┘   └───────────────────────────────┘       │
│       ▲      │ 对照预期         │  ↓ updates / problems         │
│       │      │                 ┌──────────────┐ ┌────────────┐  │
│       │      │                 │③汇报：LLM    │ │④自进化：   │  │
│       │      │                 │ compose 伙伴 │ │ auto_fix→修 │ │
│       │      │                 │ 口吻消息→QQ  │ │ 复job;大问题│ │
│       │      │                 │ (真实/去重/  │ │ →notes pending│ │
│       │      │                 │  节拍)       │ │            │  │
│       │      │                 └──────┬───────┘ └─────┬──────┘  │
│  ┌────┴──────┴───────────────────────┴───────────────┴──────┐  │
│  │ 内层：轮级迭代（各实例，worker 执行）                        │  │
│  │  Round N: 规划 event(读完整笔记→落盘预期) → flow A/B/...     │  │
│  │  每个 event 执行→写 events.jsonl + 产出(不再直接推 QQ)       │  │
│  └────────────────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────────────┘
```

## 组件与接口

### 1. 外层进程（扩展 partner/runtime/supervisor.py）

形态：cron 高频调用（默认 60s，可配 30s），单次扫描独立于内层。
每次扫描：

1. **收集增量痕迹（确定性，不调用 LLM）**
   - 事件游标：`state/run_logs/<job_id>/events.jsonl` 按 job 记录已读行号
     （`state/supervision/cursors.json`），本次只取新增行 → `incremental_events`；
     每个事件带 node_id/status/summary/at。
   - 运行快照：实例存活、job 状态、节点卡死、round_plans（预期）、
     产出/PDF、最近已发消息（`state/application/outbound/*/` 最近几条）。
   - 上次扫描时间；距上次汇报时长（节拍判断素材）。
2. **LLM 判定（supervise.monitor_judge，扩展 live_scan）**
   输入 = 增量事件 + 快照 + round_plan 预期 + 最近已发消息 + 聊天记录；
   输出：
   ```json
   {
     "updates": [{"what": "哪个任务/流程/节点完成了什么", "evidence": "事件原文",
                   "user_text_hint": "用给用户看的话怎么说", "kind": "progress|artifact|milestone|failure"}],
     "problems": [{"severity": "critical|major|minor", "target": "实例02|job_xxx|节点yyy",
                    "evidence": "快照原文", "diagnosis": "问题判断", "fix": "建议修复",
                    "auto_fix": true|false}],
     "message_plan": {"should_send": true|false, "reason": "发/不发的原因",
                       "urgency": "low|medium|high", "points": ["这条消息要点"]},
     "summary": "一段用户可读总结（这次扫描的运行状态）"
   }
   ```
   - **LLM 全判断**：发不发消息、发几条、内容要点、问题分级、修不修，全由 LLM 依据
     完整上下文判断；确定性代码只做收集/投递/防递归/防轰炸闸门。
3. **汇报（supervise.monitor_compose + 确定性投递）**
   - `monitor_compose`：把 updates/problems/message_plan 组织成**伙伴口吻**的
     1~3 条消息（真实优先：只陈述 events.jsonl/快照中的事实；不编造"正在做"）。
   - 防轰炸闸门（确定性）：距上次汇报 < 节拍下限（如 90s）且 urgency≠high 时合并
     到下轮；已发内容与增量重复时不重发（LLM 已参考最近已发消息判断）。
   - 投递走现有 outbound → QQ（delivery 通道，与内层共用）。
4. **自进化（现有 _dispatch 强化）**
   - auto_fix=true → 派发 self_improvement 修复 job（带 supervisor_scan 防递归）；
     修复 job 本身也是被监控对象，其进展/结果会作为 updates 汇报给用户。
   - auto_fix=false → 写 notes pending（带诊断/证据/建议），并在消息中点名
     "有 N 条待你确认的问题"。
   - 派发后写 `state/supervision/reports/<ts>.json`（审计轨迹）。

### 2. 事件池新增/扩展（partner/events/supervision.py）

| 事件 | 职责 | 输入 → 输出 |
|---|---|---|
| `supervise.monitor_judge` | 增量痕迹+快照 → updates/problems/message_plan/summary | 见上 |
| `supervise.monitor_compose` | updates/problems → 用户可读伙伴口吻消息文本 | messages[] |
| `supervise.live_scan` | 保留（无增量时的兼容入口/被修复 job 复用） | 不变 |

### 3. 内层变化（消息职责上移）

- 内层 flow 的**进度消息节点不再直接推送 QQ**（event 完成写 events.jsonl 即可，
  外层自然汇报）；**最终交付物（PDF、总结文档）仍在内层生成**并落盘，
  delivery 由外层 monitor_compose 携带（找到本 job 最新 PDF 附件）。
- 渐进兼容：`notification.lifecycle_compose`/`lifecycle_critic`/`delivery.send_text`
  保留为共享事件池，内层 flow 中已存在的 compose/report 节点**改走
  `publish_async` 语义**（只写 outbound 队列、标记 pending_report，不直接决定发送），
  由外层统一决定是否送达 QQ。第一版实现可直接把内层消息节点从 flow 摘除，
  回归后再按共享事件池回接。
- **硬保障**：外层必须汇报。若某 job 距上次有事件输出且距上次汇报超过阈值
  （如 10 分钟）且 message_plan.should_send=false，确定性代码强制补一条
  "仍在推进中"级别的进展摘要（防用户失明）。

### 4. 上下文结构（喂饱外层 LLM）

每次 monitor_judge 的 prompt 组装：
1. **聊天记录**（最近 6 条，同 messaging.chat_context）
2. **本轮预期**（round_plans/<engine>/round_N.json：goal/flows/acceptance）
3. **增量事件流**（本次新增节点：node_id/状态/用户化 summary，每个 ≤300 字）
4. **运行快照摘要**（实例/job/卡死/产出存在性）
5. **最近已发消息**（最近 5 条，去重与节拍判断依据）
6. **期望基线摘要**（system_quality.md 维度名列表）

### 5. 软编排关系

- 外层 monitor 与内层 round_plan 的关系：round_plan 产出**预期**（本轮该做什么），
  monitor 对照预期与实际轨迹判断"是否符合预期"并汇报/修复——监督环职责不变。
- 外层 monitor 与自进化修复 job：monitor 派发修复 → 修复 job 完成 → monitor 在
  后续扫描中读到修复 job 的产出/消息，汇报"修了什么、验证结果"——形成
  **监控→修复→汇报**闭环，用户全程可见。
- 内层挂掉/卡死时：外层独立存活，照常汇报"哪个任务卡住了、建议怎么处理"，
  甚至派发修复/重启建议——"监督不依赖被监督者"原则延续。

## 与现有机制的关系

| 现有机制 | 变化 |
|---|---|
| `supervise.live_scan`（two_layer_engine 外层监督） | 升级为 `monitor_judge`（增加 updates/message_plan 输出），live_scan 保留兼容 |
| `notification.lifecycle_compose` 等内层消息事件 | 保留共享事件池；内层 flow 直接推送行为移除，改由外层统一汇报 |
| `engine_continue`（发动机自动续轮） | 不变；外层 monitor 能读到续轮并汇报 |
| `round_plan`（轮级规划） | 不变；其落盘预期文档是 monitor 的对照基准 |
| notes pending | 不变；monitor 把大问题写 pending，且每轮规划会重新审视 pending |

## 验收标准（对应 temp.md（Part 1）D5/D7/D8）

1. **进度可见**：某 job 有节点完成时，用户在 ≤2 个扫描周期内收到该进展的
   用户可读消息（不再等 flow 收尾）。
2. **异常可见**：节点失败/卡死/零产出时，外层在下一扫描周期汇报（含证据），
   auto_fix 的小问题自动派发修复并在后续汇报修复结果。
3. **消息人话化**：所有外层消息经 monitor_compose 伙伴口吻组织，无路径/哈希/
   机制词；真实性优先（只陈述事件与快照事实）。
4. **不轰炸**：message_plan 由 LLM 判断节拍；确定性闸门保证 ≥90s 内不重复
   推送同主题；用户长时间无消息时硬保障补进度。
5. **自进化闭环**：monitor 发现→修复 job→验证→promote 全链实机跑通，
   且每一步用户可见。
6. **内外分离**：内层 worker/实例全挂时，外层仍能汇报状态并派发修复。
7. **增量可审计**：cursors.json 记录每个 job 的读取进度；reports/<ts>.json
   记录每次扫描的 updates/problems/messages/派发轨迹。

## 运营

- cron：`/home/os/partner_scripts/supervisor.sh` 改为默认 60s（可配）执行
  `python -m partner.runtime.supervisor --workspace ... --instance 01 --recipient <qq>`。
- 配置：`state/supervision/supervisor_control.json` 增加
  `scan_interval_s` / `report_min_gap_s`（默认 90）/ `force_report_after_s`（默认 600）。
- 事件/flow 放置：monitor 事件在 `partner/events/supervision.py`
  （series=supervision，符合 event_flow_placement.md）；进程在
  `partner/runtime/supervisor.py`（runtime 职责）。

## 风险与回退

- 消息实时性依赖外层扫描频率：cron 60s 下用户感知接近实时；若需秒级可调 30s。
- 外层 LLM 判断失误导致漏报：确定性"强制补进度"闸门兜底；message_plan 不
  可信时降级为规则汇报（有增量必有摘要）。
- 内层消息移除后若外层下线：用户失明 → 由 watchdog/cron 保活外层，并在
  supervisor.sh 入口做健康自检（上次扫描 >3 分钟即告警）。
