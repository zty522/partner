---
id: rsi_interface_host_api
title: Host API v1（宿主协议）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, host-api, sdk, protocol]
schema_ref: ""
max_chars: 40000
---

# Host API v1

目标：网页/桌面/SDK/远程共用同一后端协议，而不是页面内部 API（G10）。

- `POST /v1/turns` 创建对话 turn；`GET /v1/jobs/{id}`；`GET /v1/events?since=`（SSE）；
- `POST /v1/jobs/{id}/cancel`；`GET /v1/tasks`；
- 版本化契约：Pydantic + OpenAPI；错误结构化；鉴权支持 token 与 cookie；
- Python SDK：`partner/sdk/client.py` 提供 create/watch/cancel/tasks 四方法；
- 页面内部 `/api/*` 可保留为前端便利层，但不得成为外部集成依赖。
