# Partner 轮次复盘记录（Retro Log）

> 用途：每一轮测试（selftestNN 或实机消息）结束后，把【注入→受理→运行→落盘→总结→投递】全链路的关键事实、耗时、失败点、修复、结论逐轮记录。验收证据一律来自运行日志（state/run_logs、state/event_flows、state/application/outbound），不依赖口头反馈。
> 规则：每轮一条，按时间倒序（最新在上）。现象写事实，修复写代码文件+行为，结论写"是否达到 target.md 预期"。禁止只写"通过/失败"两个字——必须有节点级证据。

---

## selftest50（2026-10-23 22:00 注入，job_429dd39b / job_b586dcc7）

- **注入消息**：调研 Agent 长期记忆与记忆外化的 2025-2026 最新论文进展，真实落盘 + QQ 总结 + PDF。
- **故障**：同一消息被重复创建为两个 job（inbox 消费非原子），两个 flow 并行抢 gate，浪费约一半算力。
- **运行**：flow_0e0cceba 走完 understand/experience_prior/recall/notes_recall/commitment/commitment_execute/inspect/plan/core_state/core_commit/source_retrieve（11 节点），**plan 首次成功**（证明问题59 的三处超时修复生效）。ready=execute 时因跨天暂停观察。round_plan 首attempt 失败（476s，err 空），重试秒级完成（容错正常）。
- **耗时**：14:03 创建 → 00:34 仍在 running（10.5h+）。主因：14b 纯 CPU + 双 flow 并行 + 7 worker 空轮询。
- **投递**：受理回执 22:03:55 已投递（msg-1792764232993.sent）。
- **未决**：inbox 消费原子化；worker 尊重 cancelled 状态；多 worker 拉起权威未统一；round_plan 首attempt 失败根因未定位（疑似 gate 竞争）。

## selftest49（2026-10-23 21:35 注入）

- 环境：cleanup2 后（旧 flow 归档、队列清空）。flow_217d1ca + flow_e613fb 又双 flow 并行（inbox 残留导致重复消费）。均已归档。

## selftest48（2026-10-23 21:15 注入）

- flow_da489f 创建于 21:18（新代码首次生效）。与旧 flow_c4b9 并行（旧 flow 已被 cancel 仍被 worker 处理，updated 21:38）。后由 cleanup3 归档。

## selftest45/47（2026-10-23 19:22 / 19:51）

- 共同现象：round_plan 8min 失败（gate 240s 期产物）→ flow 容错继续 → **plan 节点连续两次 25-26min 超时重试**（事件 timeout 1500s 到期，gate 等锁 900s + 14b 推理超预算）。第三次尝试中。
- **修复（问题59）**：project.py plan_propose/action_execute timeout→3600s；adapter.py + direct_api.py DEEP 默认→2400s；deploy.sh setsid nohup。py_compile 全通过。

## selftest27（2026-10-23 提速版，任务 #152）

- 实测：顶层 think:False 生效后单次调用 2-3s（此前 72s+）；输入裁剪 80k→30k。
- 修复：adapter 顶层 options 传 think:False；DirectAPI 输入裁剪。

## selftest21-25（2026-10-23，write_files 截断系列，任务 #146-150）

- **现象（七次同型）**：execute 让 LLM 输出 write_files JSON 长转义串，ollama 在 ~300 token 处提前停 → JSON 未闭合 → 无产物 → 报告被拒。
- **修复链**：① max_tokens+重试 → ② 兼容 write_files 复数格式 → ③ 实现"正文直出"（LLM 直接输出正文自动存档）→ ④ 截断恢复存档（恢复函数冒烟通过，deploy 12:43:29）。
- **结论**：ollama 对超长 JSON 转义串的截断是模型/采样层行为，正文直出是正确路径（减少转义层数）。

## selftest19/20（2026-10-23，任务 #146/147）

- execute 旧格式命令截断无产物，suppress 抑制投递 → 修；write_files 复数格式未执行 → 兼容修。

---

## 跨轮共性结论（截至 2026-10-24）

1. **模型层**：14b 纯 CPU 单次推理 2-8min（大输入），gate 等锁上限 900s，任何并行都会导致节点超时——**必须单 job 串行验证**。
2. **消息层**：inbox 消费非原子 → 同消息多 job → 多 flow 并行。**修复优先级最高**。
3. **进程层**：至少 5 处权威可拉起 worker（watchdog/autoscaler/self-heal/restart01/deploy），实测 7 worker 并存。需统一为单一调度。
4. **flow 层**：round_plan 首attempt 失败可容错重试；plan 曾因事件超时 1500s 卡死，改 3600s 后首次成功。
5. **呈现层**：受理回执已稳定秒级投递（msg-* .sent 全 http 200）。
6. **未达 target.md 的点**：完整 e2e（execute 落盘→PDF→QQ 总结）尚未有一次全绿跑通记录；执行速度离"发动机"预期差距大。
