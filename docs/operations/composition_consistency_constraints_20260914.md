# Document Discipline — message_compose / message_critic 一致性约束 (2026-09-14)

## 触发原因

02 在 project_cycle 父流的 compose 节点写出错误事实：

> "自进化因候选在奖励校准上劣化、业务进度仍为零，三闸门只过一条，判定拒绝，
> 两轮业务实际只完成一轮。"

但 evolution record (state/cycles/job_9ca31fa1242741de/evolution/record.json) 实际状态：

| 字段 | 实际值 | compose 措辞 |
|---|---|---|
| decision | `validated_shadow` | "判定拒绝" |
| candidate2 promoted | `True` (4 repair + 2 non_regression 全 met) | "三闸门只过一条" |
| round_two 产物 | v8_top5_rerank_v2.json + v8_selection_report.md 真产物存在 | "第二轮 top5 选取和选型报告缺失" |
| release.status | `rejected_full_regression` | (措辞合理但理由说错) |

## 真因

`partner/events/presentation.py` 的 `message_compose` 函数把 `event_facts(params, max_chars=18000)`
当 prompt 输入直接给 LLM。LLM 收到 raw 数据 (decision, gates, candidates, criteria_results 等) 后
用自己的话重组 → **产生幻觉**。

`message_critic` 只查"消息格式 / 数字≤2 / 模板标签"，**不查消息内容是否对得上 flow_outputs**——错措辞能通过 critic。

## 改动 (2026-09-14)

### 文件: `partner/events/presentation.py`

**改动 1: `message_compose` 的 instructions 末尾** —— 在原 instructions 串最后加"事实优先"段。

要求 LLM 在自动进化节点结果存在时按下面三个事实状态区分描述：

1. **autoevolution release.status**：
   - `rejected_full_regression` → 全量回归未过、未进生产
   - `not_applied` → 本轮无变更建议
   - `applied` 或 `production_effective=true` → 候选进入生产
   - 其他 → inconclusive
2. **autoevolution evaluate.decision**：
   - `validated_shadow` → 隔离实验通过但全量未过
   - `no_change_verified` → 当前代码行为已被独立验证
   - `inconclusive` → 证据不足以下结论
   - `promoted` → 隔离实验通过（另看 release 状态）
3. **轮次完成数**：若 `project_cycle_round` flow `completed_node_ids ≥ 6`，则该轮已完成；
   **不要因为 autoevolution 节点也跑过就把业务轮次判为"缺失"**。

并**禁止虚构以下术语**："三闸门"、"判定拒绝"、"业务进度为零"、"奖励校准劣化" 等
partner record 中不存在的概念。若某判断在 record 中无显式字段，宁可省略也不要给出数字化的伪指标。

约束段末尾注明"只在消息作为终汇报、且 record 中存在 autoevolution 节点输出时才生效；简单问答与普通问题不受影响"。

**改动 2: `message_critic` 的 instructions 末尾** —— 加"与运行记录的一致性"段。

要求 critic 从 `<source_facts>` 中读取 autoevolution release.status 与 production_effective、
evaluate.decision 与 candidate promotion 结果、上轮 project_cycle_round 节点的 completed_node_ids 长度，
若消息措辞与这些事实明显相反（如 release.status=rejected_full_regression 时将"全量未过"说成"已发布"、
或 promote 实验成功后说"被拒绝"），必须返回 `accepted=false` 并在 revised_message 中指明哪一条
事实被错误描述。

## 设计原则

- **不写 if-then 模板**：让 LLM 自行判断 record 里的事实状态后用自然语言描述，不枚举分支。
- **用 record 字段名**（如 `release.status`, `production_effective`, `evaluate.decision`）——这是
  **结构化事实的引用**不是硬编码，LLM 知道这些是 record 字段。
- **禁止虚构术语**：负向约束，不限定 partner 怎么措辞，只排除幻觉术语。
- **让 critic 自检 + 修正**：critic 本来就是 LLM，让 LLM 帮 LLM——比硬编码 schema check 优雅。
- **不动 message_compose 核心逻辑**：只在 prompt 末尾加约束段，不改函数签名、不动 outbound 链路。
- **不动 message_critic 的 cache 机制**（F4 测试过的 fact_audit 复用）。
- **不动 emit_progress**（emit_progress 已在前一轮修过 call_model 抛错的 fallback）。

## 验证

| 测试 | 结果 |
|---|---|
| import message_compose + message_critic | OK |
| 111 个相关 unit test | 全部 pass |
| 3 个 shared_worker 重启加载新代码 | PID 186659/60/61 alive |

## 未验证（用户手动测）

- 02 真实触发 project_cycle 父流跑完后发到 QQ 的消息措辞是否正确反映 record 状态
- message_critic 是否真拒收了措辞错误的 compose 输出（要求 revised_message 指明哪条事实错）
- 普通问答消息是否完全不受影响

## 不动的事

- 不动 evolution record 字段名 / 数据结构
- 不动 cycle.py / autonomous_evolution.py
- 不动 outbound 流程（仍是 send → message_critic → send → verify）
- 不放宽任何验收要求

## 后续验证（下一步）

- 用户手动触发 02 一轮 project_cycle 父流后，检查 .sent 文件内容措辞是否对得上 record
- 检查 message_critic 是否真的把"措辞错"的消息拒收（产生 revised_message）
- 如果仍出现幻觉措辞，需要进一步收紧：考虑把 record 字段值结构化注入 prompt 而不是让其自行读 event_facts
