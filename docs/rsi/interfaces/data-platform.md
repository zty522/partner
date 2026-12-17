---
id: rsi_interface_data_platform
title: 统一数据底座（数据模型 · 迁移 · 检索 · lineage · 备份恢复 · 质量 · 脱敏）
tier: L1
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, interface, data, lineage, backup, quality, redaction, retention]
schema_ref: ""
max_chars: 9000
---

# 数据底座（`partner/data_platform/`）

目标：在现有 index/state/events/jobs/artifacts 之上提供**统一的可重建数据索引**与运维能力，不改写 canonical 存储、不引入第二 runtime。
索引位于 `<workspace>/state/data_platform/data_platform.db`（可删除重建；canonical 仍是各存储文件/SQLite）。

## 统一模型（schema v1→v2 migrations）

实体（9 类）：`session`（会话）、`message`、`job`（任务）、`tool_call`（工具调用）、`subagent`、`approval`、`claim`/`verdict`（证据门声明/裁定）、`eval_result`（评测结果）、`artifact`。
每条记录：`record_id`、`type`、`source`（来源文件/库/版本）、`lineage`（edges：derived_from/contains/refers_to/...）、`content`（脱敏检索文本）、`payload`（结构化）、`redacted`、`created_at/updated_at`、digest。
- 导入器 `importers.py`：会话 JSONL、jobs DB、approvals、subagents（`state/subagents/**` 与 session `subagent/*`）、evidence/evolution/commitments ledger、sources/artifacts DB、eval runs；容错/缺失显式 `skipped` 计数。
- 检索：SQLite FTS5（含中文/多字段），`search(query, types, limit)` 返回命中 + 片段 + 来源/lineage。
- lineage：`lineage(record_id)` 返回上游/下游边；`show(record_id)` 返回完整记录与原始来源引用。
- 质量：`quality(strict, check_file_hashes)` 检查 orphan/缺失引用/重复/悬空 artifact/摘要/类型/必需字段；`ok`/`strict_ok` + `issues` + 计数。
- 备份/恢复：`backup(label)` 生成带 manifest/SHA256 的快照（projection + artifacts + redacted export）；`verify_backup` 检测篡改/缺文件/损坏；`restore` 先校验再恢复（损坏则目标不动）；跨 workspace 恢复时原始 external provenance 缺失会按设计报 `missing_ref`。
- 导出/导入：`export`（始终脱敏，默认 `redacted`）、`import`（原始导入先标 `redacted=false`，可 dry-run/`scrub`）；`redact`/`retention`/`delete` 支持保留策略与敏感信息清除；`migrate` 显式升级 schema。
- 脱敏 `redaction.py`：API key/token/Bearer/PEM/JWT/URL 凭据/email/手机/私有路径/workspace 路径；finding 只保留 masked 值；导出/API 二次脱敏。

## CLI（`python -m partner.data_platform -w <ws> ...`）

`status | migrate | import <file> | export | search <q> | lineage <id> | show <id> | quality [--strict] | backup [--label] | restore <backup_id> | verify-backup <backup_id> | backups | redact | retention | delete`
退出码：0 成功；1 质量问题；2 错误；3 备份损坏/校验失败。

## HTTP API（`partner/web/data_api.py`，已由 app.py 注册；Web session + CSRF）

`GET /api/data/status`、`GET /api/data/quality`、`GET /api/data/search?q=&type=`、`GET /api/data/records/<id>`、`GET /api/data/lineage/<id>`、
`GET /api/data/export`、`POST /api/data/import`、`GET /api/data/backups`、`POST /api/data/backup`、`GET /api/data/backups/<id>/verify`、
`POST /api/data/restore`、`POST /api/data/redact`、`POST /api/data/retention`、`POST /api/data/delete`、`POST /api/data/migrate`。
UI：侧边栏「底座」→ 数据（状态、检索、质量、备份列表/创建）。

## 测试与真实样例

- `tests/test_data_platform.py`（15）、`tests/test_data_platform_api.py`（4）→ 20 passed（含迁移、FTS 检索、lineage、导出/导入 roundtrip、备份/恢复/篡改检测、质量、脱敏/保留、API）。
- 真实样例（`docs-local/evidence/20261217-desktop-harness/data-eval/samples/`）：26 条记录（9 类）、21 条 lineage 边、7 条脱敏记录；quality `ok=true/strict_ok=true`；redacted export 48 占位符、0 泄漏；备份 verify 通过、恢复 26 条一致；篡改快照 verify/restore 退出 3 且目标不动；raw import 5 critical → scrub 后干净。

## 边界与 gap

- 本模块是**可重建投影/索引**，不是 canonical 数据源；备份覆盖 projection + artifacts + redacted export，不备份 canonical 原始库（canonical 由各自存储/现有备份负责）。
- 未导入：旧 `conversations/*.json`、旧 `partner/eval`/`partner/benchmark` 产物、event-fabric JSONL；claim/verdict 跨异构账本为 best-effort 映射。
- 子 Agent 发现与 `partner/subagents` 的路径/session 事件对齐仍需按实际落盘演进；`redact`/`delete` 为本地策略，不含远端副本。
