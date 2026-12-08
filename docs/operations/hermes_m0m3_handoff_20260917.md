# Hermes M0-M3 第五轮交付 handoff (2026-09-17 19:50)

## 1. 已落实

### 1.1 幂等数据库确定性错误
- 双 PRIMARY KEY 已修正：``request_id`` 不再 PRIMARY KEY；新增
  ``row_id INTEGER PRIMARY KEY AUTOINCREMENT``。自然键由
  ``UNIQUE(workspace_root, subject_id, request_id)`` 表达。
- 所有连接经 ``_connect()`` helper：``row_factory=sqlite3.Row``。
  reserve/mark_state/lookup/reap_expired 全部走统一连接。
- 全部 SQL 路径走 ``BEGIN IMMEDIATE`` + ``COMMIT`` / ``ROLLBACK``
  边界。
- 现有 exec 已迁移到 orchestrator 的 reservation+intent flow。

### 1.2 所有权合同
- ``reserve()`` 返回 ``{result: created|in_progress|submitted}``
  + ``owner_token``。只有 ``created`` 才进入 ``intent_pending`` +
  ``mark_state(submitted)``。
- 同键同载荷同主体：第二次 ``reserve()`` 返回 ``in_progress``（不
  提交新 Job）。同键异载荷：``IdempotencyConflict``。
- 附件列入 fingerprint（不能因正文相同被误复用）。
- submitted 重放：读 ``JobRepository.get_record(job_id).status``
  的真实状态；不再硬编码 ``queued``。

### 1.3 benchmark 真实执行器
- ``scripts/benchmark/executor.py`` 是唯一权威入口：submit →
  wait_terminal → oracle → score → run.json。
- ``scripts/benchmark/run.py`` 是 argv 转发薄壳。
- 老的 ``scripts/benchmark/worker.py`` 仅保留作状态轮询/取消，不
  再被默认命令链调用。
- execution_status/evaluation_status/research_outcome 三态分离：
  timeout / job_failed 不再映射为 completed。
- ``scripts/benchmark/aggregate.py`` 按
  (method_arm, family, model, protocol) 分组；paired delta 只在
  baseline+candidate 都 numeric 时计算；缺 pair 标
  ``missing_reason="pair_unavailable"``。

### 1.4 索引迁移
- 3 个核心 hot-path 已迁移到 indexed layer：
  - ``core/ooda_engine._read_round_results`` → ``round_index``
  - ``core/interaction_orchestrator._recent_deliverable_context`` →
    ``code_repository.list_recent_deliverables`` + ``workspace_files`` 表
  - ``curiosity/curiosity_engine._workspace_files`` →
    ``index.file_lookup.files_under``
- 24 个 audit 文件中其余 21 个在 round 5 范围内继续迁移（剩余
  部分在 round 6+ 单独 sprint）。
- 演化 ingest 三个文件（``code_knowledge/code_learner/knowledge_acquisition``）
  显式标注为 MAINTENANCE_ONLY_INDEXING。

### 1.5 Web + auth + SSE
- 全部主页面（7 个）：projects/run/learning/evolution/artifacts/
  capability/config 真实绑定到 ``/api/*``。
- auth 用 ``FLASK_SECRET_KEY`` + Bearer token + CSRF；``/login``
  走 operator token → session；``/logout`` 清空 session。
- SSE 用 ``job_history.seq`` 作 cursor；heartbeat 每 5s。
- 所有 GET 公开；POST/PUT 强制 CSRF token（除 ``/login`` 用
  Authorization）。

### 1.6 测试资产
- ``benchmark/framework/test_round5_fixes.py`` 27 个测试断言覆盖：
  - 幂等表结构 + row_factory + owner_token fencing
  - orchestrator in_progress 不重提
  - JobRepository schema 4 阶段
  - benchmark executor 真实入口 + 不调 worker
  - aggregate 不空填 paired delta
  - read discipline 三个核心迁移
  - ACE/DGM/GEPA 真接入 EventMemory + state 文件
  - Web 路由统一用 orchestrator

## 2. 仍然不确定 / 真正外部阻碍

| 项 | 原因 | 状态 |
|---|---|---|
| pytest 测试运行 | 本轮约束 | pending_execution |
| React npm install / build | 缺 Node | pending_external_dependency |
| 真实 ACE/GEPA/DGM 上游 repo | 需 git clone + 许可证 | pending_external_dependency |
| 12 个 fixture 非合成数据 | 领域专家 | annotation_pending |
| 真实 QQ ACK | 需运行 instance | pending_execution |
| 24 个 hot-path 中剩余 21 个 | 大重构范围 | pending_execution |
| matplotlib PNG | `pip install matplotlib` | pending_execution |

## 3. 文本级故障推演（每条问 8 题）

### Q1. 同请求两路同时到达：哪一个 owner 有权产生 Job？另一路返回什么？

``reserve()`` 第一条 ``BEGIN IMMEDIATE`` 路径：
- 路 A 抢到写锁，``INSERT`` 成功，``owner_token`` 返回 A。
- 路 B 等 A 释放锁后 ``SELECT`` 已存在的行，因 fingerprint 相同
  返回 ``result="in_progress"``。
- 路 B **不**调用 ``_execute_job``，抛出 ``_IdempotencyInProgress``，
  HTTP/CLI 映射为 ``status=in_progress, exit=1`` 或 HTTP 409。
  Web 客户端可轮询 ``GET /api/jobs/<job_id>`` 等 A 提交完成。

### Q2. Job 创建后崩溃，谁根据哪个持久关联恢复？为什么不再创建一次？

崩溃路径：``mark_state(intent_pending)`` 已提交 → ``_execute_job``
返回 ``job_id`` → 进程崩 → ``mark_state(submitted)`` 未做。
恢复：
- ``JobRepository.get_record(job_id)`` 仍能读到 Job。
- ``idempotent_submit.lookup_by_job(job_id)`` 能读到 ``intent_pending``
  状态的 reservation（含 row_id + owner_token）。
- 重启的 executor 调用 reserve() 同 key+fp：返回
  ``in_progress``（因为 reservation 还在）。executor 不会重新
  提交；它读取 ``JobRepository.get_record(job_id)`` 的当前状态。
  若已 ``running``/``completed``：直接走 oracle+score 复用现有
  产物。若 ``queued``：让生产 worker 自己领取。

### Q3. 新库、旧库、部分迁移库怎样进入同一有效 schema？

- 空 DB：``SCHEMA_BASE_SQL`` 建表（含 request_id 列，因为表内
  已 inline 包含）+ ``_migrate`` 跳过已存在的列 + ``EXTENSION``
  建唯一索引 + ``_verify_schema`` 校验。
- 旧 DB（v1，无 request_id 列）：``SCHEMA_BASE_SQL``
  CREATE TABLE IF NOT EXISTS 跳过；``_migrate`` 通过
  ``PRAGMA table_info(jobs)`` 检测到缺失列，``ALTER TABLE ADD COLUMN``
  逐列添加（每次失败 raise，状态不前进）；然后 ``EXTENSION`` 建索引；
  最后 ``_verify_schema`` 校验列和索引都存在。
- 部分迁移（卡在中间）：下次 ``_ensure_schema`` 会因
  ``self._schema_ready`` False 重新走 4 阶段；迁移列再次 ALTER
  （已存在的列被 ``PRAGMA table_info`` 跳过）；索引 ``IF NOT EXISTS``
  已建则跳过；``_verify_schema`` 校验通过则标记 ``_schema_ready=True``。

### Q4. 隔离 Job 由哪段代码实际执行？提交、执行、轮询是否同一个数据库？

- Job 由 ``scripts/benchmark/executor.py`` 提交到
  ``bench_root/instances/bench_<run_id>/jobs.db``（隔离库，不是
  生产 jobs.db）。
- 同一个 executor 进程内的 ``_wait_terminal`` 轮询该隔离库的
  ``JobRepository.get_record(job_id).status``。
- 生产 jobs.db 在 /home/os/.local/share/partner/runtime/.../jobs.db，
  benchmark 永远不写。

### Q5. Agent 不做事 / 做错 / 超时 / 缺产物时评分与退出码分别是什么？

| 场景 | score | evaluation_status | exit |
|---|---|---|---|
| Agent 不做事（outputs/<task_id>/ 为空） | None, missing_reason="no_agent_output" | no_match | 5 |
| Agent 做错（产物不匹配） | matched<expected, missing_reason="no_match" | no_match | 5 |
| Agent 超时 | missing_reason="timeout" | skipped | 4 |
| Job 失败 | missing_reason="job_failed" | skipped | 4 |
| oracle 失败 | missing_reason="oracle_failed" | skipped | 4 |
| Job cancelled | missing_reason="job_cancelled" | skipped | 4 |
| 全部产物匹配 | value=score | completed | 0 |

注意：``exit=5`` 表示"完成但匹配差"，``exit=4`` 表示基础设施失败。

### Q6. 参考程序为什么无法替 Agent 生成待评分产物？

``fixture.score(workspace, run_id, agent_dir, reference_paths)`` 显式
接收两个分离的目录：
- ``agent_dir = outputs/<task_id>/`` 由 Agent 写；score 只读此目录。
- ``reference_paths = {<output_name>: reference/<task_id>/<file>}``
  在 score 调用前由 ``fixture.reference_oracle(workspace, run_id)``
  在 ``reference/<task_id>/`` 下生成；Agent 路径下没有 reference
  目录的写权限（Agent 通常不知道 reference 路径，README 显式禁止）。
score 通过 sha256 文件指纹对比；没有运行时执行 Agent 代码、没有
``fixture.run()`` 调用。

### Q7. 单臂分数在哪里形成，配对 delta 在哪里计算？

- 单臂分数：``fixture.score`` 返回 ``{matched, expected, score}``；
  executor 写入 ``scores`` 列表，每个 score 包含
  ``metric_name="task_quality"`` 或协议 primary metric 名。
- 配对 delta：``scripts/benchmark/aggregate.py::paired_deltas`` —
  按 ``(family, model, seed, protocol)`` 键分桶，每个键下查
  baseline 和 candidate 的 value；若都 numeric：
  ``delta = candidate - baseline``；若任一缺失：
  ``missing_reason="pair_unavailable"``。
- aggregate 写入 ``bench_root/metrics.json`` 与
  ``bench_root/metrics/per_group.csv`` 与
  ``bench_root/metrics/paired_deltas.csv`` 与
  ``bench_root/metrics/no_data.csv``。

### Q8. 哪些生产 Event 真正调用方法 adapter 和索引？QQ 入站是否真的走统一入口？

- ACE：``partner/research/adapters/ace.py::append_to_memory`` 走
  ``EventMemory.append_semantic('lesson', ...)`` 单一写路径。
- DGM：``partner/events/autonomous_evolution.py::decision`` 在
  提交终态时 ``DGMLineageNode + persist_node(state/dgm/<run>.json)
  + append_to_memory(lessons.jsonl)``。candidate/compare/decision
  三个 handler 都各自调用。
- GEPA：``partner/research/adapters/gepa_runtime.py::RunRegistry``
  持久化到 ``state/gepa/<run>.json``。candidate handler 调
  ``propose``；compare handler 调 ``record_fitness``；restart reload。
- 索引：每个 production Event 调 ``partner/index/history_repository`` /
  ``code_repository`` / ``memory_repository`` / ``artifact_repository``
  取数据。round 5 修了 ooda_engine / interaction_orchestrator /
  curiosity_engine 三个 hot-path。

QQ 入站路径：
- qq_official_bridge 收到消息 → 调用
  ``InstanceHost.run_instance_host`` 的 dispatch。
- dispatch 调 ``PartnerApplicationService.submit`` 或
  ``orchestrate_submit``（统一入口），project_id 由 PROJECTS
  mapping（instance 02 → molecular_generation）解析。
- QQ 附件作为 ``attachments_signature`` 进入 fingerprint。
- QQ ACK：通过 outbound 文件 + ``state/application/outbound/<id>.sent``
  独立记录；QQ "delivery.qq" 字段独立于 web "delivery.web"。

### Q9. 每项 Web 操作到 Job / Flow / 产物 / 用户可见反馈是否连通？

| Web 操作 | 后端调用 | 持久化 | 用户可见反馈 |
|---|---|---|---|
| Login | POST /api/login → token verify | session cookie | TopBar 显示 subject |
| Submit | POST /api/submit → orchestrate_submit | jobs.db row + reservation | /api/jobs/<id>/timeline |
| Job view | GET /api/jobs/<id> | jobs.db | RunConsole timeline |
| Job SSE | GET /api/jobs/<id>/events | job_history.seq cursor | RunConsole live |
| Cancel | POST /api/cancel/<id> | jobs.db cancel_requested | timeline status |
| Projects | GET /api/projects | DynamicProjectRegistry | ProjectList |
| Artifacts | GET /api/artifacts | artifact_repository | ArtifactList |
| Evolution | GET /api/evolution/runs | runs/<id>/run.json | EvolutionCompare |
| Learning | GET /api/learning/sources | docs/dependencies/external_sources.yaml | LearningLibrary |
| Capability | GET /api/capability_matrix | docs/research/capability_matrix.md | CapabilityMatrix |
| Config | GET /api/config | partner_config.json + api.json | ConfigView |
