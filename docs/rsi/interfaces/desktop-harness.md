---
id: rsi_interface_desktop_harness
title: 桌面优先本地核心与远程扩展（PartnerApp / launcher / Host API）
tier: L1
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, interface, desktop, launcher, remote, host-api, windows, install]
schema_ref: ""
max_chars: 9000
---

# 桌面优先本地核心与远程扩展

2026-12-17 起（ADR 0120）：**桌面端是唯一用户入口**；本地 Web UI 是内部渲染/回退（loopback）；远程 Partner 是显式可选扩展。
桌面壳复用现有 `PartnerApp`（WinForms + WebView2，位于 Windows 本机 `partner-win`）；不新建第二套壳/runtime/数据库。

## 本地核心

- 启动：`python -m partner.desktop --workspace <ws> [--home <desktop-home>] [--port 8765] [--app-exe <PartnerApp.exe>]`
  （`partner/desktop/launcher.py`）：复用现有 `run_partner_web.py` + `run_executor.py`（与 `partner_start.sh` 同 env，清 `PARTNER_OLLAMA_*`），
  不依赖系统 Python/Node（打包时自带 runtime），不依赖远程 Partner；无全局 pkill、不新建数据库。
- 首次运行：`partner/desktop/first_run.py` 只读检查 + 非破坏初始化（桌面 home/workspace 目录、`*.example` 配置、marker、模型/CUA/host-token 状态；不返回密钥、不允许路径越界）。
  `GET /api/desktop/first-run`、`POST /api/desktop/first-run/init`（`/api/desktop/status` 可见）。
- ready 协议：`<desktop home>/run/ready.json`（schema `partner.desktop.ready/v1`）：`status=starting|ready|stopped|failed`、`url`、`health_url`、`workspace`、`pid/web_pid/executor_pid/app_pid`、`owned/reused_core`、`first_run`、`error`、时间戳；不含密钥。
- 环境/参数（PartnerApp）：`PARTNER_DESKTOP_URL/HEALTH_URL/READY_FILE/WORKSPACE/HOME/LOG_DIR/MODE/PROTOCOL/APP_PROTOCOL`；
  `PartnerApp.exe --url <url> --ready-file <ready> --workspace <ws> --mode local`（零改动路径：PartnerApp 无参数加载固定 `http://127.0.0.1:8765/`）。
- 健康：`GET /healthz` 必须返回 `{ok:true}` 且 workspace 匹配；同 workspace 已有健康核心则复用（`reused_core:true`, `owned:false`，不杀）；不同 workspace/非 Partner 监听 → 显式退出 3。
- 退出码：0 已停止、1 通用、3 端口/workspace 冲突、4 核心启动失败、5 app 启动失败、64 用法。`--plan/--status/--stop` 可用于诊断/停止。
- 单实例/桌面 home：`partner/desktop/paths.py` 校验 profile 名与路径（`safe_join`，拒绝覆盖外部路径）。

## 远程扩展（可选，显式）

- `partner/desktop/remote.py` 复用 capability 层 `partner/host/client.py::PartnerHostClient`（与 `partner/web/host_api.py` 同一实现；`partner.host.tokens` 管 token）。
- Host API（`docs/rsi/interfaces/host_api.md`）：health/capabilities/submit/job/events/SSE；**loopback 绑定**，经 SSH 隧道或等价受鉴权通道访问，不暴露公网。
- 连接必须显式：`GET /api/desktop/remote/status` 永不自动连接；`POST /api/desktop/remote/connect` 校验 loopback/配置并返回明确状态：
  200 成功；400 配置/地址非法；409 未配置；502 鉴权/不可达/操作失败（`remote.state="failed"` + 显式 error）。未配置/断开/失败**不静默降级**。
- 远程 workspace 与本地分离（独立 remote cache）；不自动上传本地文件/workspace，不覆盖服务器或本地数据。

## 桌面 API（`partner/web/desktop_api.py`，已由 app.py 注册）

`GET /api/desktop/status`、`GET /api/desktop/first-run`、`POST /api/desktop/first-run/init`、`GET /api/desktop/remote/status`、`POST /api/desktop/remote/connect`、`POST /api/desktop/remote/disconnect`；Web session + CSRF，路径约束/脱敏。

## Windows 安装 / 升级 / 卸载（`desktop/windows/`）

- 每用户安装（`%LOCALAPPDATA%\Programs\Partner`，无需管理员）或 `-Portable`；`install.ps1/install.cmd`、`upgrade.ps1`、`uninstall.ps1`、`prepare_runtime.ps1`、`build_manifest.py`、`verify_manifest.py`、`launch.cmd`。
- 安装前严格校验包（SHA256/路径逃逸/缺文件/未列出文件/aggregate）→ 暂存并逐文件复核 → 备份 + 原子切换（失败回滚）→ `version.json`/`.partner-install`/`data-dir.txt` → 数据目录 → 开始菜单快捷方式 + HKCU 卸载项 → 保留 1 份备份。
- 升级：仅允许非降级（`-AllowDowngrade` 显式），同版本修复；备份旧安装，失败回滚，保留数据/配置；升级后回滚为手工（gap）。
- 卸载：**默认保留用户数据**（workspace/config/state/logs/remote）；`-PurgeData` 显式清理；只处理本安装的进程/快捷方式/注册表项。
- 运行时：`prepare_runtime.ps1` 按锁文件/参数固定 SHA256 校验后解包 python-build-standalone，安装 `requirements-runtime.txt` 并写 `requirements.lock.txt`/`RUNTIME_INFO.json`；`python-runtime.lock.json` 需在发布前填入实际 pin。
- 哈希：`manifest.json`（逐文件 SHA256/size/组件/aggregate/secret scan/gaps）+ `SHA256SUMS`；构建脚本确定性（`--built-at`/固定排序）；`verify_manifest.py --strict`。
- PartnerApp.exe + WebView2 依赖 + `PartnerApp.cs` 从 `partner-win` 复制到包内 `partnerapp/`（`build_manifest.py --update`）；C# 侧建议改动与零改动路径见 `desktop/windows/README.md` §4 / `GAPS.md` §C。

## 已知限制（诚实 gap）

- **Windows 实机安装/升级/卸载、PowerShell 执行、Defender/SmartScreen、WebView2、真实 CUA 端到端**：Linux 远程环境无法验证，由 Windows 本机 lead 复核；证据中只记录静态/配置/哈希校验。
- 代码签名与自动更新器未交付（无证书/更新 feed）；当前以 SHA256 清单 + 文档校验；`unsigned` 视为显式 gap。
- `partner-win` 现有自动批准 CUA supervisor 必须改为手动审批后再打包；CUA 默认关闭，launcher 不自动启动 CUA。
- 远程连接为进程内状态（重启后需重新连接）；隧道由用户/运维管理；SSE 回放有界。
- 桌面 home 的默认每用户数据路径与 PartnerApp 的 C# 适配（ready/error/stop/单实例/WebView2 userDataFolder）需 partner-win 实机接线。
