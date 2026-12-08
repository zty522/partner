# GUI、TUI、QQ 统一产品与消息设计

updated_at: 2026-09-12  
authority: current  
status: implemented; awaiting user visual/conversation acceptance

## 一、共享心智模型

用户看到的不应该是“五个实例各自跑了多少 Event”，而是：

```text
我和 Partner 在共同维护若干长期项目
  → 我可以随时对话或委托一件工作
  → 工作进入后台 Job
  → Partner 在 Event Flow 中执行并保留证据
  → 我看到有意义的过程、结论和产物
  → 技术 Event 细节可按需展开
```

Instance 只是专业角色和运行资源，不是用户信息架构的第一层。

## 二、共享读模型

### ApplicationCommand

```text
command_id, channel, conversation_id, user_text, attachments,
project_hint, reply_to, requested_at
```

前端不修改用户原话。丰富意图属于 `interaction.*` Event，不属于前端预处理。

### JobView

```text
job_id, project_id, title, state, current_activity,
meaningful_progress, blocker, latest_result, next_committed_action,
started_at, updated_at, artifacts, unread
```

`state` 只来自权威 Job/Flow 投影：queued / running / waiting / completed / failed /
cancelled。PID、heartbeat、旧 active_plan 或有一个 PDF 都不能单独推导业务状态。

### UserUpdate

```text
update_id, job_id, project_id, line, kind,
subject, action, finding, meaning, next, evidence_refs,
created_at, delivery_policy, channel_ack
```

`line` 只取 project / active_learning / self_evolution / conversation。
`kind` 只取 accepted / progress / milestone / blocked / completed / correction。

### ArtifactView

```text
artifact_id, job_id, title, media_type, preview,
source_event_id, verified, provenance, local_open_action,
channel_delivery_state
```

### EventDetail

```text
event_id, flow_id, node, series, status, duration,
semantic_summary, claims, evidence, token_usage, failure,
next_candidates
```

EventDetail 是调试面，不是默认对话内容。

## 三、共享投影规则

| 事实 | GUI | TUI | QQ |
|---|---|---|---|
| 接受委托 | 对话 + Job 运行条 | 对话 + 短状态行 | 一条自然确认 |
| 普通 Event 完成 | 折叠时间线 | 折叠进展 | 不发 |
| 真实业务新发现 | 对话里程碑 + 证据 | 对话里程碑 | 简明里程碑 |
| 外部学习插入 | 项目运行条内独立支线 | 可展开支线 | 只有改变项目决策时发 |
| 自进化 Candidate | 独立系统改进支线 | 独立支线 | promote/reject 有意义时发 |
| 需人处理的阻塞 | 对话置顶 + 操作 | 高亮提示 + 操作 | 立即发 |
| PDF/图片 | 内嵌预览 | 列表 + 打开 | 默认仅 PDF |
| 技术失败 | Event 详情 | 展开后显示 | 只说对用户有影响的部分 |

## 四、GUI 文字线框

```text
┌项目与对话──────┬主对话 / 工作区──────────────────┬上下文抽屉─────┐
│ 全部项目          │ 分子生成算法                              │ 目标与验收    │
│ 分子生成算法  ●    │                                          │ 本轮证据        │
│ Agent 外部学习      │ 你：继续尝试新的多目标选样方法。        │ 项目记忆        │
│ Partner 框架        │                                          │ Event 详情       │
│ ...                 │ Partner：我先比较了上轮三个质量退化…   │                  │
│                     │                                          │                  │
│ 会话              │ [正在进行] 对 QED/SA 冲突做 Pareto 分析      │                  │
│ 今天              │   ├ 项目实验 · 正在计算                    │                  │
│ 昨天              │   ├ 外部学习 · 需要时才插入              │                  │
│                     │   └ Event 细节 · 折叠                      │                  │
│                     │                                          │                  │
│                     │ [图片] [PDF 预览] [实验数据]                │                  │
│                     │                                          │                  │
│                     │ 描述你想继续推进的事…                 [发送] │                  │
└──────────────────┴───────────────────────────────────────┴─────────────────┘
```

小窗口时右侧收起，左侧变成抽屉，对话始终是主体。

## 五、TUI 文字线框

```text
 Partner · 分子生成算法                  运行中 · 资源 3/5
 ───────────────────────────────────────────────────────────
 你  继续尝试新的多目标选样方法。

 Partner  我正在比较上轮 QED 与 SA 冲突。
          这一次会先用相同样本预算跑 Pareto 选样。

 ▸ 当前工作：对 4 组权重做同预算对照
   项目推进  2/4  正在计算
   外部学习  未触发
   系统改进  未触发

 附件：分子结构对比.png  分子生成项目报告.pdf
 ───────────────────────────────────────────────────────────
 输入消息…
```

## 六、QQ 对话示例

### 接受任务

```text
收到。你想让我继续改进分子生成算法，这一轮要真实跑对照实验，
不只做文献总结。我已经把它加到该项目后台队列，你现在可以继续跟我说其他事。
```

### 有意义步骤

```text
【项目】我先复查了上轮结果：MaxMin 增加了骨架数，但 QED 和 SA 都变差。
因此这次不会重复跑 MaxMin，而是测试“多样性改善是否必然牺牲成药性”。
```

### 主动学习插入

```text
【外部学习】实验暴露了一个具体缺口：现有选样器没有处理 QED 与 SA 的冲突。
我正在针对这个问题读取多目标分子生成的源码和论文，学到的内容只有通过
交叉验证并能改变下一实验时，才会进入项目。
```

### 终态

```text
【项目】这轮实验完成了。Pareto 选样让骨架数从 5 增加到 7，但 QED 下降 0.029，
SA 也变差 0.058；4 个预设统计条件均未通过。这个方法已被否证，不会进入生产动作池。
下一步将改用显式约束的多目标搜索，不再只优化指纹多样性。PDF 中保留了分子结构和完整对照。
```

## 七、消息质量门

`message_critic` 必须对以下项逐项给出布尔结论：

1. 是否只表达真实 Event/Receipt 中有的事实；
2. 是否说清了行动对象和新发现；
3. 是否解释了这对项目或 Partner 意味着什么；
4. 是否清楚区分项目、外部学习和系统改进；
5. 是否包含一个真实的下一动作或停止原因；
6. 是否与该 Job 上一条消息有实质差异；
7. 是否去除模板开场、未解释术语、内部 ID/路径和无信息进度；
8. 用户不打开 PDF 时是否仍能理解本轮结论。

任一关键项为 false 时不发送，回到 compose 有界重写一次；再失败则记录
presentation failure，不用固定模板伪装成合格消息。

## 八、前端验收样本

新 GUI/TUI 的线框和原型必须同时演示：

- 空工作区；
- 用户提交一个后台 Job 并继续对话；
- 两个项目并行、同项目 Job 排队；
- 项目 Flow 插入主动学习后恢复；
- 自进化 Candidate 被 reject 且生产未改变；
- 项目因外部条件阻塞；
- 真实图片、数据和 PDF 产物；
- 应用重启后 Job/Flow 恢复；
- Event 审计细节展开，但默认交谈仍简洁。

这九类状态不完整，不进入 GUI/TUI 生产实现。
