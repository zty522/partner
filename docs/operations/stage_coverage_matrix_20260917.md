# M0—M3 阶段覆盖矩阵 (2026-09-17 第五轮)

每行 = 真实需求 ID + 真实源码入口 + 实际控制流 + 异常/恢复 + 测试源码 + 后续命令。

状态标记:
- `implemented` = 源码就位（运行验收未执行）
- `pending_execution` = 写好待运行验证
- `pending_external_dependency` = 真实外部依赖缺失
- `annotation_pending` = 需领域专家标注
- `external_dependency_missing` = 外部资源（如上游 repo 克隆）缺失

---

## 0. 幂等数据库（Audit 1 round 5）

| 编号 | 需求 | 实现 | 控制流 | 测试 | 后续验收 |
|---|---|---|---|---|---|
| A1.1 | 单 PRIMARY KEY + 显式 UNIQUE | `partner/application/idempotent_submit.py:row_id INTEGER PRIMARY KEY AUTOINCREMENT` + `UNIQUE(workspace_root, subject_id, request_id)` | CREATE TABLE IF NOT EXISTS 启动时建；UNIQUE partial 不再被双 PK 拒绝 | `test_idempotency_table_has_single_primary_key` | 见 runbook §A.1 |
| A1.2 | 全部连接使用 row_factory=sqlite3.Row | `_connect()` helper | 所有路径 `_connect(db_path)` | `test_idempotency_connection_uses_row_factory` | 同上 |
| A1.3 | reserve 返回 {result: created/in_progress/submitted/conflict} | `reserve()` | BEGIN IMMEDIATE → SELECT → INSERT 或 conflict | `test_idempotency_reserve_returns_created_with_owner_token` | 同上 |
| A1.4 | mark_state fencing on owner_token | `mark_state()` UPDATE WHERE row_id=? AND owner_token=? | UPDATE rowcount=0 → NotYetOwned | `test_idempotency_mark_state_fences_on_owner_token` | 同上 |
| A1.5 | reap_expired 返回数量 | `reap_expired()` UPDATE rows WHERE expires_at<now | cur.rowcount | `test_idempotency_reap_expired_returns_count` | 同上 |
| A1.6 | lookup 一致返回 dict | `lookup()` / `lookup_by_job()` | `_row_to_dict(row)` | `test_idempotency_lookup_uses_row_factory_consistently` | 同上 |

## 1. orchestrator 所有权合同（Audit 2 round 5）

| 编号 | 需求 | 实现 | 控制流 | 测试 |
|---|---|---|---|---|
| A2.1 | reserve 返回 created 时才能 mark_state + submit | `orchestrate_submit()` | result != "created" → raise _IdempotencyInProgress | `test_orchestrator_does_not_resubmit_when_row_exists` |
| A2.2 | submitted 重放返回真实 Job 状态 | `_replay_submitted()` | 读 `JobRepository.get_record(job_id).status` | `test_orchestrator_replay_returns_live_status` |
| A2.3 | fingerprint 覆盖 attachments | `compute_fingerprint(attachments=...)` | 附件 JSON 列入 canonical_payload | `test_orchestrator_handles_attachments_in_fingerprint` |
| A2.4 | mark_state 异常不静默 | `raise _IdempotencyInProgress` | NotYetOwned 时显式 raise | `test_orchestrator_no_bare_pass_after_mark_state` |
| A2.5 | 附件主键交叉主体 | `UNIQUE(workspace_root, subject_id, request_id)` | 不同主体同键仍合法 | A1 系列测试 |

## 2. 数据库迁移（Audit 3 round 5）

| 编号 | 需求 | 实现 | 控制流 | 测试 |
|---|---|---|---|---|
| A3.1 | 4 阶段 ensure_schema | `_ensure_schema()` | base tables → migrate columns → extension indexes → verify | `test_schema_has_ensure_with_phases` |
| A3.2 | SCHEMA_BASE_SQL 不引用 request_id 索引 | `SCHEMA_BASE_SQL` 仅含初始表 | UNIQUE partial 在 EXTENSION | `test_schema_no_request_id_index_in_base_sql` |

## 3. benchmark 真实执行（Audit 4 round 5）

| 编号 | 需求 | 实现 | 控制流 | 测试 |
|---|---|---|---|---|
| A4.1 | 单一执行入口 | `scripts/benchmark/run.py → scripts/benchmark/executor.py` | run.py 仅 argv 转发 | `test_benchmark_runner_calls_executor` |
| A4.2 | executor 不再依赖 worker.py 默认调用 | `scripts/benchmark/run.py` 不 import worker | run.py 内仅 executor | `test_benchmark_executor_no_double_poll` |
| A4.3 | execution_status/evaluation_status/research_outcome 分离 | executor 写入 manifest | 不再 "running → completed" 兜底 | `test_benchmark_executor_writes_run_json_with_canonical_contract` |
| A4.4 | executor 走 orchestrator | executor._submit_job → `orchestrate_submit` | 双端 Job 落 production jobs.db（隔离库） | `test_benchmark_executor_uses_orchestrator` |
| A4.5 | aggregate 按 (method_arm, family, model, protocol) 分组 | `aggregate.py` 真实聚合 | 不混平均 | `test_aggregate_groups_by_method_arm` |
| A4.6 | paired delta 只在配对齐时计算 | `aggregate.py` | 缺 pair 标 missing_reason="pair_unavailable" | `test_aggregate_uses_paired_delta_not_zero_fill` |
| A4.7 | resume 不重跑 Agent | `scripts/benchmark/resume.py` | idempotency 层的 request_id=run_id | 见 resume.py 实现 |

## 4. App / Web / 类结构（Audit 5 round 5）

| 编号 | 需求 | 实现 | 测试 |
|---|---|---|---|
| A5.1 | ApplicationService.submit 仍是 class method | service.py: 类体第 19 行 | `test_application_service_submit_is_class_method_round5` |
| A5.2 | 全部读 Submission.assigned_instance | 三个调用方（CLI/Web/benchmark）均不再用 instance_id | `test_submission_assigned_instance_used_round5` |
| A5.3 | web 路由用 orchestrator + 处理 _IdempotencyInProgress | `partner/web/api.py::submit` | `test_web_routes_use_orchestrator` |
| A5.4 | SSE 用 job_history seq 作 cursor | `partner/web/sse.py` | `test_sse_cursor_uses_job_history_seq` |
| A5.5 | auth 用 FLASK_SECRET_KEY | `partner/web/auth.py` | `test_auth_uses_flask_secret` |

## 5. 索引迁移（Audit 6 round 5）

| 编号 | 需求 | 实现 | 测试 |
|---|---|---|---|
| A6.1 | _read_round_results 不再用 os.walk | `partner/core/ooda_engine.py` 改用 `round_index.read_round` | `test_ooda_engine_uses_round_index` |
| A6.2 | _recent_deliverable_context 不再用 os.walk | `partner/core/interaction_orchestrator.py` 改用 `code_repository.list_recent_deliverables` | `test_interaction_orchestrator_uses_index_for_deliverables` |
| A6.3 | curiosity_engine._workspace_files 不再用 os.walk | 改用 `partner/index/file_lookup.files_under` | `test_curiosity_engine_uses_indexed_lookup` |
| A6.4 | evolution/* 三个 bootstrap 模块保留 os.walk（maintenance） | 加文档头标注 | `read_discipline_audit_20260917.md` |
| A6.5 | code_repository 增加 list_recent_deliverables + workspace_files 表 | `partner/index/code_repository.py` | 见 fixture 测试 |

## 6. ACE / DGM / GEPA 接入（Audit 7 round 5）

| 编号 | 需求 | 实现 | 测试 |
|---|---|---|---|
| A7.1 | ACE 走 EventMemory.append_semantic | `partner/research/adapters/ace.py` | `test_ace_writes_through_eventmemory` |
| A7.2 | DGM persist_node 写 state/dgm/<run_id>.json | `partner/research/adapters/dgm.py` | `test_dgm_persists_lineage` |
| A7.3 | GEPA RunRegistry 持久化到 state/gepa/<run_id>.json | `partner/research/adapters/gepa_runtime.py` | `test_gepa_runtime_persists_to_disk` |
| A7.4 | outcome_promotion 写入 usage_outcomes.jsonl | `partner/memory/outcome_promotion.py` | `test_outcome_promotion_module_exists` |

## 7. 12 fixture family 实际差异化（Audit 8 round 5）

| Family | Domain | Stages | 输出契约 | 评分子方法 |
|---|---|---|---|---|
| data_pipeline_csv | software_data_pipeline | csv→jsonl→sum→report | bytes-equal CSV/JSONL/JSON | sha256 fingerprint |
| data_pipeline_json | software_data_pipeline | filter_valid→aggregate→report | JSONL→CSV→JSON | sha256 |
| data_pipeline_log | software_data_pipeline | parse_logs→sessionize→report | events.jsonl + sessions.csv | sha256 |
| data_pipeline_csv_dependency | software_data_pipeline | filter+aggregate+report | 注入 dependency 失败需要恢复 | sha256 |
| scientific_planning | scientific_analysis_planning | load_pk_table→bootstrap_ci→plan | JSON / sha256 | sha256 |
| scientific_design | scientific_analysis_planning | load_data→compute_power→plan | JSON | sha256 |
| scientific_drift | scientific_analysis_planning | load_data→drift_check→report | JSON | sha256 |
| scientific_replication | scientific_analysis_planning | load_data→reconcile→report | JSON | sha256 |
| research_reporting | research_reporting | merge_shards→compose_findings→envelope | CSV/MD/JSON | sha256 |
| research_evidence | research_reporting | load_data→compose_pack→report | JSON+MD | sha256 |
| research_contradiction | research_reporting | load_data→detect_contradictions→report | JSON | sha256 |
| research_migration | research_reporting | load_legacy→migrate→report | JSON | sha256 |

差异点：domain 各 4 个；每 family 的"目标/能力结构" 文本写在 ``family_complexity`` 字段；共享输入 schema；状态机各自独立。

## 8. 真正的不确定点（未实现）

| 项 | 原因 | 状态 |
|---|---|---|
| pytest 测试套件运行 | 本轮约束 | `pending_execution` |
| Web 起服务后真实 POST /api/submit | 本轮约束 | `pending_execution` |
| CLI --submit 真实 submit | 本轮约束 | `pending_execution` |
| benchmark 端到端跑一次 | 本轮约束 | `pending_execution` |
| React 真实 build | 缺 Node | `pending_external_dependency` |
| 真实 ACE/GEPA/DGM/EvoAgentBench 上游仓库克隆 | 需 clone + 许可证审 | `pending_external_dependency` |
| 12 个 fixture 的非合成数据 | 需领域专家 | `annotation_pending` |
| 真实 QQ ACK | 需运行 instance | `pending_execution` |
| 24 个 hot_path 中剩余未迁移的 21 个 | 大重构（round 5 已迁移 3 个核心） | `pending_execution` |
| matplotlib PNG 渲染 | `pip install matplotlib` | `pending_execution` |
