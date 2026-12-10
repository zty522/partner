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

目标文件：`partner/session/schema.py`、`partner/session/log.py`、`partner/projections/*`、
`partner/session/migrations/*`（G2 交付）。
