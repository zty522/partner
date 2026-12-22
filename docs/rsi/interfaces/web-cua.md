---
id: rsi_interface_web_cua
title: Computer Use (CUA) 本地桥与审批接口
tier: L2
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [rsi, interface, computer-use, cua, approval, bridge, planner, risk-gate, engine-mode]
schema_ref: ""
max_chars: 60000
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
  "allowed_apps": ["fake", "notepad", "desktop", "excel", "local"],
  "allowed_actions": ["click", "type", "key", "scroll", "drag", "screenshot", "wait", "open",
                      "local_list", "local_read", "local_write", "local_run",
                      "local_open", "local_view_image"],
  "pairing_ttl_seconds": 300,
  "approval_timeout_seconds": 120,
  "action_timeout_seconds": 60,
  "bridge_heartbeat_timeout_seconds": 15,
  "bridge_heartbeat_interval_seconds": 5,
  "poll_timeout_seconds": 25,
  "max_screenshot_bytes": 5242880,
  "artifact_relative": "state/cua/artifacts",
  "model_fingerprint": "unknown",
  "max_steps": 64,
  "engine": "freefall",
  "engine_mode": "drive",
  "stream": true,
  "max_seconds": 1800
}
```

> 2026-12-22: the engine keys above are documented in the "Freefall-style engine" section below. The older
> `max_steps` values (16 / clamp [8,40]) mentioned in the historical 2026-12-16 section are superseded:
> the current default is 64 with clamp [8,400].

缺少文件、`enabled != true` 或 `allowed_apps` 为空时，CUA 不可用：`computer_use` 不在工具注册表中，
配对/桥接口返回 404。`allowed_actions` 之外的 action、allowlist 之外的 app 一律拒绝。

## 工具与审批

- 工具名：`computer_use`；参数：`app`（必填）、`action`（必填，受 `allowed_actions` 约束，含 `open`）、
  `params`（对象）、`session_id`（可选，默认 turn/session）、`timeout_seconds`（可选）、`redact_regions`（可选）；
- `open`（2026-12-17）：`params.path` 可选字符串（`null`/省略也通过服务端校验；根目录限制由本地桥/后端执行）；
  典型 Excel 流程：`local_list` 找文件 → `app:"excel", action:"open", params:{path}` → `wait` 1–2 秒 → `app:"excel", action:"screenshot"`；
- `app`：`desktop`（整屏截图；屏幕坐标 click/type/key/scroll/drag）、`notepad`、`excel`、`local`（文件/命令）；
- 描述符 `requires_approval=true`；进入 `ToolPipeline` 后由 CUA 审批适配器创建
  `pending_approval` 动作，按审批模式处理：
  - `manual`（默认）：等待 Web 审批坞允许/拒绝；审批前工具主体不执行、bridge 不收到动作；
  - `auto`（2026-12-17 加强）：`request_action(auto_approve=True)` 在**同一锁写**里直接写 `status=approved`，同时记 `requested` + `approved` 审计（`decided_by=auto, reason=自动审批模式`）；动作从未以 `pending_approval` 出现，Web 审批坞不会闪一下；
  - `manual`（2026-12-17 加强）：`request_action(no_approval_expiry=True)` 写 `expires_at=0` 哨兵；`wait_for_approval`/`approve` 对 `expires_at<=0` 永不自动过期/自动关闭，直到用户允许/拒绝/取消；审批坞显示「等待你处理」（无倒计时）；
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
  screenshot_sha256, model_fingerprint, elapsed_ms, status, error, decided_by, reason, ts`；
  审批事件（approved/denied）现在同时记录 `decided_by` 与 `reason`（auto → `decided_by=auto, reason=自动审批模式`；Web 手动 → `decided_by=web`）；
- 截图编码：`sanitize_screenshot` 使用 PNG `compress_level=3`（不再 `optimize=True`，避免大图 0.5s+ 编码占用动作时间）；脱敏/PNG artifact 语义不变；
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

- 本仓库不提供真实 OS 自动化实现（由本机 Windows supervisor/bridge 实现）；Web 审批坞见下文（API 完整）；
- 单工作区单活跃 bridge；新配对替换旧 bridge；
- 截图按配置区域脱敏，不做内容识别；调用方须将敏感区域写入 `redact_regions`；
- 原始参数保存在本地状态文件供桥执行，不通过 API/审计/账本暴露；
- Team/Subagent 不注册 CUA 工具。

## 单入口聊天触发（2026-12-15）

`POST /api/turn` 是唯一入口，不新建 flow 类型或第二页面。对“点击/输入/按键/滚动/截图/操作桌面应用”等显式电脑操作请求：

1. 系统先用 `partner/cua/intent.py` 做保守意图识别（代码/解释类请求不会误判）；
2. **CUA 关闭时**：不创建 Job、不调用模型，直接把安全拒绝说明写入同一对话气泡（配置 `enabled=true` + `allowed_apps` 后重试）；
3. **CUA 开启时**：走已有 `AgentLoop + ToolPipeline + computer_use`（与 `/api/agent/turn` 同一路径），不创建 worker Job；模型收到 `computer_use` 工具描述与 CUA 系统提示；
4. 每次动作前由 `CuaApprovalProvider` 创建 `pending_approval`；`cua_approval_mode=manual`（默认）时模型回合阻塞等待 Web 审批坞允许/拒绝；`auto` 时立即自动批准（`decided_by=auto`）并继续；Web/API 批准后 bridge 才能取走执行；拒绝/超时/取消/断线均 fail-closed；
5. 动作返回的脱敏截图会以 OpenAI `image_url` data URL 形式（降采样 ≤1024px、≤1.5MB JPEG）作为下一条 user image content 送回模型，供模型基于真实画面继续；
6. 模型最终回答写回该对话气泡；CUA 动作状态、审计事件和截图预览可在聊天页“电脑操作”面板查看（`/api/cua/approvals`、`/api/cua/actions`、`/api/cua/events`）。

### 审批与状态 UI（2026-12-17 起：审批坞在输入框上方）

- **审批模式**：`POST /api/turn` 新增 `cua_approval_mode: "manual" | "auto"`（缺省 `manual`；非法值 400）；
  `start_work` 写入 `intent_contract.cua_approval_mode` → `entry.cua_run` → `run_cua_turn` → `run_agent_turn` →
  `wrap_approval_provider` → `CuaApprovalProvider`；其他调用方缺省 manual；
- 前端 `composer-bar` 在「附件」**左侧紧邻**提供分段控件「手动审批 / 自动审批」（默认手动，localStorage `partner.cuaApprovalMode`；
  `.attach-btn{margin-right:0}` + `.cua-approval-mode{margin-inline-end:auto}`，模型/发送靠右），发送 `/api/turn` 时带 `cua_approval_mode`；
- **CUA 截图展示（2026-12-17）**：`bubble_view` 把 CUA 截图同时放入气泡正文图片（`images[].source="cua"`）与
  `attachments`（`source="cua"`, `action_id`, `/api/cua/actions/<id>/screenshot`，可下载/点开大图）；气泡正文/附件区
  `data-testid="work-attachments"` 同时展示；回复文本里的服务器 artifact 路径（`/…/state/cua/artifacts/<act>.png`）在投影时替换为
  「截图（见下方图片/附件）」，不向用户泄漏服务器路径；旧会话重投影即时生效（不改写历史记录）；
- **ApprovalDock**（`components/ApprovalDock.tsx`）：渲染在对话 thread 与 `.chat-composer` 之间（紧贴输入框上方），
  统一承载 CUA 待审批 + `/api/agent/approvals` 通用工具审批；无 pending 不渲染；
  - CUA 卡：标题「需要你审批」、`电脑操作 · <应用中文> · <动作中文>`（如 `Excel · 打开文件`）、参数摘要、倒计时、
    允许/拒绝；manual 且 `expires_at<=0` 时倒计时显示「等待你处理」；允许 `reason="网页手动批准"`、拒绝 `reason="网页手动拒绝"`；多张堆叠；`data-testid`：
    `approval-dock`、`cua-dock-approval`、`cua-dock-allow`、`cua-dock-deny`、`approval-dock-generic`；
  - 气泡内不再渲染 pending 审批卡（`WorkBubble` 移除 `cua-approvals-outside`/`CuaApprovals`）；running+pending 时保留
    「等待审批后继续操作电脑。」提示；批准/拒绝历史仍在动作详情（`已批准/已拒绝` + 操作人/理由）中显示；
- 待审批卡：显示 app、动作、参数摘要、倒计时、理由输入、允许/拒绝；批准/拒绝带 `reason` 进入审计；
- 动作状态流：pending_approval/approved/queued/running/done/failed/denied/cancelled/timed_out/expired；
- 截图预览：对最近有截图的动作加载 `/api/cua/actions/<id>/screenshot`，并显示 sha256 前缀；
- 审计事件流：可展开查看最近 `cua.*` 事件（`/api/cua/events`）；
- 审批只能在 Web session（`X-CSRF`）完成；bridge token 不能调用审批接口。

### 模型指纹（D11）

`partner/cua/fingerprint.py::model_fingerprint` 统一口径：显式配置的 `config/cua.json.model_fingerprint`（非空且非 `unknown`）优先，其次请求模型、实际 provider 模型，最后 `unknown`。`/api/turn` CUA 聊天、`/api/agent/turn`、CuaApprovalProvider 和审计行使用同一函数，因此审计指纹可以区分配置值与实际模型。

### bridge 替换审计（D9）

新 bridge 注册替换旧 bridge 时，旧的 approved/queued/running 动作会被置为 `failed/bridge_replaced`，并逐条追加 `cua.failed` 审计行（含 `reason=bridge_replaced`）与账本事件；不再出现只有 requested/approved 而状态 failed 的轨迹缺口。

### 自进化请求安全边界（P0-3）

对 Partner 自身的自进化/修改请求（`detect_self_evolution_request` 及 `partner/工作台/前端/气泡` + 修改类动词），`/api/turn` **不会启动 project_iteration chat Job，也不会在聊天任务里直接修改生产代码**。系统把请求交给 `feedback_observer.tick()` / 自进化队列，并在原对话返回安全说明；队列与进化面板负责后续隔离验证、审批、上线或回滚。CUA 意图优先走上面的 AgentLoop 路径，两者不混淆。

### direct_answer 不再留下影子 flow（D4）

`/api/turn` 的 direct_answer 由入口决策完成后，预创建的 flow 会被原地关闭为 `flow_type=direct_answer`、`status=completed`（清空 ready 节点、写 `node_summaries.entry_decision`），不再留下永不执行的 project_iteration 影子 flow 等待 20 分钟后被 reaper 置 failed。

## 本地能力桥（2026-12-15 增补）

- `computer_use` 工具新增 app=`local`，动作 `local_list` / `local_read` / `local_write` / `local_run`；
  （2026-12-18 再加 `local_open` 用默认程序打开视频/图片/PDF/文档、`local_view_image` 直接把图片显示给模型看，详见本节末尾。）
  `partner/routing/cua_intent.py` 识别本地文件/命令请求并路由到 `computer_use` flow。
- 这些动作仍走同一审批、审计、账本与气泡事件链；本地执行由 Windows 桥的 `cua_windows_backend.py`
  + `local_capabilities.py` 完成，根目录白名单与 `.ssh/.dsh/keys` 拒绝规则在桥侧配置（`config.json` → `local`）。
- `cua.json` 的 `allowed_apps` 要含 `local`、`allowed_actions` 要含 6 个 local 动作，模型才会看到并允许它们。
- 桥侧默认根目录为用户家目录；`local_run` 默认走 `cmd.exe /d /s /c`，命令超时与读写上限可在桥配置里收紧。
- 2026-12-18 增补：`local_open(path)`（用默认程序打开视频/图片/PDF/文档）与 `local_view_image(path, max_width?)`
  （把图片转成 ≤1024 宽 JPEG，经桥的 `screenshot_base64` 回传——服务端 `submit_result` 会像截图一样脱敏入库，
  模型以图片形式看到它，气泡也会显示附件）；微信 `Img` 目录的 `.dat` 为加密缓存，明确拒绝并提示在微信里点开。
- 坐标（2026-12-18）：`click/scroll/drag` 的 `x,y` 是**原始屏幕像素**；截图结果文本会给出屏幕分辨率
  （如 `2560x1440`）并说明图片按约 1024 宽等比缩放及换算公式；`CUA_SYSTEM_PROMPT` 与工具描述同步提示
  「点完再截图核对、没命中重新估算」。
- 截图裁切（2026-12-18）：`screenshot` 支持 `params.window: true`（裁到当前应用窗口）或
  `params.region: [x, y, w, h]`（屏幕像素矩形）；裁切后仍按约 1024 宽显示，小窗口文字更可读；
  `cua.json` `max_steps` 提到 28 以覆盖多步“看消息→点开→再看”的循环。
- 本机 `local.roots` 含 `D:\wechat`（微信文件/视频目录：`xwechat_files\<wxid>\msg\file\<年-月>\`、`msg\video\<年-月>\`），
  才能用 local_list/local_read/local_open/local_view_image 访问微信收到的文件。

## AgentLoop 步数预算与强制结论（2026-12-16）

- **预算**：`AgentLoop` 默认 `max_steps=8` 保持不变（非 CUA 路径不变）。CUA 路径（`partner/cua/chat_runner.py`）
  传 `max_steps=cua_max_steps(workspace)`：默认 **16**，优先级 `PARTNER_CUA_MAX_STEPS` > `config/cua.json.max_steps` > 16，
  clamp 到 **[8, 40]**，非法值回退下一来源，不抛异常；CUA 未启用时仍按非 CUA 的 8 步/2048 tokens 运行。
- **强制结论**：当 `max_steps` 步全部用于工具调用后，`AgentLoop` 追加一条 user 指令（「已达到工具步数上限；不要再调用任何工具；
  基于已经执行的操作与已有输出给出最终答复：完成了什么、结果在哪、哪些没做/未确认；不要声称未验证的事」），
  以 `tools=None` 再调用一次 `llm.chat`（同 CUA 4096 max_tokens；不执行任何工具调用）。
  - 非空文本 → `status="done"`、`text=该文本`、assistant message `done`、`turn/ended.reason=answered`；`entry.cua_run` 的
    `ok = bool(answer) and status=="done"` 语义无需新状态。
  - 调用异常或空文本 → 保留 `status="max_steps"` + 原文案「已达到工具调用上限（N 步），先给出当前能确认的结论。」+
    `error`（`final answer failed: ...` / `final answer empty`），assistant message `error`，流程 failed。
- **诚实性**：强制结论只基于 messages 中已有工具输出；提示词明确禁止声称未验证的事项；真正失败仍走失败/error。
- **提示词**：`CUA_SYSTEM_PROMPT` 增加一句「先确认工具/环境再动手，优先用一条命令完成；不要反复探测不存在的解释器。」（减少无效探测步数）。

## CUA 回执与中断恢复（2026-12-16）

- `computer_use.run` 标记为 **非幂等**（`idempotent=False`）：真实桌面写入/命令不可自动重放。
- `cua_run` 在返回前把结果原子写入 `<workspace>/state/cua/turn_results/<job_id>.json`（含 `event_id`、`output`）；
  handler 在独立线程执行，即使等待它的 asyncio task 已被取消，线程完成时仍会落盘回执。
- 恢复顺序（`worker_checkpoint`）：① 已有 ledger terminal summary → 直接结算；② Flow `node_outputs` 已有该节点输出 →
  按输出结算；③ CUA 回执存在且 `event_id` 匹配 → 按真实结果结算（继续 verify/compose/send，用户仍拿到答复）；
  ④ 非幂等且无结果 → 标记 `blocked`（`recovery/non_idempotent_unknown`，需人工核验，**不重放**）；
  ⑤ 幂等且无结果 → 取消并重放（记录日志：job/event/node/event_type/reason）。
- 取消/恢复路径记录明确日志：心跳丢失（job/flow/event/reason）、恢复结算来源、非幂等 blocked、幂等 cancelled。
- 详见 `docs/rsi/interfaces/worker-lease-heartbeat.md` 与证据 `docs-local/evidence/20261216-desktop-excel-fix/`。
## 按用户请求自动允许应用（auto-allowlist，2026-12-17 追加）

用户不需要手动改 `config/cua.json` 的白名单：消息里明确点名的应用会在这一轮被自动允许，并写回 workspace 的 `cua.json`，以后无需再改。

- **检测**：`partner/cua/allowlist.py::requested_apps(text)` 是确定性的（无模型调用、无 IO）。
  - `APP_ALIASES` 是"用户怎么叫这个应用"的唯一来源：`excel`（excel/xlsx/xls/电子表格/表格/工作簿）、
    `word`（word/docx/doc/文档/文字处理）、`powerpoint`（powerpoint/power point/pptx/ppt/幻灯片/演示文稿）、
    `notepad`（notepad/记事本/文本编辑器）、`edge`（edge/浏览器/browser/网页浏览器）、
    `wechat`（wechat/weixin/微信）、`calc`（calculator/calc/计算器）、
    `explorer`（explorer/文件资源管理器/资源管理器/文件管理器）。
  - 拉丁别名按 ASCII 词边界匹配（`password`/`document`/`words` 不算），CJK 别名按子串匹配。
  - 同一子句（以 `，,。;；!?！？` 分句）里的否定词（不要/不用/不需要/不必/无需/别/勿/don't/do not/never/without/no need）
    会取消该应用："打开记事本，不要打开 excel" ⇒ 只自动允许 `notepad`。
  - `AUTO_ALLOWABLE_APPS` = `APP_ALIASES` 的键；只有这些应用可被自动允许，其它名字忽略。
- **生效**：`events/entry.py::cua_prepare` 在 CUA 已启用且 `config.auto_allow_from_request` 为真（默认 **true**）时：
  - `request = params.request or contract.original_request` → `requested_apps(request)`；
  - `add_allowed_apps(workspace, named)` 把新应用原子写回 `<workspace>/config/cua.json` 的 `allowed_apps`
    （只改 `allowed_apps`，保留其它键；`allowed_apps` 为空时 `cua_enabled` 仍为假，不会自动开启功能）；
  - 返回 `allowed_apps`（生效集合）、`static_allowed_apps`、`auto_allowed_apps`、`allowlist_added`、
    `auto_allow_note`（如「已按你的请求自动允许应用：word（已加入白名单）」）与 `summary`；`cua_plan` 展示同一 summary；
  - `cua_run` 把 `auto_allowed_apps` 传给 `run_cua_turn → run_agent_turn → wrap_approval_provider → CuaApprovalProvider`，
    provider 用 `validate_action(..., extra_apps=auto_apps)` 放行；即使写盘失败，本轮也仍被允许（`extra_apps` 兜底）。
- **持久化**：`partner/cua/config.py::add_allowed_apps(workspace, apps)` 只过滤 `AUTO_ALLOWABLE_APPS`、去重、原子写
  （tmp + `os.replace`）；返回实际新增的应用；已存在返回 `[]`。可由 `auto_allow_from_request: false` 整体关闭。
- **审计/可见**：动作行新增 `allow_via` 字段：`"turn_request"` 表示该应用在用户本轮消息里被点名（因此被自动允许/写入白名单）；
  `""` 表示本轮未点名（只按静态白名单或其他方式允许）（`/api/cua/actions` 与 `public_action` 可见）。
  `cua_prepare` 的 `auto_allow_note` 写进计划/理解摘要，气泡可见。
- **本机组合**：`partner-win/cua_windows_backend.py` 的 `ALLOWED_APPS` 扩为
  `desktop, notepad, excel, word, powerpoint, edge, wechat, calc, explorer, local`，`_app_open(app, path)` 用各自
  `EXCEL.EXE/WINWORD.EXE/POWERPNT.EXE/msedge.exe/Weixin.exe/calc.exe/explorer.exe` 直接带文件参数启动并等标题含工作簿/文档名
  的窗口；`screenshot` 文本带 `(<app> window: <title or not found>)`。`win_cua_supervisor.py` 与 `config.json`
  的 `cua_apps` 同步扩充；桥默认已上报这些应用（仍受服务端白名单/审批约束）。
- **测试**：`tests/test_cua_auto_allowlist.py`（检测、否定、词边界、`validate_action(extra_apps)`、
  `add_allowed_apps` 幂等、auto/unnamed 审批、`cua_prepare` 自动允许/静态应用/开关关闭/功能关闭、`cua_run` 透传）。
- **验证（2026-12-17）**：`把word打开截张图给我`（`word` 不在静态 `allowed_apps`）→ `cua_prepare` 自动允许并写入
  `cua.json`；动作 `allow_via=turn_request`；真实桌面打开 `演示文档.docx`（2.8s，窗口标题含「演示文档」）并返回截图。

## Freefall-style engine (2026-12-22)

Status: the **partner (server) side** engine is implemented in this repository. It adds no
new user-visible page, route or navigation entry. The Windows bridge lives in the local
`partner-win` repository, which is **not** part of this repository; the bridge-side contract
below states what must still be implemented there. Nothing in this section claims the
Windows side is implemented. The decision record is
[ADR 0125](../adr/0125-freefall-cua-planner.md).

### Files and selection

- `partner/cua/commands.py` — Freefall-style line-command grammar shared by the planner,
  the risk gate and the instant API.
- `partner/cua/planner.py` — the streaming line-command planner (`FreefallPlanner`).
- `partner/cua/config.py` — engine/engine-mode/stream/max-seconds configuration.
- `partner/cua/chat_runner.py` — engine selection and seam wiring.
- `partner/cua/safety.py` — deterministic risk gate (message / deletion / payment /
  credentials / exit / system / credential-input categories, mode helpers).
- `partner/cua/instant.py` — no-model direct commands through the same service and gate.

`engine` selects the path:

| value | behavior |
|---|---|
| `freefall` (default) | `FreefallPlanner`: the model streams line commands that are parsed, gated and dispatched through the existing `computer_use` ToolPipeline. |
| `tool` | The previous tool-calling `AgentLoop` path, unchanged. Existing `computer_use` tool, approval and safety hooks are preserved. |

Selection precedence for `engine`: explicit call argument > `PARTNER_CUA_ENGINE` env >
`<workspace>/config/cua.json` `engine` > `freefall`. Selection precedence for `engine_mode`:
explicit argument > `PARTNER_CUA_ENGINE_MODE` > config > `drive`. `stream` and `max_seconds`
resolve the same way with `PARTNER_CUA_STREAM` and `PARTNER_CUA_MAX_SECONDS`.

### Configuration

```json
{
  "engine": "freefall",
  "engine_mode": "drive",
  "stream": true,
  "max_steps": 64,
  "max_seconds": 1800
}
```

| key | default / clamp | env | meaning |
|---|---|---|---|
| `engine` | `freefall` | `PARTNER_CUA_ENGINE` | `freefall` planner or `tool` AgentLoop. Invalid values fall through to the next source. |
| `engine_mode` | `drive` | `PARTNER_CUA_ENGINE_MODE` | `drive` / `dry_run` / `guide` / `background`; `dry-run` and `dry run` normalize to `dry_run`. `background` is accepted as a contract value but fails closed with `cua_background_unavailable` (HTTP 501) until the Windows accessibility bridge is available. |
| `stream` | `true` | `PARTNER_CUA_STREAM` | Let the planner consume SSE chunks when the provider exposes a stream API. |
| `max_steps` | `64`, clamp `[8, 400]` | `PARTNER_CUA_MAX_STEPS` | Planner rounds (each round may emit several command lines); for `engine: "tool"` it remains the AgentLoop tool-step budget. |
| `planner_model` | empty | `PARTNER_CUA_PLANNER_MODEL` | Optional Freefall planner model override. Empty follows the chat model; it does not affect the legacy `tool` engine. The selected model is shown by the live console when available. |

`max_steps` is reused, not duplicated. Invalid values fall through to the next source; no
configuration error is raised by the resolver functions.

### Streaming line commands

The planner prompt asks for one command per line and no prose. SSE chunks are fed to
`LineParser` as they arrive, and each complete line is executed immediately, in order,
inside the current round. A round ends at `done`, a step/time budget, a cancel signal, a
round-level refusal, or a model failure.

Grammar (all commands are English words; coordinates are raw screen pixels and the
attached screenshot carries a red 100-pixel grid):

```text
move X Y            click X Y [left|right|middle] [xN]     double X Y
drag X1 Y1 X2 Y2    scroll X Y DX DY (DY > 0 scrolls down)  inspect X Y W H
screenshot [window] type "text"                             press KEY[+KEY]
key KEY[+KEY]       paste (ctrl+v)                          wait MS (0-10000)
say "text"          note "text"                             done "summary"
point "label" | point X Y "label"                           clear
task add "..." | task done ID                               app "name" (alias: use)
open "app-or-path"  (app id, file path, or URL)
```

`move`, `click`, `double`, `drag`, `scroll`, `inspect`, `screenshot`, `type`, `press`,
`key`, `paste`, `wait` and `open` map to existing `computer_use` app/action/params
(`double` is a `click` with `count=2`; `inspect` is a screenshot with `params.region`;
`scroll` sends `x`, `y`, `dx`, `dy` and `delta`; `paste` is `key ctrl+v`). `say`, `note`,
`done`, `point`, `clear`, `task`, `app`/`use` are handled by the planner itself and never
dispatch a CUA action.

Parsing is lenient about what models actually write (bullets, numbering, inline backticks,
code fences, smart quotes, commas between numbers, `click(10, 20)`) but strict about
unclosed quotes, unknown verbs, over-long lines, out-of-range waits, negative/non-numeric
coordinates and bad key combinations. Lines that are plain prose are collected as prose
(they are not errors) so a turn can still finish with an answer.

Streaming behavior: when `stream` is true and the provider exposes a callable
`stream_chat`, the planner uses it. If streaming fails **before any command of the round
ran**, the planner retries the round once non-streaming. If commands already ran, the
reply is never replayed through a second request; the round ends with failure feedback.
Providers without a stream API use the non-streaming path directly.

Every dispatched line is a `computer_use` `ToolCall` through the caller's `ToolPipeline`,
so existing pre/post hooks, `PathGuard`/`ReadOnlyGuard`, the CUA approval provider,
session logging, audit, ledger and screenshots-as-model-images keep applying. The planner
never bypasses approval and never calls the bridge directly.

### Modes: drive / dry_run / guide

| mode | behavior |
|---|---|
| `drive` | Execute commands through the pipeline as above. |
| `dry_run` | Parse and record the planned `computer_use` calls (and a plan summary); never call the pipeline, never dispatch a bridge action. The screenshot does not change. |
| `guide` | Explain and point only: only `GUIDE_ALLOWED_COMMANDS` are accepted. Action commands are refused with feedback and never dispatched; a dedicated guide prompt tells the model it did not perform the action. |

The current guide set is `GUIDE_ALLOWED_COMMANDS = ("say", "note", "point", "clear",
"done")` from `partner/cua/commands.py`. `partner.cua.safety.mode_allows` reads that same
tuple lazily (fallback `{say, note, point, clear, done, open_links}` only when the grammar
module is unavailable). Unknown guide commands are refused (fail-closed). In `guide` and
`dry_run`, the planner does not invoke the pipeline at all for action commands.

Background mode contract: `background` is parsed and preserved by configuration/env resolution, but execution is intentionally unavailable in this repository. `run_agent_turn` / `run_cua_turn` fail before constructing or calling a bridge with `CuaError(code="cua_background_unavailable", status=501)`. This is not a fallback to `drive`, and no Windows bridge or accessibility backend is implemented here. The core MCP server is available over stdio JSON-RPC (`python -m partner.cua`) and delegates to `CuaService`; `cua_run_task` returns an explicit 501 until an entry executor is provided. The no-model instant fast path is wired into the CUA entry only with explicit `instant=true` configuration and `drive` mode; it retains ToolPipeline safety hooks, approval and audit.

### Risk gate (`partner/cua/safety.py`)

A pure, deterministic module: no model call, no I/O, no CUA-service import. The API is:

```python
RiskDecision(decision, category, reason, rule)        # frozen dataclass
classify_tool_action(app, action, params, *, task="", recent=())
classify_command(name, args=None, *, task="")
requires_confirmation(name, args=None, *, task="")    # True only for "confirm"
normalize_engine_mode(value)                          # drive | dry_run | guide
mode_allows(mode, command_name)                       # guide-safe filter
```

Decisions:

- `allow` — proceed under the normal approval mode;
- `confirm` — **must** be shown as a manual approval even when the approval mode is
  `auto`. The planner's `RiskApproval` routes such a call to a manual
  `CuaApprovalProvider` (`no_approval_expiry=True`), so the action stays pending until the
  user decides;
- `deny` — never dispatch; the pipeline is not invoked and the refusal reason is fed back
  to the model.

The planner calls `classify_tool_action` for every action before dispatch (including
`open`, `local_*`). A classifier exception is treated as a refusal by the planner's
`assess_action` (fail-closed). The instant API uses the same function.

Categories (English + Chinese keywords; `task` and `recent` refine decisions):

| category | examples | default |
|---|---|---|
| `message` | Enter after a preceding `type`; Ctrl/Cmd+Enter, Alt+S, Cmd+Shift+D; Enter in a messaging app; clicking Send/Submit/Reply/发送; `local_run` sendmail / mailto / HTTP POST; messaging-app clicks during a send task | `confirm` |
| `delete` | Shift+Delete / Cmd+Delete; bare Delete in a file-manager app or delete task; BackSpace in a destructive task; `local_write` without `append: true`; clicking Delete/Remove/删除; `rm` / `del` / `Remove-Item` on ordinary targets | `confirm` |
| `payment` | clicking Pay/Checkout/支付/确认支付/转账; typing a card-like 13-19 digit number; typing/clicking/`local_run` during a payment task | `confirm` |
| `credentials` | typing `sk-...`, `ghp_...`, `Bearer ...`, a password/secret assignment (`password` followed by `=` or `:`), `密码：...`, `验证码是...`; typing during a credential task | `confirm` |
| `credential_input` | typing into / clicking a field labelled password/token/验证码/密码 | `confirm` |
| `exit` | Alt+F4, Ctrl+W, Ctrl+Q, Ctrl+F4, Cmd+Q/Cmd+W; clicking Close/Quit/关闭/退出; shell `shutdown` / `reboot` / `logoff` / `exit` / `quit` | `confirm` |
| `system` | Win+R, Win+L, Ctrl+Alt+Delete; clicking Registry Editor/Format disk/注册表; `reg add|delete`, `sc stop`, `net stop`, `taskkill`/`Stop-Process`, `chkdsk`, `sudo`, `powershell -EncodedCommand`, `iex`/`Invoke-Expression`, `diskpart` scripts, `format` without a target | `confirm` |

`deny` (category `system`) is reserved for operations that cannot be undone:

- formatting a disk/device (`format C:`, `format /fs:ntfs D:`, `format.com E:`), `mkfs`;
- writing raw data to a device (`dd if=... of=/dev/...`, `of=C:` or `\\.\PhysicalDriveN`);
- `rm` with recursive flags on a filesystem root/system directory (`/`, `/*`, `~`,
  `$HOME`, `/home`, `/etc`, `/usr`, `/var`, `/bin`, `/dev`, `/boot`, a drive root);
- `del`/`erase`/`rd`/`rmdir` (and recursive `Remove-Item`) on a drive root or Windows
  system/user trees (`C:\`, `C:\*`, `C:\Windows`, `C:\Users`, `%SystemDrive%`, ...);
- `diskpart ... clean`, `vssadmin delete shadows`, `wmic shadowcopy delete`;
- **typed text** that spells one of the above commands (for example `type "rm -rf /"` or
  `type "format C:"`), because typing it into a terminal would execute it.

`shutdown`/`reboot`/`logoff` and `taskkill` are `confirm`, not `deny`: they can lose
unsaved work but the machine/filesystem is recoverable. Registry edits and service changes
are also `confirm`. `requires_confirmation` returns `True` only for `confirm`; a `deny` is
a hard refusal and callers must check `classify_command(...).decision == "deny"`.

`normalize_engine_mode` maps missing/empty and unrecognized values to the default `drive`
and accepts aliases such as `dry-run`, `dry run`, `plan`, `live`, `show`. `mode_allows`
allows everything in `drive` and `dry_run`; in `guide` it allows only guide-safe command
names.

### Instant commands (`partner/cua/instant.py`)

A small no-model grammar matched before any LLM call. It is an **internal API** (no web
route, page or navigation entry). Wiring status (2026-12-22): the API is implemented and
tested here, but **no production entry currently calls it** — `/api/turn` still routes CUA
intents to the planner/AgentLoop. A chat-entry fast path must pass the caller's safety hooks
and approval wrapper; wiring it in a layer that would bypass them is not acceptable. See
[ADR 0125](../adr/0125-freefall-cua-planner.md).

```python
InstantCommand(name, args, raw)
parse_instant(line) -> InstantCommand | None
is_instant(line) -> bool
run_instant(workspace, line, *, session_id="", provider="", approval_mode="manual",
            auto_apps=(), service=None) -> dict
```

Supported lines:

| line | CUA action | notes |
|---|---|---|
| `open <app or path>` | app `open` or `local` `local_open` | known aliases (excel, word, wechat, 微信, ...) resolve to app ids; a path-like target (separator, drive, `./`, known file extension) uses `local_open`. URLs and folder names are intentionally left to the planner. |
| `launch <app>` | app `open` | explicit app launch. |
| `screenshot`, `take a screenshot` | desktop `screenshot` | returns the action view, including `screenshot` path/sha256 when the bridge produced one. |
| `wait <ms|seconds>` | desktop `wait` | bare numbers are milliseconds; range 0-60000 ms. |
| `scroll up|down [N]` | desktop `scroll` | `{"delta": N*120, "direction": ...}`, default 3 notches. |
| `scroll X Y DX DY` | desktop `scroll` | vertical only (`DX` must be 0); `{"x","y","delta","direction"}`. |
| `press <chord>`, `key <chord>` | desktop `key` | e.g. `press ctrl+c`, `press alt+f4`; chord normalized. |
| `type <text>`, `paste <text>` | desktop `type` | `paste` uses the same type action (Partner has no separate paste action). Quote task-like text. |
| `click [X Y] [left|right|middle] [xN]`, `double [X Y]`, `right click [X Y]`, `double click [X Y]` | desktop `click` | `double` uses `count=2`. |

Anything that only looks like a command (`open the settings and turn on dark mode`,
`type a reply to Anna`, URLs, shell commands) returns `None` and goes to the planner.

`run_instant` maps the parsed command to one `computer_use` action, calls
`classify_tool_action` (so the same risk categories apply), then
`service.request_action(...)` and `service.wait_for_result(...)`:

- `allow` + `approval_mode="auto"` → `auto_approve=True` (the row is written already
  approved, `decided_by="auto"`); otherwise manual with `no_approval_expiry=True`;
- `confirm` → always manual pending (`auto_approve=False`, `no_approval_expiry=True`),
  even in auto mode;
- `deny` → `status="refused"`, no service call, no action created;
- an unparsed line → `status="unparsed"`.

Return shape: `{"ok", "status", "text", "action", "error"}` plus a `"risk"` dict
(`decision` / `category` / `reason` / `rule`). `status` is the CUA action status
(`done`, `pending_approval`, `failed`, `cancelled`, `timed_out`, ...) or the synthetic
`unparsed` / `refused` / `error`. A manual pending action is surfaced honestly as
`ok=False, status="pending_approval"`; the existing web approval dock decides it. Service
errors (`CuaError`) are returned as `status="error"` with the code in `error`. The
instant path has no shell-execution command and no model call.

Default app for pointer/keyboard/screenshot commands is `desktop`; `open`/`launch` target
the named app or `local`. `session_id` defaults to `cua:instant`, `model_fingerprint` to
the `provider` argument (or `instant`), and `auto_apps` is passed as `extra_apps`.

### Budgets, result statuses and cancel

- The planner enforces `max_steps` rounds and `max_seconds` wall clock. On exhaustion it
  makes one tool-free forced final-answer call; a non-empty answer becomes `done`, an empty
  or failed one becomes `max_steps` / `time_budget` with an honest error. Repeated rounds
  with no commands or text end with `ERR_CUA_PLANNER_EMPTY` (`error`).
- Planner result statuses: `done`, `cancelled`, `time_budget`, `max_steps`, `error`.
  `turn/ended.reason` is `answered` only for `done`.
- Cancel hooks on the server: `FreefallPlanner` takes `cancel_event` (a duck-typed event
  with `is_set()` or a callable) and checks it between streamed chunks and before each
  round; `run_cua_turn(...)` forwards `cancel_event`. If any CUA action returns status
  `cancelled`, the planner sets its own cancelled flag and ends with `status="cancelled"`.
- Existing per-action cancel: `POST /api/cua/actions/<action_id>/cancel` (Web session) /
  `CuaService.cancel(...)` marks the action cancelled and sets `cancel_requested`; the
  bridge heartbeat returns the cancelled ids; late results are rejected with 409. The
  planner then stops on the `cancelled` action status.
- Production probe (2026-12-22): `cua_run` in `partner/events/entry.py` builds a
  read-only `_cua_cancel_probe` and passes it as `cancel_event`. It reads the safety kill
  switch for the job scope and the durable job's `cancel_requested` flag (the existing
  `POST /api/cancel/<job_id>` endpoint), at most once every 0.5 s, and the planner checks
  it between streamed chunks and before each round. `tests/test_cua_cancel.py` covers the
  kill switch, job cancel, probe-error tolerance and the `cua_run` wiring. A stopped turn
  returns `status="cancelled"` and `cua_run` reports it as a failed (never successful)
  CUA result.
- Honest gap: there is no bridge-initiated stop request in the bridge protocol. The local
  bridge/desktop shell must route Esc×2/yield into the action cancel endpoint or the
  turn-level `POST /api/cancel/<job_id>` (see the bridge-side contract below). A stop that
  arrives while a single model call is still in flight takes effect when that call returns
  (the probe is checked between chunks/rounds), not by aborting the HTTP request itself.
- The budget defaults here supersede the historical values in the 2026-12-16 section above
  (`max_steps` is now 64 / clamp [8,400], wall clock 1800 s by default).

### CUA benchmark (2026-12-22)

`scripts/cua_bench.py` runs fixed, reproducible Freefall planner scenarios against a fake
bridge and emits `bench.json` plus `bench.md` under the selected output directory. The default
scripted-model mode measures only planner/command/safety overhead and must **not** be compared
as real provider latency. Live model probing is opt-in; unavailable/timeout models must be
reported as such, never replaced with fabricated timing. Benchmarks use the Partner
`chat/completions` planner path, so they are not directly comparable to external applications
that use the Responses API. No model default is changed by the benchmark.


The internal web renderer exposes an additive, authenticated live view at `/cua-live`.
It does not create a second product entry point or execution path:

- `GET /api/cua/live/state` returns the latest projected CUA actions, approval state, model/engine/mode, bridge status, and the latest in-memory frame.
- `GET /api/cua/live/stream` emits `state` SSE events when the projection changes and comment heartbeats otherwise; clients should reconnect after disconnects.
- `POST /api/cua/live/cancel` requires the existing web session and CSRF protection and cancels pending/active actions through `CuaService.cancel`.
- A paired bridge may instead push to `POST /api/cua/bridge/live/frame` with `X-CUA-Bridge-Token`; the server validates the existing bridge token, refreshes heartbeat liveness, accepts at most one 2 MiB JPEG/PNG frame in memory, and does not ledger or persist it. The bridge should sample around 4–5 fps and may drop frames under backpressure; action screenshots remain the durable evidence source.
The static page is a dependency-free HTML file with a frame viewer, model/engine/mode status,
action timeline, connection indicator and stop button. A frame is evidence of the latest
bridge submission only; it is not proof that a desktop side effect succeeded.

The server-side live projection currently derives actions from the durable CUA service. Planner
round text is optional and may be empty when not emitted by the planner.


This repository implements the partner-side engine, state machine, approval/cancel paths
and risk gate. The Windows input monitor and bridge behaviour below is **not implemented
here and is not claimed to be implemented**; it is the contract the lead must implement
locally in `partner-win` and wire to the partner side.

**Live-frame push contract:** when supported, the bridge may POST low-resolution JPEG/data URLs
to `/api/cua/live/frame` at roughly 4–5 fps while the console is being viewed. Include a source
label and timestamp. The server accepts only JPEG/PNG up to 2 MiB and retains one latest frame
in memory, without ledger/workspace persistence. Capture must stop on cancel, yield, disconnect,
or when the live view is no longer subscribed.

**Already implemented on the partner side (this repository):**

- CUA approval/state machine and audit: actions are created/approved/queued/running/
  terminal on the server; bridge tokens can register/heartbeat/poll/submit results but
  cannot approve.
- Per-action cancel: `POST /api/cua/actions/<action_id>/cancel`, terminal `cancelled`
  state, `cancel_requested` in heartbeat responses, late-result rejection.
- Planner stop on a cancelled action (`status="cancelled"`) and the caller-supplied
  `cancel_event` checks between streamed chunks and rounds. A cancelled action is never
  retried/replayed.
- Turn-level stop wiring: `cua_run` supplies a cancel probe backed by the safety kill
  switch and the job's `cancel_requested` flag. `POST /api/cancel/<job_id>` or the
  operator kill switch now stops a planning turn between chunks/rounds, including while
  no CUA action is in flight.
- Risk gate: `confirm` forces the manual approval provider even in auto mode; `deny` is
  short-circuited before the pipeline/bridge; the planner feeds refusals back to the model.
- Screenshot results carry `screenshot.path` and `screenshot_sha256` for honest surfacing.

**The lead must implement locally in `partner-win` (bridge; not in this repo):**

1. **Listen-only user input monitor** (e.g. Windows low-level keyboard/mouse hooks).
   It must ignore events injected by the bridge itself, must not block or consume user
   input, and should run while the bridge/desktop shell is active.
2. **Esc pressed twice → stop.** Two Esc key-downs within about 1 second (the Freefall
   reference window is 1.0 s) must mean stop: stop/release any synthetic input the bridge
   is holding, stop acting, stop taking new actions for the current run, and report the
   stop to the partner. Contract: the current action must end without being executed
   further and the run must stop; the user must see an honest cancelled/stopped result.
3. **User keyboard/mouse input → yield.** Any real user input while the bridge is acting
   stops the bridge immediately and is reported as a yield (the bridge is no longer
   driving); it must not continue with the next queued/planned action until the partner
   resumes with a new turn or an explicit resume. Do not swallow the user's input.
4. **Honor `cancel_requested`.** A heartbeat response listing the current action id means
   the partner already cancelled it: stop the action at once, release held keys/buttons,
   and do not execute the rest of that run. Submit a terminal result where the protocol
   allows; the server rejects late results after cancellation by design.
5. **Stop/yield wire signal.** The bridge has no web approval/cancel session; its token
   may only register/heartbeat/poll/result. The current server does **not** special-case a
   bridge "yield" or "stop" marker and has no bridge-authenticated stop endpoint. The lead
   must choose and implement one of:
   - (A) the `partner-win` desktop shell (which can hold a web session) calls the existing
     `POST /api/cua/actions/<action_id>/cancel` when Esc×2/yield is detected; the server
     already cancels the action and the planner already stops on the cancelled status; or
   - (B) add a bridge-authenticated stop/yield report (for example a reserved result error
     `user_stop` / `user_yield` and/or a heartbeat state) and teach the partner side to
     treat it as stop/yield instead of ordinary feedback (server change; not implemented
     here).
   The recommended minimal local change is: on Esc×2 or real user input the
   bridge/desktop shell aborts locally, releases held input, and calls the turn-level
   `POST /api/cancel/<job_id>` (when it knows the job) and, if an action is in flight, the
   action cancel endpoint. The turn-level call is now effective because `cua_run` supplies
   the cancel probe described above; the action-level call stops the in-flight action. A
   bridge that only holds the bridge token (no web session, no job id) still cannot report
   a stop without (B), a bridge-authenticated stop/yield report. Until it is wired through
   one of these channels, a local bridge stop alone does not reliably stop the partner run.
6. **Pointer fallback for instant commands.** Instant `click` / `scroll up|down` without
   explicit coordinates send no `x`/`y`; the bridge should use the current cursor position
   (`GetCursorPos`) when `x`/`y` are absent, or return an explicit error. This
   pointer-fallback behavior is also not implemented in this repository. The planner's
   coordinate commands always include `x`/`y`.
7. **No new user-visible route/navigation.** Stop/yield is bridge/desktop-shell behavior;
   it must not add a second page or entry. Approvals remain web-session/server-side only.

**Non-goals / not verified:** this repository contains no Windows bridge code, no Windows
input hook, no real-machine Esc×2/yield test and no claim that these bridge behaviors exist.

### Tests (2026-12-22)

- `tests/test_cua_safety.py` — risk categories, Chinese/English keywords, deny list,
  confirm-in-context, `requires_confirmation` semantics, mode normalization and guide
  filtering.
- `tests/test_cua_instant.py` — instant grammar valid/invalid lines, command→action
  mapping, auto/manual/confirm/deny execution through a fake service, result text and
  screenshot surfacing.
- `tests/test_cua_cancel.py` — the production cancel probe (safety kill switch, job
  `cancel_requested`, error tolerance) and the `cua_run` wiring.
- Grammar/planner/engine tests and existing CUA tests are maintained alongside the engine
  implementation; see `tests/test_cua_commands.py`, `tests/test_cua_planner*.py` and
  `tests/test_cua_engine*.py` when present.


## Windows 桥：停止信号、实时帧与实时控制台（2026-12-22）

- `POST /api/cua/bridge/stop`（`X-CUA-Bridge-Token` 校验；`kind` ∈ `stop` | `yield`）：桥检测到「Esc 连按两次（1 秒内）」或用户接管鼠标键盘时上报；服务端取消该会话的活跃动作并返回实时投影状态。
- `GET /api/cua/live/state` 与 `GET /api/cua/live/stream` 支持桥 token（`X-CUA-Bridge-Token`），返回 `viewers` 订阅计数；`POST /api/cua/live/frame`（web 会话）与 `POST /api/cua/bridge/live/frame`（桥 token）接收 ≤ 2 MiB 的 JPEG/PNG 作为内存中的「最新一帧」，不写 ledger / workspace。
- 本机桥（`partner-win/cua_bridge.py`，不在本仓库内）：运行中约 4–5 fps 推帧到 `/api/cua/bridge/live/frame`；`win_input_monitor.py` 用 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` 监听（只监听、不拦截）：Esc×2 → `stop`，其他键鼠输入 → `yield`，并忽略注入事件（`dwExtraInfo = OUR_TAG`）。
- `partner/web/auth.py`：未显式设置 `FLASK_SECRET_KEY` 时把随机启动密钥持久化到 `<workspace>/state/web_secret`（0600），避免每次重启 core 使浏览器会话失效（「发送消息失败」的 403 根因）；前端 `api.ts` 对非 GET 的 403 刷新 `/api/session` 后重试一次，并给请求加 25 秒超时。
- `partner/web/bubble_view.py`：Freefall 引擎的动作只保留 screenshot 描述（无 `url`）时，按 `action_id` 派生 `/api/cua/actions/<id>/screenshot` 作为气泡图片与附件 URL。
