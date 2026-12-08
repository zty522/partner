# 本地资源调度与任务安排治理（问题 49-1 完整版 / 问题50）

> 状态：2026-10-21 设计定稿，代码实现随文档落地产出。
> 目标：消除 LLM 推理的竞争/饥饿、提高本地资源利用率、任务分配有序。

## 一、现状诊断（实测证据）

| 项 | 实测值 | 结论 |
|---|---|---|
| Windows ollama | 0.40.6，`OLLAMA_NUM_PARALLEL=1`（串行）、`OLLAMA_NUM_THREADS=16`、`OLLAMA_KEEP_ALIVE=15m` | 单模型串行推理；15 分钟无调用即卸载模型，频繁冷加载（27b 重载 2-5 分钟） |
| 推理耗时 | qwen3.6:27b CPU 一次 349-930s；短请求（20 token）120s/180s 无响应（http=000） | 27b CPU 推理本身就是分钟级，不是排队造成；并发请求堆进 ollama 队列后，后面的请求饥饿至超时 |
| 竞争实锤 | 16:56 smoke job round_plan 等模型，同时 supervise lifecycle_publish_gate 占模型 760s；ollama 队列 5 个 Established 连接 | 监督环/worker/消息三方可同时发起推理，无互斥 → ollama 内部串行队列堆积 → 低优先级被饿死 30 分钟 |
| 资源利用 | supervise 一次 judge 349-930s；模型 15m 过期重载；WSL load 3.2/3.3（空闲度尚可） | 时间碎片：冷加载、排队等待、监督空跑 |

## 二、设计：LLM 全局门卫（Gatekeeper）+ 让路规则

### 2.1 核心原则
1. **同一时刻同一端点只允许 1 个推理请求**（ollama 串行是硬约束，我方在请求侧串行化，让 ollama 队列永远只有 1 个我方请求 → 无堆积 → 无饥饿）。
2. **优先级**：消息相关 > worker 执行 > 监督。低优先级在拿不到锁时**主动放弃或让路**，而不是堆进 ollama 队列干等。
3. **非 LLM 工作不受锁影响**（锁只包裹 HTTP 推理调用；检索/文件/PDF/日志照常并行）。
4. **模型常驻**：keep_alive 拉到 60m，避免 15m 冷加载造成的资源浪费与超时。

### 2.2 互斥实现（adapter 层，跨进程）
- 位置：`partner/adapters/adapter.py` 的 `_chat_impl` 发 HTTP 推理请求前。
- 机制：`fcntl.flock` 文件锁（锁文件 `partner_workspace/state/llm_gate.lock`，跨进程共享）。
- 三种优先级等待策略（按 `purpose` 判定）：

| 优先级 | purpose 匹配 | 拿锁策略 | 拿不到锁时 |
|---|---|---|---|
| P0 消息 | message_classify / intent_classify / classify | 等待 ≤5s | 立即 fallback（关键词兜底，已有 30s 特判） |
| P1 执行 | execute / design / round_plan / verify / action 等（worker 侧全部） | 等待至 timeout 前留 30s 余量 | 失败重试（job 节点可重跑） |
| P2 监督 | supervise_ / monitor_ / judge / compose / lifecycle_publish_gate | 等待 ≤10s | **放弃本轮**（下轮再 judge/汇报；绝不与 worker 抢模型） |

- 锁必须**带超时获取**（`flock(LOCK_EX|LOCK_NB)` 轮询 + 总等待上限），防止持有者崩溃后锁悬挂（flock 进程退出自动释放，天然安全）。

### 2.3 监督环让路规则（supervisor 侧）
- 扫描时**先查活跃 job**：
  - 有 running/queued job **且** 最近 N 分钟有 LLM 活动（readiness 第 8 项同口径，N=15）→ **skip judge + skip compose**（监督让路给执行）。
  - 无活跃 job 或 job 卡死（无 LLM 活动 >15 分钟）→ 才跑 judge/compose（此时模型空闲，监督正好补位，**资源利用充分**）。
- `lifecycle_publish_gate`（消息发布闸门）**去 LLM 化**：发布判定用规则（已有回执/里程碑/时间），不再为"发不发"调 27b。

### 2.4 keep_alive / 常驻
- Windows `OLLAMA_KEEP_ALIVE=15m` → **60m**（用户级环境变量，需重启 ollama.exe 生效；本次先改配置 + 文档记录，由用户或下轮重启时生效）。
- `config/api.json` `keep_alive=30m` → **60m**。
- `scripts/supervisor_loop.sh` `PARTNER_OLLAMA_KEEP_ALIVE=30m` → **60m**。
- 模型选择维持用户既定：qwen3.6:27b（认知/执行）+ qwen3-vl:30b（视觉），禁小模型。

### 2.5 worker 分配
- 6 worker 抢 1 模型：互斥锁后自然 FIFO（同一时刻只有 1 个我方推理），不饿死。
- job 认领不变（一个 job 一个 worker）；worker 等待 LLM 时做非 LLM 节点（检索/文件）不受锁影响。
- 观察点：slot5 反复崩溃（问题49-5，`cancelled_at` TypeError 旧日志）——deploy 后如再现，按 temp.md 处理。

## 三、验证方法
1. **并发测试**：同时发 2-3 个 job + 保持 supervise 环运行 → 观察 ollama_lite_chat 账本：同一时刻只应有 1 条 in-flight；执行类都能完成，无 30 分钟饥饿。
2. **分类快路径**：有 job 运行时发消息 → 分类 30s 内 fallback 或 ≤30s 完成（已有特判）。
3. **监督让路**：有活跃 job 且推进正常时，judge 不应发起（账本无 supervise 记录）；job 卡死时才出现 supervise_ 记录。
4. **readiness**：deploy 后 14 项全绿。
5. **资源利用**：ollama 推理期间 CPU 应有明显占用（27b 线程级推理）；模型 keep_alive 内无冷加载。

## 四、与既有机制的关系
- 与"LLM 全局排队/优先级治理（问题49-1）"是同一件事的完整版；轻量版（supervise 180s 间隔）已上线，本设计在此基础上加互斥 + 让路。
- 不改变：消息分类 30s 特判、readiness 14 项、deploy 单一入口。
- 不回退：ollama/API 双后端可切换（本次锁只加在 ollama_lite 路径，API 后端不受影响——锁按端点文件隔离）。

## 五、改动清单（代码）
1. `partner/adapters/adapter.py`：新增 gatekeeper 锁模块（flock + 优先级等待），`_chat_impl` 推理请求前加锁。
2. `partner/runtime/supervisor.py`（或所在文件）：扫描时按 2.3 让路（skip judge/compose when job healthy）。
3. `config/api.json`：keep_alive 30m→60m。
4. `scripts/supervisor_loop.sh`：keep_alive env 30m→60m。
5. `docs/temp.md`：记录问题50 全量。
6. `engineering/README.md`：踩坑清单加第 13 条（无互斥并发 → ollama 队列堆积饿死）。
