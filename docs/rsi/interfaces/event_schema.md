---
id: rsi_interface_events
title: 会话事件 Schema 与版本迁移
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, events, schema, migration]
schema_ref: ""
max_chars: 40000
---

# 会话事件 Schema

原则（借鉴 DSH 的“模型可见即已记录”）：

1. 会话日志 append-only，模型可见的输入必须能从日志重建；
2. 每条事件：`schema_version + seq + ts + type + payload`，JSON Schema 校验；
3. 日志文件带 header：`{"version":1,"job_id","created_at"}`；
4. 版本只做相邻迁移 `vN → vN+1`；已提交 generation 不重命名/替换/删除；
5. 读取者用同一投影函数，禁止 UI 与模型各拼一套。

已落地（G2）：

- 事件模型/校验：`partner/session/events.py`；机器契约 `partner/spec/schemas/session_event.schema.json`；
- 日志：`partner/session/log.py`（`sessions/<session_id>/session.v1.jsonl`，header + 单写 flock + 单调 seq）；
- 投影：`partner/session/projection.py`（`chat_bubbles` / `model_messages` / `session_summary`），
  web 的 chat/agent API 直接消费；
- **Job 档案并入同一格式**：`partner/session/runlog.py` 把旧 `state/run_logs/<job>/events.jsonl`
  逐行迁移为 `job/event` 事件（lossless，旧文件不动），一个 Job 对应确定性 `sess_<job>` 会话；
- 读取：`partner/session/runlog.read_job_events()` 按需迁移并返回原始字段；
  `partner/projections/bubble.py` 是 Job 气泡的唯一投影（web `job_views` 委托）；
- 迁移只支持 v0→v1（相邻），已迁移不重复，未来版本拒绝。
