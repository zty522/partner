---
id: rsi_interface_safety
title: 统一安全风控底座（策略引擎 · 审批 · 沙箱 · 注入防护 · 审计 · 预算 · 急停 · 远程/完整性）
tier: L1
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, interface, safety, policy, sandbox, approval, injection, audit, budget, kill-switch]
schema_ref: ""
max_chars: 9000
---

# 安全风控底座（`partner/safety/`）

主 Agent 与子 Agent 共用的统一策略/审批/审计层；**默认拒绝未知能力/未知工具/未知角色**；审批底线不可被配置移除；坏配置 fail-closed。
本模块提供真实引擎 + API + 测试；**注意：默认 pipeline 接线仍是后续集成点**（见“集成状态/gap”），不能把“模块存在”当成“全部路径已强制”。

## 策略引擎（`policy.py`）

- 能力：`fs.read`、`fs.write`、`shell`、`cua`、`network`、`memory`、`judge`、`ledger`、`config`、`subagent`。
- 角色：`main`（父）、`subagent`（子）、`read_only`；`Principal` 树（parent/child/depth），**子有效能力 = 角色能力 ∩ 父能力**；子恒禁 `judge`/`ledger`/`config`；父无 `subagent` 能力/超深/超宽则 spawn 拒绝。
- `decide(principal, action, resource, context)` → `Decision{effect: allow|deny|ask, rule, reason, requires_approval, metadata}`。
- 受保护路径：`config/safety.json`、审批/审计/ledger、CUA 配置、host token 等；审批不能覆盖硬 `deny`（`approve` 尝试越权 → `ok=false` + 审计 `safety.approval_rejected`）。
- 配置：`<workspace>/config/safety.json`（或 `PARTNER_SAFETY_CONFIG`）；坏配置 → 仅 `fs.read/memory` 并审计 `safety.config_error`（fail-closed）。

## 沙箱与应用层限制（`sandbox.py`）

- 文件：路径穿越/symlink/根 confinement/deny glob；命令：分段头 allow/deny + 危险模式（`rm -rf /`、`curl|sh` 等 20+）+ 默认拒；网络：scheme/host allowlist + SSRF 拦截（metadata/私网/loopback/混淆 IP/`resolved_ips`）；子进程环境 `scrub_env`/`safe_subprocess_env`。
- `os_limits_report()` 明确列出**应用层校验**与 OS 级（seccomp/AppContainer/ACL/防火墙/DNS pinning/rlimit）的差异；当前无 OS 级强制。

## 注入 / 恶意工具输出（`injection.py`）

- 保守启发式：指令覆盖/系统提示篡改/密钥外传/审批绕过/危险命令/角色标记/隐藏字符/编码载荷/Markdown 外泄等。
- `high` → `quarantine`（移除命中行 + `<untrusted_tool_output>` 包裹）；`medium` → `warn`；`min_severity` 可调；`guard_tool_result`/`InjectionGuard` 可作 post-hook。
- 边界：不 OCR 截图；新措辞/多轮/编码变体可绕过；有误报可能；**不是语义完备防护**。

## 密钥 / 日志脱敏（`secrets.py`）

覆盖 API key/token/Bearer/PEM/`sk-`/`ghp_`/AKIA/JWT/URL 凭据/key=value/email/手机/私有路径/workspace 路径；finding 仅 masked；`check_config_values`、`audit_requirements`、`redact_file`；与 `cua/redact.py`、`ops` 对齐。

## 审计 / 预算 / 急停

- 审计 `audit.py`：独立追加式 JSONL 哈希链 + 头锚点（`PARTNER_SAFETY_ANCHOR_DIR` 可外置）；`verify()` 检测篡改/截断/坏行；写入前脱敏。
- 预算 `budget.py`：`tool_call/turn/tokens/cost_usd/subagent` 按 job/agent/tree 上限；软阈值 `ask`、硬上限 `deny`（审批不能越硬上限）；用量账本 `usage.jsonl`（坏行 fail-closed）。
- 急停 `KillSwitch`：损坏文件视为 engaged；scoped cancel token；急停时 `authorize`/预算/spawn/pipeline 全部 deny。

## 远程 / 外泄 / 完整性

- `remote.py`：loopback-only bind、Host token（env 或 `<ws>/state/host/token`；未配置 503、错误 401、常量时间）、base URL 校验、egress 默认全拒上传（白名单例外）、密钥/私有路径/base64/超限/workspace 文件自动上传拒绝。
- `integrity.py`：离线 release manifest（SHA256/bytes/路径逃逸/缺失/更新源 HTTPS+白名单；签名只记录不验签）、requirements/pyproject 静态审计（不可信 index、`--trusted-host`、直接 URL/VCS/本地路径、deny 包、未 pin、缺 hash）、`lock_hash`、`network_used=false`。

## 服务门面与 API

- `SafetyService(workspace)`：`authorize/authorize_tool/authorize_tool_call/approve/approve_cua/check_output/scan_secrets/redact/charge/charge_tokens/engage_kill_switch/request_cancel/explain/status/audit_read/audit_status/hooks/approval_gate/spawn_child/reload`；`SafetyPolicyPreHook`、`SafetyOutputPostHook`、`SafetyApprovalGate`（deny 不触达 fallback；ask 委托现有 provider 并写 `safety.approval`；CUA auto 只放行只读动作）。
- HTTP（`partner/web/safety_api.py`，已由 app.py 注册；Web session + CSRF，Host token 不替代 session）：`GET /api/safety/status`、`/audit`、`/decisions`、`/kill-switch`、`/budget`、`/policy/explain`（GET/POST）、`POST /api/safety/kill-switch`（engage 必须带 reason）。
- UI：侧边栏「底座」→ 安全（状态、审计、预算、急停/解除；急停需填写原因）。

## 测试与真实样例

- 110 passed：`test_safety_policy.py`(19)、`test_safety_sandbox_remote.py`(12)、`test_safety_injection_secrets.py`(48)、`test_safety_audit_budget.py`(12)、`test_safety_service.py`(10)、`test_safety_integrity_api.py`(9)；相关既有回归 55 passed。
- 样例（`docs-local/evidence/20261217-desktop-harness/safety/`）：策略 allow/deny/ask、子主体能力裁剪、审批越权拒绝、注入 quarantine、预算软/硬阈值、急停 fail-closed、远程 loopback/SSRF/egress、manifest/requirements 审计、哈希链 verify。

## 集成状态与 gap（重要，2026-12-17 更新）

- **已接线**：
  - `/api/safety/*` 路由（app.py）；策略/沙箱/注入/审计/预算/急停/远程/完整性模块与测试、样例。
  - **子 Agent 默认 runner**（`partner/subagents/runner.py`）：每个子 Agent 使用 `read_only` 安全主体（仅 `fs.read`/`memory`，无 `config`/`judge`/`ledger`/`shell`/`cua`），挂 `SafetyPolicyPreHook` + `SafetyOutputPostHook`（工具输出注入/密钥扫描）；模型步前检查 kill switch，启动前检查 kill switch（命中返回 `ERR_SUBAGENT_STOPPED`，不调用模型）。
  - **主 Agent 输出守卫**：`agent_api._pipeline` 与 CUA 流（`events/entry.cua_run` 注入 hooks → `cua.chat_runner`）挂 `SafetyOutputPostHook`，工具结果进入模型前做注入 quarantine + 密钥脱敏。CUA 包不 import safety（避免 cua↔safety 环；由 events 层注入）。
  - **CUA 手动审批完整接线（2026-12-17 追加）**：`events/entry.cua_run` 在 `approval_mode=manual` 时注入 `SafetyPolicyPreHook`（+ output guard）与 `SafetyApprovalGate`（包住既有 CUA 审批 provider；deny 不创建 CUA action，ask 走网页审批，审批记录写 `safety.approval`）；CUA 流程启动前检查 kill switch（命中 fail-closed，提示「安全急停已触发」，不调用模型/bridge）。
  - **CUA 自动审批**：仍走用户选择的 CUA auto 路径 + output guard + kill switch；默认安全 auto 策略仅允许 `screenshot/wait/local_list/local_read`，与产品「自动审批」允许 open/click/key/local_run 冲突，故 auto 未套用 `SafetyApprovalGate`（**明确 gap，待统一策略口径**）。
- **仍未强制接线（gap）**：
  - 主 Agent/CUA `auto` 模式的 `SafetyApprovalGate`（策略口径冲突，见上）；非 CUA `/api/agent/turn`（`agent_api._pipeline`）目前只挂 output guard，未挂 policy pre-hook/approval gate。
  - executor/AgentLoop 的 `charge_tokens`、job 级 `check_kill`、预算硬上限在真实运行路径未强制；子 Agent 的 `max_children`/树预算/父链审批门未接入 `spawn_child`（manager 的 maxActive/maxDepth 仍生效）。
  - 高风险子 Agent 审批走独立队列/HUD，未并入 `/api/agent/approvals` 或 CUA 坞。
  - **结论：子 Agent 只读策略 + 全路径输出守卫 + 急停（子 Agent/CUA 流）已强制；CUA manual 策略+审批门已强制；CUA auto 策略、非 CUA agent_api 策略门、预算/token 计费仍为部分接线，不能声称所有路径已强制策略。**
- 沙箱为应用层；注入检测为启发式；manifest 不验签、不联网核验上游；无 SBOM/传递依赖解析；审计锚点默认在工作区内（需外置锚点抗整体重写）；预算 `check→record` 非原子；`/api/safety/*` 无速率限制。
