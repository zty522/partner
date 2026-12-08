# ADR 0113：监督驱动自演进发动机（Engine Loop）

日期：2026-10-09  
状态：Implemented + 实机验证通过（eng_demo_1009d 完整 3 轮闭环：每轮 job completed、
自动续轮、decision=validated_shadow + production_effective=True、第 3 轮 budget 停轮、
每轮生成 PDF；修复链 f8c76d6 后实机确认不再空转、render 不再崩溃）

## 问题

监督驱动自演进（v3.3.0）已实现"一次指令→回归运行→逐轮监督→抓缺陷→修复→投递交付"，
但它是**单轮**闭环：每轮都必须由人（或豆包助手）重新发指令才能触发下一轮；修复验证
通过后停在 `validated_shadow`，不会自动晋升进生产；运行模式固定为自进化，用户无法
在运行中途切换成主动学习或项目推进；token 消耗仍低于"豆包助手逐条审阅"量级。

## 决策

1. **发动机事件 `autoevolution.engine_continue`（flow 3.4.0，位于 record 之后）**：
   record/decision 结算并入 `state/evolution_regression/engine/<engine_id>/engine_state.json`，
   然后按确定性硬门判定是否自动续轮。续轮与用户消息走**同一入口**
   `scripts/messaging/partner_submit.submit`（新 request_id=`eng<12hex>`、同一 engine_id、
   `execution_constraints` 带 `engine_loop/engine_id/engine_mode/engine_round`），
   投递消息按模式模板生成（自进化/主动学习/项目推进），同源实例回投。
2. **硬门由确定性程序负责（预算/收敛/权限），开放判断留给 LLM**：
   - 用户控制（方向盘）优先：`engine_control.json` `{action:"stop"}` 立即停；
     `{mode:"learning_improvement"}` 切换下一轮模式。
   - 预算：`rounds_run >= max_rounds`（默认 3）→ 停（budget reached）。
   - 收敛：连续 ≥2 轮无 `production_effective` → 停（no improvement）。
3. **自动提升（auto-promote）**：续轮投递约束带 `evolution_apply:True`，
   child `apply_source` 据此获得 `apply_authorized`，验证通过后从
   `validated_shadow` 晋升为 `promoted`（写入生产源码 + 全量基准 + 运行验证）。
   首轮由投递方（用户/豆包助手）在约束文件里同样携带该字段。
4. **消息/PDF 用户可读性（M9-M12/P9-P12，2026-10-09 同期落地）**：结算消息
   改为"本轮做了什么 → 监督发现 → 修复与验证轨迹 → 结果 → 下一步"，
   去 decision=/production_effective= 等机制词，异常用 ⚠ 突出；PDF 一页摘要前置、
   监督轨迹、建议收尾、证据边界只陈述真实记录。
5. **模式切换**：`engine_mode` 决定下一轮走 self_improvement /
   learning_improvement / project_iteration，由用户指令或 engine_control.json 指定。
6. **文档纪律**：docs/expectations/system_quality.md 升级 v2（新增 M9-M12/P9-P12/
   E5-E8/F7/R5-R6/L4-L5）；接口契约、监督驱动架构、catalog、current_status、
   change_log 同步更新；temp.md 问题 28 记录本轮调试。

## 兼容与恢复

`autonomous_evolution@3.3.0` 保留在 HISTORICAL 并可版本寻址（pinned Job 不受影响）；
当前版本升至 3.4.0（37 节点，engine_continue 收尾）。`engine_state.json` 持久化，
续轮按同一 engine_id 恢复计数，中途重启不丢轮次记录。收敛与预算均为确定性判定，
停止原因写入 `stop_reason` 供审计。

## 当前证据边界

- 单测：test_engine_loop.py 7 项（续轮/预算/收敛/晋升续跑/用户停/切模式/白名单）+
  test_system_evolution_regression.py 5 项 + test_supervision_events.py 9 项 +
  契约测试（3.4.0 + engine_continue 依赖）全通过。
- 全量基准：benchmark/evolution + test_closed_loop_effect_contract = 231 passed。
- 实机验证（eng_demo_1009d，2026-10-09）：投递系统自进化指令后 3.4.0 record 由
  engine_continue 自动投递下一轮 ×2（round1→round2→round3 连续链），engine_state
  rounds_run 递增到 3 并 budget 停轮；每轮 job completed、decision=validated_shadow、
  production_effective=True（自动提升链生效）；每轮生成 PDF。实机暴露并修复：
  续轮带 evolution_cycle:False 致第二轮起空转（已去）、improvement_report 引用未定义
  result 致 PDF 渲染崩溃（已修）。
