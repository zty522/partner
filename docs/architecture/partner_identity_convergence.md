# Partner 身份收敛（Instance-Concept Convergence）

> 日期：2026-09-17 · 状态：已实施并离线验证 · 关联：`partner/identity/partners.py`

## 1. 对象与关系

| 对象 | 语义 | 落点 |
|------|------|------|
| **Partner 身份** | 独立记忆、偏好、习惯、成长、权限、默认配置的承载者 | `partner/identity/partners.py` `PARTNERS` |
| **项目** | 独立目标、资料、实验、进度、报告 | `PROJECTS`（governance）+ `DynamicProjectRegistry` |
| **会话与渠道** | 原 Partner、会话、入口渠道、回复目标、投递策略 | Job 的 channel/sender_id + `SessionContext` |
| **Worker** | 可共享、可替换的计算资源，无个人记忆 | `partner/runtime/shared_worker.py` |

### 关系约束
- 01–05 是 **Partner 的兼容 ID**，不是能力执行器。每个 Partner 都具备项目推进、主动学习、自进化能力。
- 专长（expertise）只影响**默认建议**，不能改写用户明确指定的身份。
- 项目有默认负责人（`PROJECT_TO_INSTANCE`），但**任务执行身份 = 明确指定的 Partner**；默认负责人不覆盖指定身份。
- Worker 领取任务不改变 Partner 身份；子 Flow 默认继承身份、项目、权限、预算与回复上下文。

## 2. 字段映射与兼容

| 旧字段 | 旧语义（收敛前） | 新语义（收敛后） | 兼容 |
|--------|------------------|------------------|------|
| `instance_id` / `persona_hint` | 能力执行器编号 | **Partner 身份**（兼容 ID 或可读名称） | 保留 01–05 原值 |
| `assigned_instance` | 被路由到的执行器 | **任务执行身份** = 明确指定的 Partner | 不变 |
| `origin_instance` | 入站实例 | **入站渠道身份** | 不变 |
| `intake_instance_id` | 入站实例 | **入站渠道身份** | 不变 |
| `PROJECT_TO_INSTANCE` | 项目→固定执行器硬绑定 | 项目→**默认负责人建议** | 保留映射，语义降级为建议 |
| `instance_id`（intent context） | 项目默认执行器 | `project_default_owner`（建议）+ `executing_partner`（指定身份） | 保留 `instance_id` 作兼容别名 |

### 兼容期限
- 01–05 兼容 ID **长期保留**（jobs.db、instances/、bot binding 均以其为键）。
- 可读名称仅作解析别名，不写入状态键（避免历史数据键漂移）。

### 迁移方式
- **不追溯改写**历史任务的实际执行身份（上轮 job_9120c0f42d7a4b83 实际是 02、job_2990a941b88e4fcc 实际是 04，保留原样）。
- 新任务：`orchestrator` 入口 `resolve_partner(persona_hint)` → 规范 ID → 后续所有身份字段统一用规范 ID。
- 身份纳入幂等（fingerprint 含 instance）、授权（subject_allowed_instances）、记忆查询与产物访问边界。

## 3. 身份不串用的保证
- `assigned = persona_hint`（明确指定），intent flow 只决定 `dispatch_target`（项目），不改 `assigned`。
- `_project_intent_context` 显式拆分 `project_default_owner` 与 `executing_partner`。
- 验证：`job_e4542e288dd04191`（明确指定 01 推进 molecular_generation）的 assigned/origin/intake/persona_hint 全部 = 01。

## 4. 自进化作用域分层
- **Partner 级**：个人提示词、习惯、记忆策略、工具偏好。
- **项目级**：领域方法、工作流、项目知识。
- **系统级**：共享 Event、索引、调度器、公共代码（必须隔离运行，经统一发布门）。

候选/实验/决策/发布/回滚记录明确作用域；Partner/项目级改进不写全局默认；系统级候选隔离运行。
