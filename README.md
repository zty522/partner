<div align="center">

# Partner · 通用 Agent Harness

### 本地优先的桌面 Agent · 工作区 / 工具 / CUA · 子 Agent 与审批 · 数据 / 评测 / 安全 · 远程扩展

</div>

Partner 是一个**本地优先的通用 Agent Harness**：桌面端启动本机核心，Agent 在你的工作区里读写文件、
执行命令、操作桌面应用（CUA）、并行调度子 Agent；每一步工具调用、审批、子 Agent 生命周期、证据与产物
都留痕、可审计、可回放。远程 Partner 是**显式连接的可选扩展**，用于远程执行/算力，不依赖、不静默替换本地数据。

仓库是公开仓库。本地私有数据（`docs-local/`、`benchmark/local/`、`config/`、运行工作区、API 配置）不入库。
**push 前必须运行 `scripts/security/prepush_check.sh`**；任何密钥、令牌、内网地址、个人标识都不得提交。

---

## 1. 快速开始（GitHub 命令行安装）

环境要求：**Git**；**Python 3.10 及以上**（安装脚本会创建独立虚拟环境 `.venv`，不改动系统 Python，
不需要 sudo / 管理员权限）。Linux、macOS 与 Windows（PowerShell）都可直接安装。

### 1.1 安装

**Linux / macOS** — 一行安装：

```bash
curl -fsSL https://raw.githubusercontent.com/zty522/partner/main/scripts/install.sh | bash
```

**Windows（PowerShell）** — 一行安装：

```powershell
irm https://raw.githubusercontent.com/zty522/partner/main/scripts/install.ps1 | iex
```

也可以先 clone 再执行脚本（便于阅读脚本、指定目录或分支）：

```bash
git clone https://github.com/zty522/partner.git
cd partner
bash scripts/install.sh                          # Linux / macOS
```

```powershell
git clone https://github.com/zty522/partner.git
cd partner
powershell -ExecutionPolicy Bypass -File scripts\install.ps1   # Windows
```

安装脚本会：

1. 把仓库克隆到 `~/.partner`（Windows：`%USERPROFILE%\.partner`）；目录已是 Partner 仓库时改为
   `git pull --ff-only` 更新；
2. 在 `<安装目录>/.venv` 创建独立虚拟环境，并 `pip install -e .` 安装 Partner 与依赖；
3. 装好 `partner` 命令：Linux/macOS 生成 `<安装目录>/bin/partner` 并链接到 `~/.local/bin/partner`
   （不在 PATH 时会提示把 `~/.local/bin` 加进 PATH）；Windows 生成 `<安装目录>\partner.cmd`；
4. 打印启动方式、访问地址与 API 配置说明。

安装目录默认 `~/.partner`，可用 `--dir`（Windows 用 `-InstallDir`）或环境变量 `PARTNER_INSTALL_DIR` 指定；
`--repo`、`--branch`、`--python` 分别指定仓库地址、分支与 Python（Windows 为 `-RepoUrl`、`-Branch`、`-Python`）；
`--bin-dir`（`-BinDir`）指定命令链接目录。重复运行安装脚本即升级；用户数据（工作区、日志、API 配置）
不在代码目录内，更新不会动它们。详见 `bash scripts/install.sh --help`。

### 1.2 启动

```bash
partner
```

Windows PowerShell：

```powershell
cd $env:USERPROFILE\.partner
.\partner.cmd
```

启动后在浏览器打开 **<http://127.0.0.1:8765/>**。终端会打印工作区、访问地址，并在本地服务就绪后提示
「已就绪」。`Ctrl+C` 停止；默认只监听本机回环地址。

常用参数（`partner --help` 查看全部）：

```bash
partner --port 9000            # 换端口（默认 8765）
partner --workspace ~/my-ws    # 指定工作区
partner --status               # 查看运行状态
partner --stop                 # 停止后台服务
partner --version              # 查看版本
```

默认工作区：Linux/macOS 为 `~/.local/share/partner-desktop/workspace`，Windows 为
`%LOCALAPPDATA%\Partner\workspace`；可用 `--workspace` 或环境变量 `PARTNER_WORKSPACE` 指定。
日志在 `<工作区>/logs/` 下（`launcher.log`、`web.log`、`executor.log`）。

### 1.3 第一次使用：配置模型

打开页面后，在**对话输入框旁点「API 设置」按钮**，填写 `base_url`、`model` 与 API Key 并保存即可开始对话。
配置保存在 `<工作区>/config/api.json`，属于本地私有数据，不会入库、不会被提交；界面与日志不会回显密钥。

### 1.4 界面

左侧导航只有**「对话」**：包含「新对话」与对话记录。聊天页保留统一「计划 + Flow + 事件」气泡与
输入框上方的审批坞。没有待办、子 Agent、底座、改进、系统等多套导航页面。

---

## 2. 它现在是什么

- **本地优先，一个入口**：命令行启动 `partner` 即启动本机核心（Web 服务 + Job executor + 工作区 / 状态 /
  日志 / CUA bridge），网页控制台（`127.0.0.1:8765`，仅 loopback）是用户界面；不依赖远程 Partner 服务
  （模型调用按本地配置联网）。首次运行完成工作区与示例配置初始化。
- **远程是可选扩展**：显式连接后通过 `partner/web/host_api.py::PartnerHostClient`（health / capabilities /
  submit / job / events / SSE）使用远程执行或算力；远程仅 loopback 绑定，经 SSH 隧道或等价鉴权通道访问；
  未配置/断开/失败会显式提示，不静默降级；远程 workspace 与本地数据分离。
- **通用 Agent 能力**：工作区文件/命令工具、`computer_use`（CUA：desktop / notepad / excel / word / ppt /
  edge / wechat / calc / explorer / local）、审批、子 Agent 异步编排、数据与评测、安全策略。
- **持久化执行**：Web 进程与 Job executor 分离；Job 经 TaskGraph 租约 + fencing token 认领；崩溃后可恢复；
  助手气泡只追加、事件轨迹可折叠。
- **原生异步子 Agent**：父对话不阻塞，多个子 Agent 并行；树形命名与独立会话/上下文；支持补充消息（steer）、
  暂停/恢复、打断、取消、重试；子 Agent 完成后进入 `waiting_parent_approval`，父 Agent 必须显式
  approve/reject（可附理由/反馈），高风险动作仍走人工审批。
- **数据 / 评测 / 安全**：统一数据模型与迁移、检索/lineage/导入导出/备份恢复/质量检查/脱敏；
  版本化评测集与确定性 runner、回放、版本对比、回归与 CI 检查；主/子 Agent 共用策略引擎、审批、沙箱、
  注入/恶意工具输出防护、密钥与日志脱敏、审计、预算/速率上限、紧急停止与远程鉴权。
- **Windows 桌面打包安装（可选）**：每用户安装或可移植包、运行时自带、快捷方式、首次运行、日志/数据目录、
  升级/卸载与校验和（脚本与清单见 `desktop/windows/`；实机安装/升级/卸载由 Windows 本机复核，见“已知限制”）。
- **实验性研究资产**：`docs/rsi/**` 与 `benchmark/**` 保留为公开研究契约与确定性评测资产，非产品主路径，
  不影响通用 Agent Harness 的使用。

---

## 3. 使用方式

```
用户消息（网页控制台）──▶ 本地核心（web + executor）
                            │
                   entry decision（1 次模型调用）
                  ┌─────────┴──────────┐
           direct_answer          project_iteration
           直接回答                 Event Flow 执行
                                      │
                             TaskGraph / Event / Flow
                             worker 认领 · 租约 · 恢复
                                      │
                      子 Agent 并行（可选）→ 父审批门 → 汇总
                                      │
                         工作气泡（结果 / 产物 / 轨迹）
```

- **工作区**：本地 workspace 保存 `state/`、日志、会话、产物与配置；首次运行会初始化工作区并在
  `config/` 下放示例配置（`api.json.example` 等，不含真实密钥）。
- **模型配置**：在对话页输入框旁的「API 设置」填写 `base_url`、`model` 与 API Key，保存到
  `<工作区>/config/api.json`。
- **工具与 CUA**：`computer_use` 每个动作按审批模式处理（`manual` 在输入框上方审批坞等待允许/拒绝；
  `auto` 自动批准并记录 `decided_by=auto`）；CUA 截图同时显示在消息气泡正文与可下载附件；审批/动作历史进入审计与动作详情。
- **子 Agent 与审批**：父 Agent 可同时运行多个子 Agent 并继续处理用户新消息；子 Agent 完成后等待父 Agent 审批，
  用户可查看每个分支的状态/等待时间/审批并操作；高风险动作仍需人工审批。
- **数据 / 评测 / 安全**：`/api/data/*`、`/api/eval/*`、`/api/safety/*` 与对应 CLI/模块提供检索、备份恢复、
  版本化评测/回归检查、统一策略与审计。
- **远程扩展**：桌面端显式连接远程 Partner Host（loopback + 隧道）；本地与远程 workspace 分离，断开显式提示。

---

## 4. 架构与目录

```
partner/
  desktop/        本地核心 launcher、first-run、远程扩展、桌面状态 API、`partner` 命令行入口（cli.py）
  subagents/      原生异步子 Agent、持久化、父审批门、HUD 数据
  data_platform/  统一数据模型/迁移/检索/备份/质量/脱敏
  eval_platform/  版本化评测集、runner、对比、回归、CI 检查
  safety/         策略引擎、沙箱、审批、注入防护、审计、预算、kill switch、远程/完整性
  web/            Web UI/API（网页控制台）+ host API + 各 addon 路由
  event_flows/    声明式 Event Flow 定义
  cua/            CUA 服务、审批、脱敏、本地桥协议
  evolution/      实验性演进/研究模块（非主路径）
  tools/          工具注册/流水线/守卫
  index/          索引与 SQLite 存储
desktop/windows/  Windows 打包版安装/升级/卸载/构建脚本与清单
scripts/          运行时、审计、安全与构建脚本；install.sh / install.ps1 为 GitHub 命令行安装脚本
docs/rsi/         公开接口/研究契约（实验性资产）
docs-local/       本地现状/决策/交接/证据（不入库）
```

- **Event / Flow**：Event 是最小执行步；Flow 是声明式动作配方（`partner/event_flows/`）。
- **Job / TaskGraph**：Job 是一次请求的执行单据；TaskGraph 负责节点/依赖/租约/fencing/预算/证据；
  worker 只认领 root Job，崩溃后从中间状态恢复。
- **模块化**：kernel → capability → domain → product → flows → web 六层依赖约束，由
  `scripts/check_architecture.py` 在 CI 中强制执行。

---

## 5. 数据 / 评测 / 安全

- **数据底座**：会话、消息、任务、工具调用、子 Agent、审批、claim/verdict、评测结果的统一模型与迁移；
  检索、来源/版本/lineage、导入导出、备份/恢复（含校验与损坏检测）、质量检查、保留/删除与脱敏。
- **评测底座**：版本化 suite/benchmark 与配置；确定性检查/回放/统计优先，LLM judge 仅作可选补充；
  保存 trace/结果/成本/时长；版本对比、回归检测、Markdown/JSON 报告与 CI 检查。
- **安全风控**：主/子 Agent 共用最小权限策略（子 Agent 不越权、不能改父配置/审批/裁判/账本）；文件/命令/网络
  沙箱与应用层限制；CUA 白名单与手动审批；提示词注入/系统指令篡改/恶意工具输出防护（保守启发式，非完美语义证明）；
  密钥与日志脱敏；审计账本；速率/成本/token 上限；紧急停止/取消；远程鉴权、loopback 与外泄防护；依赖/更新完整性校验。
- **隐私与数据位置**：代码、工作区、日志、会话与 API 配置都在本机；`config/api.json`、`**/api.json`、`**/.env`、
  `docs-local/`、`benchmark/local/` 等被仓库规则排除/保护，不会提交。不要手动把密钥写进代码、文档或提交信息。

---

## 6. 远程扩展（可选）

- 远程 Host API 见 `docs/rsi/interfaces/host_api.md`（`/api/host/health|capa...`）；loopback 绑定 + token；
  桌面端显式连接后经 SSH 隧道或等价受鉴权通道调用；未配置/断开/失败显式提示，不静默降级。
- 远程数据与本地 workspace 分离，不自动覆盖本地或服务器数据；远程鉴权/重试/超时/预算由安全底座与运行层处理。

---

## 7. Windows 桌面打包安装 / 升级 / 卸载（可选）

- 与第 1 节的 GitHub 命令行安装不同，`desktop/windows/` 提供的是**打包版桌面安装器**：自带 Python 运行时与
  前端静态资源、本地 CUA bridge、快捷方式、版本文件、日志/数据目录；首次运行检查；卸载保留用户数据并提供
  清理选项；构建脚本可复现、产物带 SHA256 清单与校验。
- 详见 [`desktop/windows/README.md`](desktop/windows/README.md)；签名的自动更新器/代码签名若不可得，
  以哈希校验 + 文档诚实标注。

---

## 8. 已知限制与缺口

- **Windows 实机安装/升级/卸载、代码签名/自动更新器**：远程 Linux 环境只能交付脚本、清单与哈希；
  实机验证由 Windows 本机完成，未验证项见 `desktop/windows/GAPS.md`。
- **Windows 命令行安装脚本 `scripts/install.ps1`**：2026-12-18 已在 Windows 11 实机完成端到端验证
  （Git + Python → clone → venv → `pip install -e .` → `partner` 启动 → 「API 设置」写入模型 →
  对话一轮）；如需 Git 可先装 Git for Windows（脚本会提示）。打包版 `desktop/windows/` 安装器仍待
  实机复核（见 `desktop/windows/GAPS.md`）。
- **CUA 锁屏边界**：Windows 锁屏/无活动桌面时 `BitBlt`/`SendInput` 失败（err=6/err=5）属系统安全边界，需解锁后操作。
- **安全启发式**：注入/恶意工具输出检测是保守词法/模式级，不构成语义完备证明；OS 级沙箱以应用层限制 + 文档说明为界。
- **子 Agent**：maxDepth=1 / maxActive=8 为默认配置；重启恢复/孤儿回收/父审批队列已实现核心状态机，跨进程/长时运行边界见证据 `gaps`。
- **数据/评测底座**：以增量模块 + 现有存储适配落地；历史表/旧格式未全部迁移，覆盖范围与未迁移项见证据。
- **远程**：仅提供显式连接/状态/失败提示与 host API 复用；不内置公网暴露或自动发现。
- **实验性研究资产**：`docs/rsi/**` 与 `benchmark/**` 为次级研究入口，非产品主路径。
- **授权/第三方清单**：见 `LICENSE`、`desktop/windows/THIRD_PARTY.json`（由 `python -m partner.ops licenses` 生成）与依赖锁定；缺失项会列在证据 gaps 中。

---

## 9. 开发与验证

从源码运行（开发模式）：

```bash
python -m partner.desktop --workspace <workspace>          # 本地核心：web + executor + first-run + health
# 或：partner --workspace <workspace>（安装脚本装好后）
# 或分步：bash scripts/runtime/partner_start.sh
# 前端：cd partner/web/frontend_src && npm test -- --run && npm run build
```

本地 UI：`http://127.0.0.1:8765/`（loopback）。远程扩展、CUA 与数据/评测/安全 API 见 `docs/rsi/interfaces/`。

```bash
python -m pytest -q                         # 后端测试
cd partner/web/frontend_src && npm test -- --run   # 前端测试
bash scripts/ci.sh                          # 全量 CI（后端 + 前端 + 文档 + 架构 + 安全等）
python tools/build_docs_catalog.py && python scripts/check_docs.py
bash scripts/security/prepush_check.sh      # push 前必须
```

- 变更协议、文档边界、受保护文件与证据规范见 [`AGENTS.md`](AGENTS.md) 与 `docs/rsi/`。
- 本地现状/决策/交接/证据在 `docs-local/`（不入库）；架构决策见 `docs-local/decisions/`，公开 ADR 见 `docs/rsi/adr/`。
