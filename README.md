<div align="center">

# Partner · 通用 Agent Harness

### 本地优先的桌面 Agent · 工作区 / 工具 / CUA · 子 Agent 与审批 · 数据 / 评测 / 安全 · 远程扩展

</div>

Partner 是一个**本地优先的通用 Agent Harness**：桌面端启动本机核心，Agent 在你的工作区里读写文件、
执行命令、操作桌面应用（CUA）、并行调度子 Agent；每一步工具调用、审批、子 Agent 生命周期、证据与产物
都留痕、可审计、可回放。远程 Partner 是**显式连接的可选扩展**，用于远程执行/算力，不依赖、不静默替换本地数据。

仓库是公开仓库。本地私有数据（`docs-local/`、`benchmark/local/`、`config/`、运行工作区）不入库。
**push 前必须运行 `scripts/security/prepush_check.sh`**；任何密钥、令牌、内网地址、个人标识都不得提交。

---

## 1. 它现在是什么

- **桌面端是唯一用户入口**：`PartnerApp`（WinForms + WebView2，位于 Windows 本机 `partner-win`）启动本机
  Partner 核心并加载本地 UI；本地 Web UI（`127.0.0.1:8765`）是内部渲染/回退界面，仅 loopback；不再有第二套入口。
- **本地优先**：启动桌面端即启动本地 workspace / state / 日志 / CUA bridge / WebView2，不依赖系统 Python/Node，
  不依赖远程 Partner 服务（模型调用按本地配置联网）。首次运行完成模型、工作区与权限初始化。
- **远程是可选扩展**：显式连接后通过 `partner/web/host_api.py::PartnerHostClient`（health / capabilities /
  submit / job / events / SSE）使用远程执行或算力；远程仅 loopback 绑定，经 SSH 隧道或等价鉴权通道访问；
  未配置/断开/失败会显式提示，不静默降级；远程 workspace 与本地数据分离。
- **通用 Agent 能力**：工作区文件/命令工具、`computer_use`（CUA：desktop / notepad / excel / word / ppt / edge /
  wechat / calc / explorer / local）、审批、子 Agent 异步编排、数据与评测、安全策略。
- **持久化执行**：Web 进程与 Job executor 分离；Job 经 TaskGraph 租约 + fencing token 认领；崩溃后可恢复；
  助手气泡只追加、事件轨迹可折叠。
- **原生异步子 Agent**：父对话不阻塞，多个子 Agent 并行；树形命名与独立会话/上下文；支持补充消息（steer）、
  暂停/恢复、打断、取消、重试；子 Agent 完成后进入 `waiting_parent_approval`，父 Agent 必须显式
  approve/reject（可附理由/反馈），高风险动作仍走人工审批。
- **数据 / 评测 / 安全三底座**：统一数据模型与迁移、检索/lineage/导入导出/备份恢复/质量检查/脱敏；
  版本化评测集与确定性 runner、回放、版本对比、回归与 CI gate（cf-gate 仅作其中一个证据门适配器）；
  主/子 Agent 共用策略引擎、审批、沙箱、注入/恶意工具输出防护、密钥与日志脱敏、审计、预算/速率上限、
  紧急停止与远程鉴权。
- **Windows 安装体验**：每用户安装或可移植包、运行时自带、快捷方式、首次运行、日志/数据目录、升级/卸载与校验和
  （脚本与清单见 `desktop/windows/`；实机安装/升级/卸载由 Windows 本机复核，见“已知限制”）。
- **界面**：侧边栏`新对话 / 待办 / 子 Agent / 底座 / 改进（实验）/ 对话记录 / 系统`；`子 Agent` 为 HUD 时间线（分支/审批/等待/断线/操作），
  `底座` 浏览数据检索/质量/备份、评测 suites/runs/门禁、安全状态/审计/急停、桌面/远程状态；聊天页保留统一「计划 + Flow + 事件」气泡与输入框上方审批坞。
- **实验性研究资产**：`docs/rsi/**` 与 `benchmark/**` 保留为 RSI / 证据门的公开研究契约与确定性评测资产，
  退居次级/实验入口（`/improve` 的“实验”标签）；不影响通用 Agent Harness 主路径。

## 2. 快速开始

### Windows（推荐）

```powershell
# 在 Windows 本机 partner-win 环境：参考 desktop/windows/README.md
# 1) 构建/打包（自带 Python runtime、前端静态资源、CUA bridge、PartnerApp.exe）
# 2) 每用户安装到 %LOCALAPPDATA%\Programs\Partner（或使用可移植包）
# 3) 启动 PartnerApp → 首次运行检查（模型 / 工作区 / 权限）→ 开始对话
```

安装/升级/卸载脚本、清单与校验和见 [`desktop/windows/`](desktop/windows/)；当前交付与实机验证缺口见该目录 `GAPS` 说明。

### 开发运行（本仓库）

```bash
python -m partner.desktop.launcher --workspace <workspace>   # 本地核心：web + executor + first-run + health
# 或分步：bash scripts/runtime/partner_start.sh；前端：cd partner/web/frontend_src && npm test -- --run && npm run build
```

本地 UI：`http://127.0.0.1:8765/`（loopback）。远程扩展、CUA 与数据/评测/安全 API 见 `docs/rsi/interfaces/`。

## 3. 使用方式

```
用户消息（桌面端）──▶ 本地核心（web + executor）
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

- **工作区**：本地 workspace 保存 `state/`、日志、会话、产物与配置；首次运行检查模型/工作区/权限并给出明确状态。
- **工具与 CUA**：`computer_use` 每个动作按审批模式处理（`manual` 在输入框上方审批坞等待允许/拒绝；
  `auto` 自动批准并记录 `decided_by=auto`）；CUA 截图同时显示在消息气泡正文与可下载附件；审批/动作历史进入审计与动作详情。
- **子 Agent 与审批**：父 Agent 可同时运行多个子 Agent 并继续处理用户新消息；子 Agent 完成后等待父 Agent 审批，
  用户可在 HUD 时间线查看每个分支的状态/等待时间/审批并操作；高风险动作仍需人工审批。
- **数据 / 评测 / 安全**：`/api/data/*`、`/api/eval/*`、`/api/safety/*` 与对应 CLI/模块提供检索、备份恢复、
  版本化评测/回归 gate、统一策略与审计；`cf-gate` 作为独立证据门包/适配器接入（不内联规则）。
- **远程扩展**：桌面端显式连接远程 Partner Host（loopback + 隧道）；本地与远程 workspace 分离，断开显式提示。

## 4. 架构与目录

```
partner/
  desktop/        本地核心 launcher、first-run、远程扩展、桌面状态 API
  subagents/      原生异步子 Agent、持久化、父审批门、HUD 数据
  data_platform/  统一数据模型/迁移/检索/备份/质量/脱敏
  eval_platform/  版本化评测集、runner、对比、回归、CI gate
  safety/         策略引擎、沙箱、审批、注入防护、审计、预算、kill switch、远程/完整性
  web/            Web UI/API（内部渲染/回退）+ host API + 各 addon 路由
  event_flows/    声明式 Event Flow 定义
  cua/            CUA 服务、审批、脱敏、本地桥协议
  evolution/      证据门适配器（cf-gate 等）与实验性 lab
  tools/          工具注册/流水线/守卫
  index/          索引与 SQLite 存储
desktop/windows/  Windows 安装/升级/卸载/构建脚本与清单
scripts/          运行时、审计、安全与构建脚本
docs/rsi/         公开接口/证据/RSI 研究契约（实验性资产）
docs-local/       本地现状/决策/交接/证据（不入库）
```

- **Event / Flow**：Event 是最小执行步；Flow 是声明式动作配方（`partner/event_flows/`）。
- **Job / TaskGraph**：Job 是一次请求的执行单据；TaskGraph 负责节点/依赖/租约/fencing/预算/证据；
  worker 只认领 root Job，崩溃后从中间状态恢复。
- **模块化**：kernel → capability → domain → product → flows → web 六层依赖约束，由
  `scripts/check_architecture.py` 在 CI 中强制执行。

## 5. 数据 / 评测 / 安全

- **数据底座**：会话、消息、任务、工具调用、子 Agent、审批、claim/verdict、评测结果的统一模型与迁移；
  检索、来源/版本/lineage、导入导出、备份/恢复（含校验与损坏检测）、质量检查、保留/删除与脱敏。
- **评测底座**：版本化 suite/benchmark 与配置；确定性检查/回放/统计优先，LLM judge 仅作可选补充；
  保存 trace/结果/成本/时长；版本对比、回归检测、Markdown/JSON 报告与 CI gate；`cf-gate` 只是其中一个证据门适配器。
- **安全风控**：主/子 Agent 共用最小权限策略（子 Agent 不越权、不能改父配置/审批/裁判/账本）；文件/命令/网络
  沙箱与应用层限制；CUA 白名单与手动审批；提示词注入/系统指令篡改/恶意工具输出防护（保守启发式，非完美语义证明）；
  密钥与日志脱敏；审计账本；速率/成本/token 上限；紧急停止/取消；远程鉴权、loopback 与外泄防护；依赖/更新完整性校验。

## 6. 远程扩展（可选）

- 远程 Host API 见 `docs/rsi/interfaces/host_api.md`（`/api/host/health|capa...`）；loopback 绑定 + token；
  桌面端显式连接后经 SSH 隧道或等价受鉴权通道调用；未配置/断开/失败显式提示，不静默降级。
- 远程数据与本地 workspace 分离，不自动覆盖本地或服务器数据；远程鉴权/重试/超时/预算由安全底座与运行层处理。

## 7. Windows 安装 / 升级 / 卸载

- 每用户安装或可移植包：自带 Python 运行时与前端静态资源、本地 CUA bridge、快捷方式、版本文件、日志/数据目录；
  首次运行检查；卸载保留用户数据并提供清理选项；构建脚本可复现、产物带 SHA256 清单与校验。
- 详见 [`desktop/windows/README.md`](desktop/windows/README.md)；签名的自动更新器/代码签名若不可得，以哈希校验 + 文档诚实标注。

## 8. 已知限制与缺口

- **Windows 实机安装/升级/卸载、代码签名/自动更新器**：远程 Linux 环境只能交付脚本、清单与哈希；实机验证由 Windows 本机完成，未验证项见 `desktop/windows/GAPS.md`。
- **CUA 锁屏边界**：Windows 锁屏/无活动桌面时 `BitBlt`/`SendInput` 失败（err=6/err=5）属系统安全边界，需解锁后操作。
- **安全启发式**：注入/恶意工具输出检测是保守词法/模式级，不构成语义完备证明；OS 级沙箱以应用层限制 + 文档说明为界。
- **子 Agent**：maxDepth=1 / maxActive=8 为默认配置；重启恢复/孤儿回收/父审批队列已实现核心状态机，跨进程/长时运行边界见证据 `gaps`。
- **数据/评测底座**：以增量模块 + 现有存储适配落地；历史表/旧格式未全部迁移，覆盖范围与未迁移项见证据。
- **远程**：仅提供显式连接/状态/失败提示与 host API 复用；不内置公网暴露或自动发现。
- **实验性 RSI 资产**：`docs/rsi/**` 与 `/improve` 的“实验”标签为次级研究入口，非产品主路径；`cf-gate` 为独立包，verdict/audit 规则不在 Partner 内联。
- **授权/第三方清单**：见 `LICENSE`、`desktop/windows/THIRD_PARTY.json`（由 `python -m partner.ops licenses` 生成）与依赖锁定；缺失项会列在证据 gaps 中。

## 9. 开发与验证

```bash
python -m pytest -q                         # 后端测试
cd partner/web/frontend_src && npm test -- --run   # 前端测试
bash scripts/ci.sh                          # 全量 CI（后端 + 前端 + 文档 + 架构 + 安全等）
python tools/build_docs_catalog.py && python scripts/check_docs.py
bash scripts/security/prepush_check.sh      # push 前必须
```

- 变更协议、文档边界、受保护文件与证据规范见 [`AGENTS.md`](AGENTS.md) 与 `docs/rsi/`。
- 本地现状/决策/交接/证据在 `docs-local/`（不入库）；架构决策见 `docs-local/decisions/`，公开 ADR 见 `docs/rsi/adr/`。
