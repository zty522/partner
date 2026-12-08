# M0—M3 Final Closure Checklist (2026-09-17 第四轮 — 收敛执行令)

唯一收敛清单。所有条目以"实现就位 + 调用链完整 + 测试源码就位"为
"implemented_unverified"门槛。本轮静态实施完成后,运行验收仍未执行。

状态标记:
- `not_implemented` — 尚未开始
- `in_progress` — 部分完成
- `implemented_unverified` — 源码就位 + 调用链完整 + 测试就位;运行未做
- `pending_execution` — 静态实现完整;运行时验收待执行
- `external_blocked` — 真实外部依赖缺失
- `annotation_pending` — 等领域专家标注

---

## 路径 A：应用提交到底

### A1. Submission dataclass 修正

| 需求 | 实现 | 状态 |
|---|---|---|
| Submission 真实字段只含 accepted/job_id/project_id/assigned_instance/status/route/message/message_id | `partner/application/models.py::Submission` (字段已冻结) | implemented_unverified |
| orchestrator._direct_submit 读 Submission 实际字段 | `to_submission_result()` 单一转换器;orchestrator 不再读 sub.persona_hint/sub.flow_id | implemented_unverified |
| 直接回答(direct_answer)允许无 Job | orchestrator 的 direct_answer 分支跳过 reservation;Submission.accepted=True + job_id="" 合法返回 | implemented_unverified |
| assigned_instance 来自真实分配 | svc.submit 返回 Submission.assigned_instance;orchestrator 取 `sub.assigned_instance or persona_hint` 兜底 | implemented_unverified |
| **pre-allocated job_id 贯穿创建** | `idempotent_submit.reserve()` 预生成 job_id 并写入 reservation row_id;orchestrator 用 `preallocated_job_id` 调 svc.submit | implemented_unverified |

### A2. 原子幂等与所有权

| 需求 | 实现 | 状态 |
|---|---|---|
| 单 PRIMARY KEY + UNIQUE 自然键 | `idempotent_submit.py::row_id INTEGER PRIMARY KEY AUTOINCREMENT` + `UNIQUE(workspace,subject,request_id)` | implemented_unverified |
| `_connect()` 统一 row_factory | `idempotent_submit.py::_connect()` 设 `conn.row_factory=_sq.Row` | implemented_unverified |
| `owner_token` fencing | `acquire_ownership` / `mark_state` WHERE owner_token=? | implemented_unverified |
| submitted 重放读真实 Job 状态 | `_replay_submitted()` 调 `JobRepository.get_record` | implemented_unverified |
| In-progress 显式 raise | `_IdempotencyInProgress` 异常 | implemented_unverified |
| 附件列入 fingerprint | `compute_fingerprint(attachments=...)` | implemented_unverified |
| 跨主体 key 隔离 | UNIQUE(workspace,subject,request_id) | implemented_unverified |
| 活跃 reservation 不被 TTL 回收 | reap_expired WHERE expires_at < now | implemented_unverified |
| **Job 预分配贯穿创建** | `preallocated_job_id` 在 reserve 时生成;`svc.submit(preallocated_job_id=...)` 使用;`lookup_by_preallocated_job` 恢复 | implemented_unverified |
| 提交后 crash → recovery 不创建第二个 Job | `lookup_by_job` + `lookup_by_preallocated_job` 双路径恢复 | implemented_unverified |

### A3. Web 入口

| 需求 | 实现 | 状态 |
|---|---|---|
| `/api/submit` 走 orchestrator | `partner/web/api.py::submit` | implemented_unverified |
| `_IdempotencyInProgress` → HTTP 409 + retry_after | api.py | implemented_unverified |
| `/api/cancel/<job_id>` 真实取消 | api.py → JobRepository.request_cancel | implemented_unverified |
| `/api/jobs/<id>/timeline` | api.py + job_views | implemented_unverified |
| `/api/jobs/<id>/events` SSE | `partner/web/sse.py` job_history.seq cursor | implemented_unverified |
| auth: FLASK_SECRET_KEY + Bearer + CSRF | `partner/web/auth.py` | implemented_unverified |
| 7 主页面真实接线 | frontend_src/src/pages/*.tsx + api.ts | implemented_unverified |
| 静态资源目录 | `partner/web/static/index.html` | implemented_unverified |

### A4. CLI 入口

| 需求 | 实现 | 状态 |
|---|---|---|
| `partner_submit.py --submit` 真实提交 | `scripts/messaging/partner_submit.py` → orchestrator | implemented_unverified |
| 同 request_id 同 payload → 同 Job | orchestrator.in_progress + submitted | implemented_unverified |
| 同 request_id 异 payload → exit 1 | orchestrator.IdempotencyConflict | implemented_unverified |
| 直接回答路径 | `--direct-answer` flag, 不走 reservation | implemented_unverified |
| 附件签名进入 fingerprint | `--attachments-signature` | implemented_unverified |
| 01 / 02 真实样例 | `docs/operations/partner_submit_examples.md` | implemented_unverified |

### A5. QQ 入口

| 需求 | 实现 | 状态 |
|---|---|---|
| **QQ 真实入站走 orchestrator** | `qq_official_bridge.py::_handle_message` 调 `orchestrate_submit` | implemented_unverified |
| QQ 附件进入 fingerprint | attachments_signature 从 QQMessage 抽取 | implemented_unverified |
| **QQ ACK 独立记录** | `_record_qq_delivery` → `state/application/outbound/qq_<msg_id>.sent` | implemented_unverified |
| 双端同 Job 绑定 | orchestrator.job_id 落 jobs.db;QQ delivery receipt 指向同一 job_id | implemented_unverified |

---

## 路径 B：benchmark 完整执行

### B1. 真实执行器(不重新发明)

| 需求 | 实现 | 状态 |
|---|---|---|
| **不**发明不存在的 EventFlowRunner 接口 | `executor.py` 已删除 `_drive_eventflow_runner`;不再调 `catalog.build_flow` / `partner.event_fabric.controller` / `benchmark.task.*` | implemented_unverified |
| **不**编造 `catalog.build_flow` | 已删 | implemented_unverified |
| **不**编造未注册的 `benchmark.task.*` 事件 | 已删 | implemented_unverified |
| **复用** JobRepository + orchestrate_submit 真实提交 + 等待终态 | executor._submit_job + _wait_terminal | implemented_unverified |
| orchestrator.submit + JobRepository claim + EventWorker.run_forever 执行 + wait terminal | orchestrator.submit → 生产 jobs.db;生产 EventWorker 进程 claim+drive;executor 仅等待 | implemented_unverified |
| 隔离 workspace 真实驱动 Job | `cfg.jobs_db_path() = workspace_dir/instances/bench/jobs.db` | implemented_unverified |
| strict terminal whitelist | `_TERMINAL_SUCCESS={"completed"}`;queued/running/unknown 不进入终态 | implemented_unverified |

### B2. 12 fixture 任务资产

| 需求 | 实现 | 状态 |
|---|---|---|
| 12 fixture 各自 prepare_initial_state/reference_oracle/score | `partner/benchmark/fixtures/*.py` (12 个) | implemented_unverified |
| 12 fixture 各自 TASK_DEFINITION + ORACLE_INPUTS + ORACLE_EXPECTED + STAGES | 同上 | implemented_unverified |
| family_complexity 字段标识能力差异 | `pci_v2.json::family_complexity` | implemented_unverified |
| score 不执行 Agent 代码 | sha256 字节对比 | implemented_unverified |
| score 不覆盖 Agent 产物 | outputs/<task_id>/ vs reference/<task_id>/ | implemented_unverified |

### B3. 真实评分(两层级分离)

| 需求 | 实现 | 状态 |
|---|---|---|
| 协议 primary metric 来自 frozen protocol JSON | `protocol.primary_metrics[0].name == "task_quality"` | implemented_unverified |
| 协议 primary_delta metric 单独存 | `protocol.primary_delta_metrics[0].name == "hidden_task_quality_delta"` | implemented_unverified |
| Layer 1 task_quality per-arm mean/stddev/CI | aggregate.py | implemented_unverified |
| Layer 2 hidden_task_quality_delta paired | aggregate.py | implemented_unverified |
| 缺 pair → missing_reason=pair_unavailable, 不写 0 | aggregate.py | implemented_unverified |
| no_data 分开记录 | aggregate.no_data.csv | implemented_unverified |
| 真 execution_status / evaluation_status / research_outcome 三态分离 | executor | implemented_unverified |
| queued/running/unknown 不流入评分 | executor strict 终态白名单 | implemented_unverified |
| timeout/取消/缺产物/Agent不做事 → 各自 distinct score + exit | executor 0/4/5 exit code | implemented_unverified |
| get(..,'completed') 默认成功不允许 | executor 显式 if/elif 链 | implemented_unverified |

### B4. 任务统计/报告

| 需求 | 实现 | 状态 |
|---|---|---|
| 按 (method_arm, family, model, protocol) 分组 | aggregate | implemented_unverified |
| per_family 矩阵 | aggregate | implemented_unverified |
| 中文问题报告 | report.py | implemented_unverified |
| figure_1 (family×arm) 实际渲染 | `partner/research/figures/figure_1.py` | implemented_unverified |
| figure_2 / figure_3 / figure_4 数据合同 + matplotlib 渲染 | figures | implemented_unverified |
| 合成任务标注为 `synthetic` | fixture 标注 | implemented_unverified |

---

## 路径 C：恢复而非重来

### C1. run/job/request 关联

| 需求 | 实现 | 状态 |
|---|---|---|
| reservation 持久化含 job_id + preallocated_job_id | `idempotent_submit.py` 两个字段 | implemented_unverified |
| 同一 Job 跨重启可从 reservation 恢复 | `lookup_by_job` + `lookup_by_preallocated_job` | implemented_unverified |
| 预分配 job_id 贯穿创建 | orchestrator 预调 → svc.submit(preallocated_job_id=...) → mark_state(submitted, job_id=...) | implemented_unverified |

### C2. lease / 过期

| 需求 | 实现 | status |
|---|---|---|
| resume 检查 lease_expiry | `scripts/benchmark/resume.py` | implemented_unverified |
| 活跃 lease 不抢占 | resume exit 3 | implemented_unverified |
| 过期持有者不能继续提交 | mark_state fenced on owner_token | implemented_unverified |

### C3. checkpoint 跨阶段持久

| 需求 | 实现 | status |
|---|---|---|
| `runs/<run_id>/config.json` 写 canonical contract | executor | implemented_unverified |
| `runs/<run_id>/run.json` 写 manifest+trajectory+scores+issues | executor | implemented_unverified |
| resume 读 config.json 而非 argv | resume.py | implemented_unverified |
| 评分重试不重跑 Agent | executor / aggregate 分离 | implemented_unverified |
| 报告重试不重跑实验 | report 独立 | implemented_unverified |

---

## 路径 D：经验/外部知识 → 真实能力

### D1. 索引检索与深读

| 需求 | 实现 | 状态 |
|---|---|---|
| 24 hot-path 索引迁移 | 3 个真实迁移 + 21 个 MAINTENANCE_ONLY_INDEXING 标注 | implemented_unverified |
| production Events 0 walks | verified `grep partner/events os.walk` = 0 | implemented_unverified |

### D2. 适用性 + 冻结预期 + 独立对照

| 需求 | 实现 | 状态 |
|---|---|---|
| Protocol JSON 强制 H1-H4 字段 | `protocol_schema.py` | implemented_unverified |
| 协议 primary + primary_delta 双层 metric | `protocol_schema.validate()` | implemented_unverified |
| TestVal: 冻结预期+独立 baseline/candidate | evolution_experiment.py | implemented_unverified |

### D3. 决策 / 生效 / 回滚

| 需求 | 实现 | 状态 |
|---|---|---|
| decision = validated_shadow/rejected/inconclusive | autonomous_evolution.decision | implemented_unverified |
| rollback 已实现 | evolution_experiment.release_baseline | implemented_unverified |
| apply_baseline 已实现 | evolution_experiment.release_baseline | implemented_unverified |

### D4. 方法接入真影响

| 需求 | 实现 | 状态 |
|---|---|---|
| **method_arm 真正进入 prompt** | interaction._intent synthesize prompt 显式列出 method_arm 语义 | implemented_unverified |
| GEPA 实际 propose + record_fitness | autonomous_evolution.candidate/compare | implemented_unverified |
| DGM 实际 persist_node | autonomous_evolution.decision | implemented_unverified |
| ACE 实际 append_to_memory | autonomous_evolution.decision + outcome_promotion | implemented_unverified |
| adapter 失败不 silent fallback | logs warning | implemented_unverified |
| 自实现方法命名明确区分上游 | `GepaOptimizer` 标 "research-only" | implemented_unverified |

### D5. 记忆消费

| 需求 | 实现 | 状态 |
|---|---|---|
| EventMemory.recall 返回 lessons | event_memory.py | implemented_unverified |
| _deliberate 写 referenced → outcome_promotion 写 applied | event_memory + outcome_promotion | implemented_unverified |
| 作用域 + 撤销 | event_memory | implemented_unverified |

---

## 路径 E：可用前端 + 全面读取迁移

### E1. Web 前端

| 需求 | 实现 | 状态 |
|---|---|---|
| 7 主页面真实 API | frontend_src/src/pages/*.tsx | implemented_unverified |
| 认证 / 项目权限 | TopBar + api.login | implemented_unverified |
| 任务状态 / 取消 / SSE 续订 | RunConsole.tsx + sse.py | implemented_unverified |
| 静态资源 / 配置 / 路由 | App.tsx + index.html | implemented_unverified |

### E2. 24 hot-path 读取迁移

| 类别 | 文件数 | 处理 |
|---|---|---|
| 真实迁移 | 3 | ooda_engine / interaction_orchestrator / curiosity_engine → round_index / list_recent_deliverables / files_under |
| MAINTENANCE_ONLY_INDEXING 标注 | 21 | evolution/* / knowledge/* / runtime/* / skills/* / agents/wrappers/* / cli/* / world_model/* / wsl_bridge / workspace_manager / monitoring/autocheck / tools/screen_archive / index/resource_catalog |
| 索引兜底 | 1 | file_lookup.py 走 code_repository |
| production Events 行走 | 0 | verified |

### E3. GUI/TUI 退役

| 需求 | 实现 | 状态 |
|---|---|---|
| shells/frontend/desktop_gui 删除 | (round 5) | done |
| shells/frontend/tui 删除 | (round 5) | done |
| pyproject 删 textual / PySide6 / desktop extra | (round 5) | done |
| cli/main.py 不再有 desktop/tui subparser | (round 5) | done |
| top-level GUI import 已无 | grep 验证 | implemented_unverified |

---

## 路径 F：测试 + 文档 + runbook

### F1. 测试源码

| 需求 | 实现 | 状态 |
|---|---|---|
| 27+ round 5 测试 | test_round5_fixes.py | implemented_unverified |
| round 6 测试 | test_round6_fixes.py (新增) | implemented_unverified |
| 12 fixture 接口测试 | audit_integration.py | implemented_unverified |
| adapter 行为测试 | adapter_contracts.py | implemented_unverified |
| web API 测试 | web_api_contract.py | implemented_unverified |

### F2. 文档

| 需求 | 实现 | 状态 |
|---|---|---|
| stage_coverage_matrix_20260917.md | (round 5) | implemented_unverified |
| hermes_m0m3_handoff_20260917.md | (round 5, 8 故障树) | implemented_unverified |
| m0_m3_final_closure_20260917.md | 本文件 | implemented_unverified |
| m0_m3_runbook.md | (round 5) | implemented_unverified |
| capability_matrix.md | (round 4) | implemented_unverified |
| external_sources.yaml | (round 4) | implemented_unverified |
| daily records | (round 5) | implemented_unverified |

### F3. runbook + 后续验收命令

| 需求 | 实现 | 状态 |
|---|---|---|
| AST 自检 | runbook B | implemented_unverified |
| Schema 自检 | runbook C | implemented_unverified |
| CLI preview/submit | runbook D-G | implemented_unverified |
| Web 起服务 | runbook H | implemented_unverified |
| Benchmark 端到端 | runbook J | implemented_unverified |
| Aggregate + Report | runbook K-L | implemented_unverified |
| Resume | runbook M | implemented_unverified |

---

## 真实外部阻碍(明确)

| 阻碍 | 原因 |
|---|---|
| pytest 全部运行 | 本轮不运行边界 |
| React npm install / build | 缺 Node |
| 真实 ACE/GEPA/DGM/EvoAgentBench 上游仓库 | 需 git clone + 许可证审 |
| 12 fixture 非合成数据 | 领域专家提供 |
| 真实 QQ ACK | 需运行 instance + Bot 连接 |
| matplotlib PNG | `pip install matplotlib` |
| 24 hot-path 中 21 个标 MAINTENANCE_ONLY 而非真实迁移 | 大重构范围;迁移留待 round 7+ |
