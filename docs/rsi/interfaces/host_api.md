---
id: rsi_interface_host_api
title: 本地 Host API 与 Python SDK
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, host, api, sdk, integration, interfaces]
schema_ref: ""
max_chars: 16000
---

# 本地 Host API 与 Python SDK（G10）

外部程序（脚本、IDE、CI、桌面壳）通过 **host token** 驱动 Partner，不依赖浏览器会话。
实现在 `partner/web/host_api.py`，与 Web UI 共用同一个 Job 运行时。

## 鉴权

- token 来源：`PARTNER_HOST_TOKEN` 环境变量，或 `<workspace>/state/host/token`（0600）；
- 生成：`python -m partner.web.host_api --init-token --workspace <ws>`；
- 请求头：`Authorization: Bearer <token>` 或 `X-Host-Token: <token>`；
- 未配置 token → **503**（fail closed），错误 token → **401**；浏览器 CSRF 不适用于 `/api/host/`，
  token 校验由 host 路由自己完成。Host API 只监听本机（与 Web 相同绑定策略）。

## 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/host/health` | 存活/版本（无需 token） |
| GET | `/api/host/capabilities` | 端点、提交 mode、features（需 token） |
| POST | `/api/host/jobs` | 提交一个 Job；`{"message","mode":"project_iteration|direct_answer","client"}` |
| GET | `/api/host/jobs/<job_id>` | 状态/结果/`turn_reply`/目标 |
| GET | `/api/host/jobs/<job_id>/events?since_seq=&limit=` | 有界 JSON 事件回放 |
| GET | `/api/host/jobs/<job_id>/events/stream` | SSE 回放（`id/data` + 末尾 `event: end`） |

- `project_iteration` 提交返回 **202** + `job_id` + status/events links；
- `direct_answer` 会同步返回 `{"status":"completed","answer":...}`（无 Job id）；
- Job 状态直接读 workspace 的 JobRecord；事件来自 `state/run_logs/<job>/events.jsonl`，
  只暴露 seq/time/event_type/status/node_id/summary，不暴露完整内部 payload。

## Python SDK

```python
from partner.web.host_api import PartnerHostClient

host = PartnerHostClient("http://127.0.0.1:8765", token=token)
host.health(); host.capabilities()
job = host.submit_job("调研 X 并给出三条结论")
status = host.wait(job["job_id"])          # completed / failed / timeout
events = host.events(job["job_id"], since_seq=0)
```

SDK 仅用 stdlib（urllib），可注入 `transport(method,path,payload)` 便于测试；失败返回
`{"error":..., "_status":...}`，连接失败抛 `ConnectionError`。

## 验收

`tests/test_host_api.py`：health 公开、token 401/503、submit 参数校验与 202、status 404、
events `since_seq/limit`、SSE 格式、token 文件回退、SDK transport 路径；真实服务 smoke：
health 200、capabilities 200、direct_answer 200 并返回回答。
