# Partner 全景架构蓝图（Architecture Map）

> **状态**：本蓝图是 partner 自进化可读可改的架构基准文档。partner 在自进化、
> 主动学习、迭代时应当读取本文件及其引用的模块说明，依据本蓝图判断
> "某能力属于哪个模块、该放哪里、该用什么接口"。本文件在 docs/ 目录，
> 随仓库演进，任何组织调整必须先更新本文件再动代码。
> 最后更新：2026-10-10

## 0. 设计原则

1. **大模块聚合，不小而散**：能力按家族聚合成大模块，每个大模块 =
   `包（引擎层） + 事件族（events/） + flow 族（event_flows/） + 契约文档（docs/） + 存储（share/mind/ 或 workspace state）`。
2. **物理先保留，逻辑聚合**：为避免大爆炸重构破坏既有引用，散件先保留物理位置，
   通过统一出口（聚合命名空间）与统一接口接线；后续再按文档逐步物理归位。
3. **一切能被 LLM 使用**：模块的"用" = 上下文注入（recall 进 prompt）+ 提示词结构。
   每个大模块必须定义自己的 写入契约 / 读取注入 / 升级判断 三套提示词结构。
4. **可审计**：任何记录必须有 evidence_refs；任何升级必须有验证证据；任何消息/PDF 面向用户。

## 1. 五层全景

```
L0 底座（基础设施）
   event_fabric(事件账本) · event_flows(flow目录) · events(事件定义池) · runtime(实例执行)
   llm/model_services/ollama_pool(模型通道) · sandbox(隔离执行) · index(统一索引)
   state/workspace/data/utils/api_log/journal

L1 通道（对外通信/发消息机制）
   adapters(QQ/Web/DirectAPI) · dialogue(对话/出站策略) · msg_queue(跨实例队列)
   identity(身份绑定) · interfaces(消息契约) · presentation(消息/PDF呈现) · web(HTTP API) · locales

L2 实例/应用
   application(意图路由/服务边界) · core · core_v1(含 jev 适配器) · agents · cli
   tasks · operations · monitoring · planner · projects · improvement

L3 领域（业务域）
   domain · bioinformatics(生信工具) · bioscience(BioNeMo) · research · curation(论文策展)

L4 认知学习模块（记忆/经验 + 学习/探索 合并）
   ── 记忆/经验 ──
   memory(分层记忆 + 笔记库 notes: 习惯/经验/成长/pending/insight/lesson/belief/preference)
   experience_engine(经验引导引擎) · procedural_memory(程序性记忆) · observe(先例库)
   ── 学习/探索 ──
   learn(主动学习) · curiosity(好奇心) · knowledge · world_model(世界模型) · cognition(认知建模)
   curation(论文策展) · 8 个预留能力位(cross-pollination/deep-analysis/exploration/
   idea-exploration/literature-deep-dive/method-learning/project-health-check/synthesis-review)
   ── 外部资料通道 ──
   runtime/source_evidence · scripts/browser/win_fetch(登录态浏览器抓取)

L5 进化治理模块（自进化 + 治理/质量 合并）
   ── 自进化 ──
   evolution(已聚合 benchmark+test+自进化的监督闭环: autonomous_evolution 3.3.0)
   ── 治理/质量 ──
   benchmark(基准) · evaluation(验收评估) · goal(验收标准) · context(上下文分层规则)
   governance(策略: experience_policy/user_experience) · commitment(承诺内核) · rules(规则层)
```

## 2. 大模块的组成形式（有 event、有 md 怎么组织）

每个大模块统一五层结构：

| 层 | 内容 | 例子（L4 认知学习模块） |
|---|---|---|
| 存储层 | JSONL/SQLite/MD 数据 | `share/mind/notes/notes.jsonl`（pending/insight/lesson/habit/growth...） |
| 事件层 | 统一事件注册进 catalog | `notes.recall` / `notes.judge` / `notes.promote`、`memory.*` |
| 流程层 | event_flows 的 flow 组装 | content_read_reply / learning / 各探索 flow |
| 引擎层 | 包内 service/engine | `memory/notes.py`、`evolution/experience_engine.py`、`curiosity/curiosity_engine.py` |
| 契约层 | docs 文档 | 本文档 + 各事件 EVENT.md + 提示词结构 md |

**docs 与代码的关系**：docs 是本模块的契约与蓝图，partner 自进化可直接读取；
代码实现必须与 docs 一致，文档变更先于代码变更。

## 3. 统一上下文注入机制（让模块"用起来"）

所有大模块的"使用"统一走上下文注入：

1. flow 启动时（intent 解析后）`notes.recall` 按语义召回相关笔记 + open pending，
   写入 `run_context['note_injection']`。
2. `_llm.call_model` 统一钩子：prompt 前自动插入【长期笔记参考】段
   （按 purpose 过滤相关度 + token 预算控制），所有 LLM 节点自动携带。
3. 外部资料读完（synthesize 后）`notes.judge`：每条提炼点三分类
   `action_now`（落地）/ `record_note`（入库）/ `dismiss`（丢弃+理由）。
4. 终态/周期 `notes.promote` 扫描：证据积累解锁 pending → 升级或关闭。

提示词结构三件套（每个模块必须定义）：
- 写入契约：`{decision, note_type, content, confidence, gap, trigger_signal, evidence_refs, reason}`
- 读取注入：任务描述 + 相关记录列表 + "请判断怎么用/能否解决 pending/是否新增"
- 升级判断：新证据 + 现有记录 → `promote/dismiss + 理由`

硬约束（写入所有提示词）：
- 逐条精读正文，禁止凭标题猜；区分 事实/观点/可借鉴方法
- 不确定一律 record_note 且填 gap，不硬改不硬激活
- 不把一次成功变永久能力；不把用户偏好当业务事实
- 每条必须有 evidence_refs，否则拒绝写入

## 4. 笔记库（L4 核心）：统一记录 + 类型注册表

存储：`partner_workspace/share/mind/notes/notes.jsonl`（append-only，每条带 type）。
类型注册表（可无限扩展）：

| type | 含义 | 写入要求 | 升级路径 |
|---|---|---|---|
| observation | 运行观察 | 自动投影 | — |
| lesson | 可迁移教训 | 证据 | 激活 |
| habit | 行动习惯 | ≥2 flow 验证 | active |
| growth | 持久成长 | 真实改善+匹配实验 | confirmed |
| belief | 项目信念 | 证据修订 | confirmed |
| preference | 用户偏好 | — | — |
| pending | 待定改进/学习候补 | 必填 gap+trigger_signal | promote→落地 |
| insight | 外部资料提炼想法 | 必填 source | promote→lesson/落地 |
| issue_note | 运行问题记录 | 与 docs/temp.md 互链 | 修复后 resolved |
| user_insight | 用户交流洞察 | — | — |

统一记录骨架：`{id, type, status, content, confidence, source, evidence_refs,
gap?, trigger_signal?, related_problem_ref?, attempts[], created_at, updated_at}`

## 5. 目标目录规划（有序化，逐步物理归位）

**当前阶段**：物理保留 + 统一出口。已落地的组织动作：
- `partner/memory/`：笔记库主目录（notes.py 存储/校验/recall/judge/promote）
- `partner/events/notes.py`：笔记三事件（recall/judge/promote），注册进 catalog
- `partner/events/_llm.py`：上下文注入钩子
- `partner/events/` 下 8 个预留能力位（EVENT.md）：作为 L4 学习/探索族的契约占位保留
- `partner/mind/`：标记 legacy（保留但不接执行）

**后续物理归位计划**（按 L4/L5 逐步，每次先更新本文档）：
- L4：memory + learn + curiosity + knowledge + world_model + cognition + curation + observe
  → 收敛命名空间 `partner/mind_lab/`（聚合出口），内部按 记忆/学习/探索/外部资料 分目录
- L5：evolution + benchmark + evaluation + goal + context + governance + commitment + rules
  → 收敛命名空间 `partner/evolution_core/`（聚合出口），内部按 自进化/基准/治理/质量 分目录
- 领域散件（research/curation 等领域相关）归 L3，不进 L4/L5

## 6. 与 partner_workspace 的关系

- 笔记/记忆/经验存储：`partner_workspace/share/mind/`（跨实例共享层）
- 实例态：`partner_workspace/instances/<id>/`（不共享）
- 运行产物：`partner_workspace/state/run_logs/`、`state/event_runtime/work/`
- 索引：`partner_workspace/index/`（jobs/历史/文档/代码/记忆/外部来源统一索引）
- 配置：`partner_workspace/config/`（api.json 模型、event_extensions）

## 7. 自进化使用本蓝图的约定

- 自进化发现"能力散落/未接线/重复实现"时 → 更新本文档的映射与规划，再动代码
- 自进化新增能力时 → 按"大模块五层"落位（存储/事件/flow/引擎/契约），禁止新增孤立散件
- 自进化修改接口时 → 先改本文档 + 相关 EVENT.md/提示词 md，再改代码，保持文档纪律
