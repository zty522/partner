# 两层发动机架构（Two-Layer Engine）

状态：active（2026-10-13 落地 v1）
authority: canonical
updated_at: 2026-10-13

## 一句话定义

Partner 运行体系拆成**两层**：外层是**独立于内层运行的自进化监督环（Supervisor）**，负责实时查看运行情况、由 LLM 查问题/修复/测试；内层是**轮次迭代（Rounds）**，每轮开始前由一个轮级规划事件（Round Planner）读取完整笔记并规划本轮 flow 组合。监督者与被监督者分离——内层任何一轮跑崩、卡死、拉不起来，外层监督环依然存活并能把它修好。

## 核心目标

1. **监督不依赖被监督者**：外层 Supervisor 由 cron 保活、独立进程、单次扫描，不挂在任何实例/worker 上；内层挂掉它照样能发现并派发修复。
2. **LLM 全判断**：问题诊断、修复方案、轮级规划、事件执行全部 LLM 判断；确定性代码只做超时/看门狗/预算/状态读写这类纯技术保障。
3. **每轮有规划锚点**：每轮开始前 Round Planner 读**完整 notes**（习惯/经验/成长/pending 全部），输出本轮 flow 组合计划并落盘为**本轮预期文档**，供外层监督对照"预期 vs 实际"。
4. **分级自主**：外层发现问题后，小问题（方向明确、低风险）直接派发自进化修复 job 自主修；方向类/需用户判断的问题写入 notes pending 并用户可读报告，不擅自大改方向。

## 架构图

```
┌─────────────────────────────────────────────────────────┐
│ 外层：Supervisor 监督环（cron 每分钟，独立进程）          │
│  ┌──────────┐   ┌───────────┐   ┌───────────┐           │
│  │ 收集快照  │ → │ LLM 判定  │ → │ 派发/报告  │           │
│  │ 实例/job/ │   │ 问题清单  │   │ 小问题→修  │           │
│  │ 节点/产出 │   │ 分级+证据 │   │ 方向→pending│          │
│  └──────────┘   └───────────┘   └───────────┘           │
│        ↑ 对照         │                │                 │
└────────┼──────────────┼────────────────┼─────────────────┘
         │ 读预期+实际    │ 派发修复 job   │ 写 pending/报告
┌────────┴──────────────┴────────────────▼─────────────────┐
│ 内层：轮次迭代 Rounds                                     │
│  Round N: Round Planner（读完整 notes → 规划本轮 flow）   │
│           → 落盘本轮预期文档（state/supervision/          │
│             round_plans/<engine>/round_N.json）           │
│    → Flow A（若干 Event，每个由 LLM 按上下文+提示词驱动）  │
│    → Flow B（……）→ 轮结束 → Round N+1                    │
└───────────────────────────────────────────────────────────┘
```

## 组件与接口

### 1. 外层 Supervisor（partner/runtime/supervisor.py）

形态：cron 定时执行的**单次扫描脚本**（同 worker_autoscaler 模式，cron 保活天然独立）。
每次运行（`python -m partner.runtime.supervisor --workspace <ws>`）：

1. **收集快照**（确定性代码）：
   - 各实例进程存活 + `Bot ready`（heal 日志 mtime）
   - 全部 job 状态（`state/application/jobs/job_*.json`：running/waiting/failed/completed）
   - 运行中 job 的节点卡死检测（最近事件时间 vs now 超阈值）
   - 轮级预期文档（`state/supervision/round_plans/*/*.json`）与对应实际轨迹（`state/run_logs/<job_id>/` RUN_LOG.md + events.jsonl + 产出）
   - 各实例最近 outbound 消息/PDF（产出存在性）
2. **LLM 判定**：调用 `supervision.supervise_live` 事件（purpose=supervisor_inspect），输入完整快照，输出：
   ```json
   {"problems": [{"severity": "critical|major|minor",
     "target": "实例02|job_xxx|节点yyy|消息|PDF",
     "evidence": "引用原文/状态/时间戳",
     "diagnosis": "LLM 判断的问题",
     "fix": "建议修复动作（改哪个文件/派发哪种 job）",
     "auto_fix": true|false}],
    "summary": "一段用户可读总结（这次扫描发现了什么）"}
   ```
3. **派发**：
   - `auto_fix=true`（方向明确、低风险小改）：经 `scripts/messaging/partner_submit.submit` 投递自进化修复 job（`SubmitPayload`，mode=self_improvement，execution_constraints 带 `evolution_apply:True`、`supervisor_scan:True`），让修复走 改代码→测试→验证→promote 闭环。
   - `auto_fix=false`（方向类/需用户判断）：写入 notes pending（type=supervision_pending，含诊断/证据/建议），不擅自大改。
   - 实例进程死亡：报告（自愈由既有 cron 负责，Supervisor 只检测并报告）。
4. **报告**：`state/supervision/reports/<ts>.json` 落盘 + 用户可读消息（叙述化，经 outbound 投递 QQ）。

防递归：Supervisor 投递的修复 job 带 `supervision_scan:True`；修复 job 自身运行期间的扫描不再派发"修复修复 job"的 job（扫描时跳过带该标记的 job 的修复派发，只记录）。

### 2. 轮级规划事件（supervision.round_plan，partner/events/supervision.py）

params：`round`、`engine_id`、`mode`、`run_context`（上一轮 round_handoff/目标）、`workspace`。
流程：
1. `NoteStore.list_all()` 读**完整 notes**（全部类型、全部非 dismissed，不截断）——这是与 notes.recall（limit=6/12 相关召回）的本质区别。
2. LLM 规划（purpose=round_plan）：输入=完整 notes + 上一轮交接 + 当前模式；输出本轮计划：
   ```json
   {"round": 1, "mode": "self_improvement",
    "goal": "本轮核心目标（一段话，用户可读）",
    "flows": [{"flow": "self_evolution|active_learning|project_iteration",
               "goal": "该 flow 本轮目标", "acceptance": ["验收标准"], "order": 1}],
    "acceptance_criteria": ["本轮整体验收"],
    "stop_conditions": ["LLM 判断何时停止本轮（理想停止条件）"],
    "notes_consumed": ["消费的笔记 id"],
    "expected_outputs": ["本轮应产出的东西"]}
   ```
3. **落盘预期文档**：`state/supervision/round_plans/<engine_id>/round_<N>.json`（外层监督的对照基准）+ 注入 ctx（后续事件只读结构化上下文，不重读全量笔记）。
4. 返回 semantic_output=计划；flow 后续事件从上下文读取计划。

### 3. 两层信号（预期 vs 实际）

- 内层：Round Planner 落盘**预期**（round_plans 文档）；各 Event 执行产生**实际**（run_logs/events.jsonl + 产出文件 + outbound 消息/PDF）。
- 外层：Supervisor 扫描时读"本轮预期 + 实际轨迹 + 产出"，由 LLM 对照判定是否符合预期、问题在哪、怎么修；修完再看下一轮是否改善（形成回归验证）。

## Flow 接入（版本升级）

| Flow | 版本 | 变更 |
|---|---|---|
| `project_cycle_round` | 3.7.0 → 3.8.0 | `notes_recall` 节点替换为 `round_plan`（读完整 notes + 落盘预期），depends_on=input_eligibility；后续设计/规划节点消费 round_plan 输出 |
| `project_iteration` | 3.0.0 → 3.1.0 | 新增 `round_plan` 节点（depends_on=understand_3），与 notes_recall 并存（round_plan 负责全量规划+落盘，notes_recall 保留轻量相关召回注入） |

旧版本保留（HISTORICAL），供已 pin 的 Job 恢复。

## Event / Flow 放置

- `supervision.supervise_live`、`supervision.round_plan`：`partner/events/supervision.py`（series=supervision，符合 event_flow_placement.md 2.1 规则）。
- `partner/runtime/supervisor.py`：外层监督进程（runtime 职责：调度、扫描，不放业务 Event）。
- flow 变更：`partner/event_flows/cycle.py`（project_cycle_round 3.8.0）、`partner/event_flows/builtins.py`（project_iteration 3.1.0），按 registry.py 注册。

## 运营

- cron：新增 `/home/os/partner_scripts/supervisor.sh` + crontab 每分钟执行一次 `python -m partner.runtime.supervisor`。
- 扫描间隔可配（cron 表达式），默认 1 分钟。
- 用户方向盘：`engine_control.json`（stop/切换模式）继续作用于内层轮次；Supervisor 的派发由 `state/supervision/supervisor_control.json`（action=stop 时停止派发，只报告）控制。

## 验收标准（对应 system_quality 监督维度）

1. 内层某实例挂/卡死/零产出时，Supervisor 在下一分钟内扫描到并（小问题）派发修复 job /（大问题）写 pending 报告，不依赖内层存活。
2. 每轮 job 开始时 round_plan 落盘预期文档，包含本轮 flow 组合/目标/验收/停止条件。
3. 外层扫描能对照预期 vs 实际给出带证据的问题清单（不是泛泛"一切正常"）。
4. 修复 job 走自进化闭环（改代码→测试→promote），supervisor 派发带防递归标记。
5. 全程 LLM 判断；确定性代码只做技术保障。
