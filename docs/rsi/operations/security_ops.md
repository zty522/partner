---
id: rsi_operations_security_ops
title: 安全与可运维基线（凭据/沙箱/spill/诊断）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, security, operations, credentials, sandbox, diagnostics]
schema_ref: ""
max_chars: 16000
---

# 安全与可运维基线（G11）

原则：**引用而不是值、fail-closed、输出有界、失败可归因**。实现集中在
`partner/ops/`（kernel 层，仅 stdlib；不依赖平台专属机制）。

## 凭据引用（credentials）

- 代码只写引用：`secret://NAME` 或 `env:NAME`；`CredentialRef.parse()` 拒绝字面量；
- `resolve()` 才从环境读取值，`describe()` 只返回引用状态（永不返回值）；
- `redact()` 清除常见 token/key/Bearer/私钥格式；`assert_clean()` 用于发布前检查；
- Event 运行日志的 `sanitize()` 对自由文本也做 redaction：**日志里不出现 key 值**，
  键名命中 token/password/secret 时整值替换为 `[REDACTED]`。

## 沙箱与受限执行

- 既有三档沙箱：`static`（语法/编译）、`subprocess`（临时目录+超时）、`bwrap`（可用时）；
- `ConfinedArgv`：argv 列表执行（`shell=False`）、二进制 allowlist、拒绝 shell 元字符/
  换行、拒绝 workspace 外绝对路径、过滤环境变量、超时与输出上限；适合 benchmark/doctor
  等“可执行但不可任意 shell”的场景。

## 输出有界与取证（spill）

`bound_output(text, max_chars, spill_dir)`：超限时只返回有界 head+截断标记，完整文本写入
`0600` 的 spill 文件并返回 sha256/原字数/路径——对话/回执不被大输出撑爆，证据仍可回读。

## Compaction seam

`Compactor` 协议 + `DeterministicCompactor`：保留最近消息、每条限长、总预算内收敛；
后续可替换为模型压缩 provider，调用方不变。

## Telemetry 与日志

- `partner.ops.telemetry.emit()`：只写本地 `state/telemetry/events.jsonl`，字段递归 redaction、
  截断，超过大小自动轮转 `.1`；
- `scan_secrets(paths)` 可扫描日志/回执中的密钥模式；
- 外部内容隔离：外部来源按数据处理（见 research/active learning），不当作指令；凭据只经引用解析。

## 有界诊断与启动归因

- `python -m partner.ops.doctor --workspace <ws>`：检查 workspace 可写、磁盘、host token 权限、
  config JSON、jobs/telemetry、telemetry 密钥扫描；输出 JSON，失败退出 1；
- `startup.explain(exc, stage=...)`：把 `ModuleNotFoundError`、`PermissionError`、
  `EADDRINUSE`、配置/token 错误映射为 `cause/next_action/retryable`，用于启动失败归因与
  doctor/运维报告，而不是只打印 traceback。

## 验收

`tests/test_ops_security.py`：凭据引用与 redaction（含 Event 日志自由文本）、ConfinedArgv
拒绝 shell/越界、spill 文件 0600 与截断、compaction 预算、telemetry redaction/轮转/扫描、
启动错误归因、doctor 健康/坏配置。真实 workspace doctor 输出 `ok=true`，host token 权限 0600。
