# 监督驱动自演进（Supervision-Driven System Evolution）

状态：active（2026-10-08 起 v1 落地监督事件池与期望文档；2026-10-09 起 v2 接入
AUTONOMOUS_EVOLUTION 3.4.0 并新增发动机自动续轮/自动提升/模式切换；v3 LLM
动态组装路线为下一阶段）

## 目标

把"豆包助手监督 Partner"的完整闭环收编进 Partner 自身：自己发消息触发回归运行、
**运行过程实时监督**（不是终态后补看）、对照一份**可动态更新**的期望文档逐项核对
是否符合预期、围绕核心目标由 LLM 判断与调度、迭代测试与修复、消耗实质性 LLM token。

## 核心组件

1. **期望基线文档** `docs/expectations/system_quality.md`
   - 写明"看哪些方面 + 具体预期"：消息可读性（M1-M7）、PDF 可读性（P1-P7）、
     流程推进（F1-F5）、回归有效性（R1-R4）、自进化机制健康（E1-E4）、LLM 实质参与（L1-L3）。
   - **可动态更新**：监督发现未覆盖的新方面 → `supervise.expectations_update`
     由 LLM 起草追加条目、version+1、history 保留。
2. **监督事件池** `partner/events/supervision.py`（共享积木，接口见
   `event_interface_spec.md`）
   - `expectations_load` → `snapshot`（全文逐项 LLM 判定）→ `synthesize`
     （维度级差距报告）→ `expectations_update` → `objective_plan`（改进计划）。
3. **回归事件池** `autoevolution.trigger_regression / track_regression / benchmark_gate`
   （已在系统级自进化落地）。
4. **接口契约** `event_interface_spec.md`：每个事件固定 params / semantic_output /
   副作用目录 / 幂等规则；flow 是拼接范式，事件池共享。
5. **发动机事件池** `autoevolution.engine_continue`（2026-10-09）：
   `record` 后判定是否自动续轮，闸门=用户控制（`engine_control.json` 停/切模式）→
   预算（`max_rounds` 默认 3）→ 收敛（连续 ≥2 轮无生产生效）；续轮经
   `scripts/messaging/partner_submit.submit` 同入口投递（新 request_id、同一
   engine_id），`engine_state.json` 落盘每轮轨迹；投递约束带
   `evolution_apply:True` 使验证通过后自动晋升（auto-promote）。
6. **方向盘**：用户通过 QQ 消息或 `engine_control.json` 切换模式
   （self_improvement / learning_improvement / project_iteration）与停止。

## 闭环（一次监督驱动演进）

```
用户指令（系统自进化 / 手动回归）
  → trigger_regression 投递有界回归（evolution_cycle=False 防递归）
  → 回归运行中，每轮产物（轮记录/QQ消息/PDF）落盘
  → expectations_load 读期望基线（version 记录）
  → snapshot*  对每类产物全文监督，LLM 逐项 verdict（ok/证据/gap）
  → synthesize 汇总维度级差距 + 未覆盖方面
  → expectations_update（有未覆盖方面时）LLM 起草写回文档 v+1
  → objective_plan  LLM 依差距出改进计划（目标/动作/目标文件/验证/预期效果）
  → design/tests/freeze/attempt_loop/apply_source（修复范式）
  → benchmark_gate → runtime_verify → (rollback)
  → record → engine_continue（自动续轮 / 收敛停轮 / 方向盘切换）
  → 用户可读交付（做了什么/改了什么/验证结果/下一步）
```

## LLM 实质参与（token 密度目标）

- snapshot 读**全文**（消息全文、PDF 全文、轮记录全文），不截断摘要代替判断；
  每次监督独立调 LLM（purpose=supervise_*），verdict 必须引用原文证据。
- expectations_update / objective_plan 各自独立调 LLM 起草。
- 目标：一次系统级自进化的监督环节消耗的 token 与"豆包助手逐条审阅"同一量级，
  而非数量级更少。

## 阶段规划

- [x] v1：期望文档 + 监督事件池 + 接口契约（本文件 + event_interface_spec.md）
- [x] v2：监督范式接入 AUTONOMOUS_EVOLUTION flow（回归 track 后 supervise 链，
       objective_plan 输入 design）——v3.3.0 闭环经 job_ba737143f29643a8 真实验证
       （3 轮实时监督→监督链→design 抓真实 M1 缺陷→attempt 修复→validated_shadow→
       8 条 QQ 消息 + PDF 投递；224 passed）
- [x] 发动机（v3.4.0）：record 后 `engine_continue` 自动续轮（预算/收敛/用户控制
       闸门），续轮投递带 `evolution_apply:True` 自动晋升；`engine_control.json`
       支持方向盘停/切模式；消息与 PDF 按 M9-M12/P9-P12 用户化
- [x] v3：LLM 动态组装路线（已落地为软编排 v1：静态基线 + 运行时
       orchestration.assess 决定 keep/adjust/switch/redesign，build_from_sequence
       物化 + apply_orchestration 前缀对齐/环校验，决策写 definition_history；
       runner 运行时钩子，至多 2 次评估，失败回退基线；启用 flow：
       content_read_reply 1.0.0、learning_improvement_cycle 1.8.0）
