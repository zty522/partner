# Partner 代码结构与文件夹说明

## 2026-09-01 完成信号与持续 RL Campaign 新增核心

- `partner/governance/completion_signal.py`：Task 权威终态的 durable JSONL 与 workspace 隔离 named FIFO。
- `partner/governance/continuous_rl_campaign.py`：04/05 多主题 matched WorkItem、严格 arm 顺序、真实日期补窗，
  以及 QQ 故障时不计 delivery 的 local-observation 降级。
- `partner/governance/readiness_activation.py`：统一 production readiness 复审；只有全门通过才按 Event-first
  promotion/activation，任一门阻断则不改 control policy。
- `scripts/campaigns/run_event_driven_policy_campaign.py`：7 天双槽实验入口；终态即 reconcile/dispatch，30 秒仅作 watchdog。
- `scripts/campaigns/partner_campaign.py`：通用 Campaign runner 同样接入终态信号。
- `partner/harness_core/task_instance.py`：最终 done/failed 发信号；batch-plan 中间 done 不提前唤醒。
- `partner/mind/harness.py`：有界 `execute_candidate` 与无 LLM 的 baseline `select_context` 内联，避免 worker
  pool 饥饿；外部生成 Event 仍走受控 Agent 适配器。
- `scripts/run_research_adoption_downstream_experiment.py`：MiniMax 结果写入稳定治理目录，失败重试带诊断约束。

生产 `manual_stable` 没有改成默认 Campaign；当前 Campaign 只来自用户显式授权。

## 2026-08-30 世界模型与长时域控制新增核心

- `partner/governance/long_horizon_loop.py`：从持久 WorkItem 归约项目、学习、Candidate 验证和 WAIT 相位。
- `partner/governance/campaign.py`：只调度同 Campaign、双 Event 合同 ready 的 Candidate bounded experiment。
- `partner/cognition/world_model/`：正式假设库、联想记忆、概率证据、主动选点、Event 账本和可替换 provider。
- `partner/cognition/world_model/providers.py`：Library 与小型 trainable Transformer HypothesisProvider。
- `partner/cognition/world_model/benchmark.py`：周期/衰减/阈值三个冻结 shadow 领域。
- `partner/v2/world_model_events.py`：baseline、Candidate 和 matched evaluation 原子 Event。
- `partner/governance/research_learning.py`：真实源码/论文指纹、VOI 选择、证据摘录、belief posterior 与
  shadow-only matched experiment。
- `partner/governance/research_adoption.py`：多源证据采用硬门、受保护 Receipt、同项目奖励轨迹检索与
  预算化 shadow context Candidate。
- `partner/v2/research_learning_events.py`：四个 research-active-learning 的 Event-first 原子包装。
- `scripts/run_research_adoption_real_project_experiment.py`：01–05 真实项目冻结快照的 baseline/candidate
  隔离执行、硬门评价与 inconclusive Policy 记录。
- `partner/learn/bdk_function_pool.py`、`bdk_constraints.py`：孵化后迁入的 Partner-owned 数值兼容器官。

Partner runtime 不再从 `~/partner_test` import；孵化区仅保留历史证据。

## 2026-08-29 Event-first 新增核心

- `partner/governance/evolution_events.py`：Issue/Candidate/执行/Experiment/Policy 的 hash-linked 事件账本。
- `partner/governance/candidate_execution.py`：Candidate 执行合同、实例/生产硬门和执行幂等边界。
- `partner/v2/candidate_events.py`：`execute_candidate` 原子 Event；只转发到代码内白名单 handler。
- `partner/v2/targetdiff_bdk_events.py`：BDK FunctionPool 的可选数值模型 Event，不是 Agent 全局底层。
- `scripts/run_bdk_event_first_experiment.py`：真实数据上的 sklearn Event 与 BDK Candidate 匹配实验编排器。

这些模块不创建“Skill 旁路”。Event 仍是唯一运行入口，Candidate 只是 Event 策略的版本化待验证制品。

## 代码仓库 (`~/partner/`)

```
partner/
├── partner/                         ← 核心 Python 包
│   ├── __main__.py                  ← 入口: CLI 解析、实例启动、QQ bridge
│   │
│   ├── mind/                        ← 事件循环与任务执行引擎
│   │   ├── executor.py              ← 核心执行器 (500KB): batch_plan 流程、LLM_CHECK、迭代、自愈钩子
│   │   ├── harness.py               ← Harness 调度: 步骤执行、依赖解析、agent 调用
│   │   ├── dispatcher.py            ← Agent 任务分发
│   │   └── research_loop.py         ← 任务完成后的证据归档、协议续跑与停止门控
│   │
│   ├── core/                        ← 核心引擎
│   │   ├── delivery_queue.py        ← 历史交付记录辅助（不代表真实发送确认）
│   │   ├── user_message_audit.py    ← 用户文本 attempt/ACK/failure 与跨重启限域去重账本
│   │   └── interaction_orchestrator.py ← 交互编排
│   │
│   ├── planner/                     ← 计划生成
│   │   └── prompt_builder.py        ← batch_plan prompt 构建: 上下文注入、习惯、规则、经验
│   │
│   ├── adapters/                    ← LLM 适配器
│   │   └── direct_api.py            ← MiniMax-M3 默认 DirectAPI；显式 provider、模型/超时与脱敏审计，无隐式 DeepSeek fallback
│   │
│   ├── evolution/                   ← 自进化模块
│   │   ├── self_heal.py             ← 自愈引擎 v2 (365行): Skill Bank + SESA 风格提取
│   │   ├── self_evolve_engine.py    ← 自进化主循环: 搜索→分析→方案→执行→评估
│   │   ├── evolution_db.py          ← 进化数据库
│   │   ├── skill_evolver.py         ← 技能进化: 创建→检测→改进
│   │   ├── self_description.py      ← 自描述: 输出当前架构结构化 JSON
│   │   ├── architecture_mapper.py   ← 架构映射: 分析外部架构→差距分析
│   │   ├── architecture_improver.py ← 架构改进: 执行 config/code/prompt 修改
│   │   ├── self_review.py           ← 能力盘点/缺口检测: 关键词 token 匹配（修复误报）
│   │   ├── gap_discovery.py         ← 缺口发现（外部工具对比）
│   │   ├── gap_filler.py            ← C3 自动补缺: 工具检测(detect_tool) + 自动下载 + 记录
│   │   └── evaluator.py             ← C1 质量评估器(0-100) + C2 失败反思库 + C4 技能卡片
│   │
│   ├── governance/                  ← 可验证的项目/进化/上下文治理
│   │   ├── models.py                ← 七类结构化记录及跨字段不变量
│   │   ├── storage.py               ← 原子 JSON、JSONL 与项目治理目录
│   │   ├── context_selector.py      ← L0-L4、预算、来源与确定性 fallback
│   │   ├── project_loop.py          ← Receipt、NextAction 与真实 queue ack
│   │   ├── evolution_loop.py        ← Issue、Experiment、promotion/rollback gate
│   │   ├── evolution_events.py      ← Event-first hash-linked 自进化事实账本
│   │   ├── candidate_execution.py   ← Candidate→白名单 Event 的执行合同与幂等门
│   │   ├── signal_detector.py       ← 运行结果中的高置信问题信号
│   │   ├── scheduler.py             ← 五角色、最多两个活动实例的硬门
│   │   ├── protocols.py             ← 声明式项目协议运行桥
│   │   ├── campaign_models.py       ← Campaign/WorkItem/Lease/Report 契约
│   │   ├── campaign_storage.py      ← Campaign 持久状态与 runner lock
│   │   ├── campaign.py              ← 长期控制器、恢复、预算、最终治理回收、watchdog、报告
│   │   ├── completion_signal.py     ← Task 最终终态账本与 named-FIFO 即时唤醒
│   │   ├── continuous_rl_campaign.py ← 04/05 多主题 matched 工作负载与真实日期窗口
│   │   ├── readiness_activation.py  ← 全 readiness 门与 Event-first 条件激活
│   │   ├── campaign_runtime.py      ← inbox dispatch、systemd 双槽与 QQ delivery readiness 门
│   │   ├── external_catalog.py      ← 外部资料路径、哈希与采用边界目录
│   │   ├── evidence_archive.py      ← WorkItem 持久证据包、SHA256 与语义结果指纹
│   │   ├── episode_trace.py         ← raw task evidence → Episode Trace v3 + Reward Vector
│   │   ├── cognition_adapter.py     ← 外部/本地认知 bundle 校验、shadow 归档与草案边界
│   │   ├── cognition_mirror.py      ← Episode reducer 后默认关闭、fail-open 的认知旁路镜像
│   │   ├── cognition_context.py     ← Gate C 只读 soft-boost selector 与匹配预检（未接生产）
│   │   ├── candidate_skills.py      ← 版本化 Candidate 制品与 append-only revisions（旧文件名兼容）
│   │   ├── candidate_events.py      ← execute_candidate 原子 Event（无任意代码执行）
│   │   ├── targetdiff_bdk_events.py ← sklearn 匹配基线与 BDK FunctionPool 数值 Event
│   │   ├── strategy_space.py        ← 六类 baseline/candidate 决策目录
│   │   ├── shadow_replay.py         ← baseline 投影与真实 canary 分离评估
│   │   ├── shadow_evolution.py      ← 失败聚类与 shadow Experiment（不改生产）
│   │   ├── manual_runtime.py        ← Receipt、truth audit、trajectory 终态治理
│   │   ├── continuation.py          ← 业务结果到可执行 Receipt NextAction
│   │   ├── policy_control.py            ← baseline/candidate 选择、评价与控制策略
│   │   └── experience_policy.py          ← v2 业务奖励轨迹与离线候选策略
│   ├── protocols/                   ← 01/02 阶段转换 JSON（代码包内资源）
│   │
│   ├── agents/                      ← Agent 框架
│   │   ├── dispatcher.py            ← Agent 分发器
│   │   ├── registry.py              ← Agent 注册表
│   │   ├── preflight.py             ← 预检: conda env、依赖
│   │   ├── manifest.py              ← Manifest 解析
│   │   ├── server.py                ← Agent 服务管理
│   │   ├── manifests/               ← agent manifest JSON (18个: 健康14 + 未安装4)
│   │   │   └── _stubs_archive/      ← 324 个无端点的 stub (已归档)
│   │   └── wrappers/                ← wrapper 脚本
│   │       ├── pocketflow_wrapper.py ← PocketFlow: 启动 + 结果解析 + 进度跟踪
│   │       ├── cytobridge_wrapper.py ← CytoBridge: 启动 + 结果解析 + 进度跟踪
│   │       ├── enrichment_wrapper.py ← 通路富集 (gseapy/Enrichr, cytobridge env)
│   │       ├── plink_wrapper.py      ← GWAS 关联分析 (PLINK 1.9)
│   │       ├── iqtree_wrapper.py     ← 系统发育建树 (IQ-TREE 2.4)
│   │       ├── bcftools_wrapper.py   ← 变异位点分析 (bcftools 1.19)
│   │       └── diffexp_wrapper.py    ← 单细胞差异表达 (scanpy rank_genes_groups)
│   │
│   ├── v2/                          ← v2 扩展模块 (感知/操控/外循环)
│   │   ├── perception.py            ← 截图(pyautogui/mss/PowerShell)、OCR(pytesseract/Windows OCR)、硬件信息
│   │   ├── control.py               ← 鼠标、键盘、剪贴板、Windows GUI(pywinauto)
│   │   ├── browser.py               ← Playwright 自动化、可见置前、小红书事务、逐步视觉回执
│   │   ├── browser_worker.py        ← 独立 systemd 浏览器 worker 与健康/关闭协议
│   │   ├── media.py                 ← 图表(matplotlib)、截图标注(PIL)、视觉报告(reportlab)
│   │   ├── video.py                 ← 帧截取(opencv)、场景检测、ASR(whisper)
│   │   ├── multimodal.py            ← 网页获取(bs4)、视觉分析(Ollama llava)、对比、生成
│   │   ├── outer_loop.py            ← GitHub 搜索、DuckDuckGo 搜索、知识记录
│   │   ├── loop_engine.py           ← 目标解析、滚动规划、缺口检测、暂停恢复
│   │   ├── capability_events.py     ← 能力盘点/学习计划事件 (capability_inventory)
│   │   ├── gap_events.py            ← ensure_tool 事件 (C3: 工具保障)
│   │   ├── vision_events.py         ← read_image 事件 (qwen VL 读图核查)
│   │   ├── push_events.py           ← 文字/文件真实 callback 交付、回执和去重
│   │   ├── pdf_events.py            ← 中文详细 PDF 生成与内容质量门
│   │   ├── molecular_events.py      ← 候选分子生成与基础评估
│   │   ├── molecular_diversity_events.py ← 骨架和指纹多样性评估
│   │   ├── molecular_iteration_events.py ← SA/随机基线与 QED/SA 多目标迭代
│   │   ├── governance_events.py     ← 上下文、项目收据、问题与进化实验事件
│   │   ├── campaign_events.py       ← Campaign 创建、状态、WorkItem 和暂停/取消
│   │   ├── campaign_governance_events.py ← 03/04/05 确定性审计、外部学习与 RL 事件
│   │   ├── execution_iteration_events.py ← Sprint 11 五实例源码/运行/分析执行切片
│   │   ├── targetdiff_project_events.py ← Sprint 12 TargetDiff 分组防泄漏与方法决策主线
│   │   ├── targetdiff_provenance_events.py ← Sprint 12 字段来源与官方 split 合同审计
│   │   └── targetdiff_continuous_events.py ← Sprint 12 Stage 9–13 与 Receipt handoff 强制门
│   │
│   ├── state/                       ← 状态管理
│   │   ├── config.py                ← 配置解析: 统一 config_root
│   │   └── ...
│   │
│   ├── workspace/                   ← 工作区路径
│   │   └── workspace_layout.py      ← 路径解析: workspace_root, outgoing_dir, instance_dir
│   │
│   ├── tools/                       ← 工具模块
│   │   ├── run_log.py               ← 代码运行日志 (code_runs.jsonl, execute_code/run_command)
│   │   └── direct_ops.py            ← 直接操作 (capture.ps1 截图等)
│   │
│   ├── skills/                      ← 技能模块
│   │   └── external_agent_skills.py ← 外部 agent 调用: _atomic_execute_skill, dispatch
│   │
│   ├── monitoring/                  ← 运行控制与监控辅助
│   │   └── run_control.py           ← 持久化 pause/resume 状态
│   └── benchmark/                   ← Benchmark 评估框架
│       ├── protocols/               ← 协议: literature_review, data_analysis
│       ├── harness_integration.py    ← Harness 执行引擎
│       └── learning_integration.py   ← 结果 → learning.db
│
├── shells/                          ← QQ Bot 前端（QQ Official WebSocket bridge）
│   └── frontend/qq_bot/
│       └── qq_official_bridge.py    ← QQ Bridge: WebSocket 连接、消息收发
│
├── docs/                            ← 文档
│   ├── catalog.yaml                 ← 分级加载的机器目录
│   ├── contracts/                   ← 治理 JSON Schema
│   ├── architecture/                ← 当前状态机和知识架构
│   ├── handoff/                     ← 后续模型接手约束
│   ├── operations/ + decisions/     ← 长跑运维手册与 ADR
│   ├── playbooks/ + projects/       ← 操作经验与项目事实
│   ├── sprint1_基础架构.md ~ sprint10_严格测试.md
│   ├── external_learning.md         ← 外部知识借鉴记录
│   ├── partner_code.md              ← 本文件
│   └── skill.md                     ← Agent 功能总览
│
├── scripts/campaigns/partner_campaign.py      ← Campaign CLI/后台 runner
├── scripts/governance/partner_policy_update.py     ← 指定 Campaign 的离线轨迹/候选策略重算
├── scripts/governance/partner_episode_reduce.py ← task raw evidence → Episode Trace v3 离线归约
├── scripts/governance/partner_shadow_evolution.py ← 只读 Episode 聚类并建立 shadow candidate
├── scripts/campaigns/simulate_campaign_soak.py ← 隔离 fake-clock 长跑模拟
├── benchmark/                           ← 测试代码
└── third_party/                     ← 第三方依赖
```

`partner/v2/continuous_project_events.py` 提供 01–04 的有限业务推进链；
`targetdiff_official_split_events.py` 新增 calibration 与 error-slice 分析。

`partner/governance/user_experience.py` 定义 Campaign 三阶段用户消息、项目里程碑、文件送达归一化和回执硬门；`partner/v2/domain_reports.py` 按 01/03/04 领域生成报告正文。`partner/v2/pdf_events.py` 只提供统一排版基础，不决定业务章节。

---

## 工作区 (`~/partner_workspace/`)

```
partner_workspace/
├── config/                          ← 全局配置（唯一配置位置，实例级不保留 config）
│   ├── qq_config.json               ← QQ Bot 配置（含 instance_id 隔离）
│   ├── api.json                     ← API 凭证统一管理（deepseek=对话, qwen=图片）
│   ├── external_calls.yaml          ← 外部调用超时: planner/semantic repair 180s, classify 45s
│   ├── routing_rules.yaml           ← 消息路由规则
│   ├── global_config.json           ← 实例注册表
│   ├── partner_config.json          ← Partner 主配置
│   └── agents/                      ← agent manifest
│
├── share/                           ← 共享数据（原 shared_* 收拢于此）
│   ├── knowledge/                   ← 累积知识库（每实例 latest/ + 轮次版本）
│   ├── mind/                        ← 跨实例记忆（habits.json 等）
│   ├── projects/                    ← 研究项目池（registry.json + .lock）
│   │   ├── SP140/                   ← SP140 蛋白项目
│   │   ├── molgen_exploration/      ← 分子生成探索
│   │   └── _legacy_instances/       ← 实例级残留项目归档
│   └── _legacy_config/              ← 旧实例 config/ 归档（历史数据不丢）
│
├── instances/                       ← 实例目录（只保留运行时隔离状态）
│   ├── 01/ 02/ 03/                  ← 当前暂停，保留手动能力与历史状态
│   └── 04/ 05/                      ← 当前受控双槽：文献学习 / 离线自进化审计
│       ├── state/                   ← 实例运行状态（隔离）
│       │   ├── desktop_inbox.jsonl  ← 任务注入入口（实例级，poller 只读这里）
│       │   ├── active_plan.json     ← 当前活动计划
│       │   ├── delivery_queue.jsonl ← 推送队列
│       │   ├── agent_sessions/      ← Hermes 会话
│       │   └── logs/                ← hermes_chat, agent_runs
│       ├── dialogue/                ← 每日 QQ 对话日志
│       ├── system/                  ← hermes_work 等运行时
│       ├── partner_data/            ← 实例学习库（活跃；systemd 未设 PARTNER_DATA_DIR 时在用）
│       ├── ooda_data/               ← OODA 循环数据
│       ├── projects/                ← 实例级项目（遗留）
│       ├── qq_config.json           ← 实例 QQ 配置（fallback）
│       ├── instance.pid
│       └── partner.log
│
├── external/                        ← 外部工具与代码库
│   ├── PocketFlow/                  ← 分子生成
│   ├── CytoBridge/                  ← 单细胞轨迹推断
│   ├── SESA-Self-Evolving-Search-Agents-master/ ← 自进化参考
│   ├── AI2BMD/                      ← AI 分子动力学
│   ├── ViSNet/                      ← 等变图神经网络
│   ├── amber/                       ← Amber MD 套件
│   ├── mmpbsa/                      ← 结合能计算
│   ├── Biomni-main/                 ← Bio 基础模型
│   ├── Aether/                      ← 世界模型
│   └── literature/                  ← 论文 PDF
│
├── partner_data/                    ← 全局数据（PARTNER_DATA_DIR）
│   ├── learning.db                  ← 学习/进化数据库
│   ├── skills_registry.db           ← 技能注册表
│   └── capabilities.md              ← 能力盘点
│
├── conversations/                   ← 每轮流水线快照
├── state/                           ← 全局状态（screenshots、logs）
│   ├── instance_scheduler.json      ← 双槽调度真相源
│   └── logs/
│       └── api_calls.jsonl          ← API 调用日志（deepseek/qwen 成功失败）
└── files/                           ← 共享文件（uploads/incoming/outgoing）
```

---

Campaign 目录在 portfolio profile 下新增 `portfolio_state.json`，记录五项目输入指纹、等待原因与最后派发版本；详细合同见 `docs/architecture/project_portfolio.md`。

`partner/governance/episode_trace.py` 保存 raw 引用、构建 model/tool/artifact/delivery 图并计算六维奖励；
`partner/governance/cognition_mirror.py` 将完成后的权威 Episode 确定性映射为两事件哈希链；它由
`runtime.cognition_shadow_mirror` 显式开启，默认不运行，失败不影响任务且不注册 Candidate；
`partner/governance/cognition_adapter.py` 验证来源身份与否定权限位，只归档 shadow bundle；
`partner/governance/cognition_context.py` 仅供 Gate C 离线/显式 shadow 实验，复用 `context_selector.py`，
不被 planner/executor 导入；
`partner/governance/shadow_evolution.py` 只建立候选实验，不能写生产控制策略；
`partner/governance/shadow_replay.py` 通过 trajectory marker 区分历史 baseline 与真实 candidate canary。

`partner/governance/research_adoption.py` 将经核验的 code/paper/local evidence 编译成受预算约束的上下文
Candidate；`partner/governance/research_downstream.py` 提供三类冻结下游任务、独立评价、外发脱敏和本地
typed-evidence consumer；`scripts/run_research_adoption_downstream_experiment.py` 只运行 shadow 配对并验证
项目/Receipt 不变，不写生产策略。

*最后更新: 2026-08-31（多源证据 Candidate 与下游 Agent shadow 对照）*
