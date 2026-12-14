---
id: rsi_interface_web_cua
title: Computer Use (CUA) 本地桥与审批接口
tier: L2
authority: canonical
updated_at: 2026-12-14
owner: partner
tags: [rsi, interface, computer-use, cua, approval, bridge]
schema_ref: ""
max_chars: 40000
---

# Computer Use（CUA）接口

CUA 让 Agent 通过 `computer_use` 工具操作**显式允许的本地应用**。默认关闭；只在配置显式启用并给出
`allowed_apps` 时注册工具、开放接口。每个动作都必须经 Web session 审批；本地桥只能配对、心跳、长轮询
和提交结果，不能自批。设计细节见本地 `docs-local/designs/0126-cua-bridge-protocol.md`。

## 配置（默认关闭）

`<workspace>/config/cua.json`（或 `PARTNER_CUA_CONFIG`）：

```json
{
  "enabled": true,
  "allowed_apps": ["fake", "notepad"],
  "allowed_actions": ["click", "type", "key", "scroll", "drag", "screenshot", "wait"],
  "pairing_ttl_seconds": 300,
  "approval_timeout_seconds": 120,
  "action_timeout_seconds": 60,
  "bridge_heartbeat_timeout_seconds": 10,
  "bridge_heartbeat_interval_seconds": 5,
  "poll_timeout_seconds": 25,
  "max_screenshot_bytes": 5242880,
  "artifact_relative": "state/cua/artifacts",
  "model_fingerprint": "unknown"
}
```

缺少文件、`enabled != true` 或 `allowed_apps` 为空时，CUA 不可用：`computer_use` 不在工具注册表中，
配对/桥接口返回 404。`allowed_actions` 之外的 action、allowlist 之外的 app 一律拒绝。

## 工具与审批

- 工具名：`computer_use`；参数：`app`（必填）、`action`（必填，受 `allowed_actions` 约束）、
  `params`（对象）、`session_id`（可选，默认 turn/session）、`timeout_seconds`（可选）、`redact_regions`（可选）；
- 描述符 `requires_approval=true`；进入 `ToolPipeline` 后由 CUA 审批适配器创建
  `pending_approval` 动作并等待 Web 审批；审批前工具主体不执行、bridge 不收到动作；
- 审批通过后动作进入 `queued`，bridge 长轮询取走执行；结果、超时、取消、失联都走确定性状态机；
- 会话日志由现有 `ToolPipeline` 写 `tool/call` 与 `tool/result`；CUA 另写脱敏审计和哈希链账本。

## Web API（需要 Web session；POST 需要 `X-CSRF`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/cua/status` | 开关、allowlist、bridge 连接态、待审批数 |
| POST | `/api/cua/pairing-token` | 生成一次性配对 token（短 TTL，Web session 发起） |
| GET | `/api/cua/approvals?app=&session_id=` | 列出待审批动作（app/session 过滤） |
| POST | `/api/cua/approvals/<action_id>` | `{"allow": true|false, "reason": "..."}`；仅 Web session 可调用 |
| GET | `/api/cua/actions?status=&app=&session_id=&limit=` | 动作列表（公开视图） |
| GET | `/api/cua/actions/<action_id>` | 动作详情 + 审计事件 |
| POST | `/api/cua/actions/<action_id>/cancel` | 取消动作 |
| GET | `/api/cua/actions/<action_id>/screenshot` | 脱敏截图 artifact |
| GET | `/api/cua/events?action_id=&limit=` | 审计事件 |

动作公开视图不含原始参数，仅 `params_summary`（脱敏）与 `params_digest`（sha256）。

## Bridge API（`X-CUA-Bridge-Token`，或 `Authorization: Bearer <bridge token>`）

`/api/cua/bridge/*` 不走浏览器 CSRF；bridge token 在配对时一次性返回，服务端只存 sha256。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/cua/bridge/register` | 用一次性配对 token 换取 bridge token |
| POST | `/api/cua/bridge/heartbeat` | 心跳；返回 `cancel_requested` 与心跳间隔 |
| GET | `/api/cua/bridge/poll?wait=<s>` | 长轮询；仅返回已审批并进入 `queued` 的动作 |
| POST | `/api/cua/bridge/actions/<action_id>/result` | 提交动作结果（仅 `running` 状态；可附截图 base64） |

配对 token 一次性消费且会过期；非法/旧 bridge token 返回 401；bridge 无法访问 Web 审批接口。

## 状态机与 fail-closed

```text
pending_approval --approve--> approved --queued--> running --result--> done | failed
      | deny -> denied
      | expiry -> expired
      + cancel -> cancelled
approved/queued/running --cancel--> cancelled
queued/running --timeout--> timed_out
queued/running --bridge heartbeat timeout--> failed (bridge_disconnected)
```

- 审批过期：不执行；后续审批返回 409；
- 动作超时：不执行后续结果，迟到的 bridge result 返回 409；
- 断线：bridge 心跳超时且无活跃长轮询 -> `failed: bridge_disconnected`；
- 取消：pending/queued/running 均可取消，bridge 后续 result 被拒绝；心跳返回 `cancel_requested`。

## 脱敏、artifact 与审计

- 文本：遮蔽 `api_key/token/password/secret/Bearer/email` 等；结果与审计只保留脱敏/截断文本；
- 截图：校验大小与图片格式，去元数据，按 `redact_regions` 涂黑后写
  `<workspace>/state/cua/artifacts/<action_id>.png`；返回 sha256/尺寸/脱敏区域；raw base64 不入审计；
- 审计字段：`action_id, app, session_id, action, params_digest, params_summary, result,
  screenshot_sha256, model_fingerprint, elapsed_ms, status, error, decided_by, ts`；
- 事件/账本：`state/cua/audit.jsonl` + 现有 governance hash-chain ledger（`cua.*` 事件，含外部锚）；
- 模型指纹由审批适配器从当前 Agent/模型注入，取不到时记 `unknown`。

## 本地桥与验证

`scripts/cua_bridge.py` 是仅依赖 Python 标准库的本地桥（fake backend + `RealBackend` 适配接口）：

```bash
python scripts/cua_bridge.py --server http://127.0.0.1:8765 \
  --pairing-token <token> --apps fake --backend fake
```

Windows 启动/配对/验证细节见本地设计文档。确定性全链路测试：
`tests/test_cua_bridge_e2e.py`（真实 HTTP + fake bridge）与 `tests/test_cua_unit.py`。

## 非目标与限制

- 不提供真实 OS 自动化实现；不提供 Web 审批 UI（API 完整）；
- 单工作区单活跃 bridge；新配对替换旧 bridge；
- 截图按配置区域脱敏，不做内容识别；调用方须将敏感区域写入 `redact_regions`；
- 原始参数保存在本地状态文件供桥执行，不通过 API/审计/账本暴露；
- Team/Subagent 不注册 CUA 工具。
