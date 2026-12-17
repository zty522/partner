---
id: rsi_interface_ops_readiness
title: 上线保障（诊断 · 隐私/遥测 · 许可证清单 · 恢复与回滚就绪 · SHA256 清单校验）
tier: L1
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, interface, ops, diagnostics, privacy, telemetry, licenses, recovery, integrity]
schema_ref: ""
max_chars: 9000
---

# 上线保障（`partner/ops/`）

跨平台的上线运维底座；与 Windows 安装脚本（`desktop/windows/`）、安全完整性（`partner/safety/integrity.py`）互补。

## 能力

- **诊断** `diagnostics.py`：离线、结构化、脱敏（api key/Bearer/email/密钥/私有路径），包含 app/python/platform、workspace/磁盘、state/sessions/logs/backups 大小、config 摘要（CUA apps/actions、provider 列表、是否配置 key——**不含 key**）、最近错误 job（脱敏）、隐私/安全开关；`write_diagnostics` 原子写 `<ws>/state/diagnostics/diagnostics.json`。kernel 层本地脱敏实现（不依赖 product cua）。
- **隐私/遥测** `telemetry.py`：`<ws>/config/privacy.json`；**默认 `telemetry=false`**；本版本不做任何网络上传（`network_upload=false`）；`record_local_event` 仅在开启时写本地 `state/telemetry/events.jsonl`；消息文本默认不落盘，`include_message_text=true` 才记录。
- **许可证/第三方清单** `licenses.py`：从 `pyproject.toml`/requirements + 本机 importlib metadata 生成清单（direct/installed/unknown）；未识别许可证显式标 `UNKNOWN (verify before release)`，不假装合规。
- **恢复/回滚就绪** `recovery.py`：只读检查（backup 列表/latest、running/queued job 样本、pending CUA 动作、恢复/回滚建议步骤）。
- **SHA256 清单** `licenses.write_manifest` / `verify_manifest`：逐文件哈希、路径逃逸/缺失/篡改/来源 allowlist 校验；供 release/Windows 包校验复用（`desktop/windows/verify_manifest.py` 同思路）。
- **CLI**：`python -m partner.ops [--workspace <ws>] {status|diagnostics|privacy [--telemetry on|off]|licenses|verify-release <manifest> [--root] [--source]}`；`verify-release` 失败退出 1。

## 证据

- `tests/test_ops.py` 5 passed；`docs-local/evidence/20261217-desktop-harness/ops/`：`REPORT.md`、`pytest_ops.log`、`THIRD_PARTY.json`（直接依赖 8 项 + 已安装 73 项；未知许可证 0）。

## 上线保障 gap（与本模块 + desktop/safety 共同承担）

- **未做/未验证**：Windows 实机安装/升级/卸载与回滚（脚本已交付，实机由 lead）；代码签名与自动更新器；崩溃转储自动收集/上报；真实模型供应商故障/超时/重试的端到端演练；安装包内 runtime pin 需发布前填入；OS 级沙箱；安全测试（第三方渗透）与完整 SBOM/传递依赖；遥测上传（刻意不做，若未来做需显式 opt-in + 隐私评审）。
- **已做**：诊断、隐私开关（默认关、无上传）、许可证清单、release/安装包 SHA256 校验、恢复/回滚就绪检查、备份/恢复（data_platform）、provider 失败/超时处理沿用现有 LLM 层（未新增统一重试策略，列 gap）。
