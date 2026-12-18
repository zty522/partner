# Partner

[English](README.md) | 中文

Partner 是一款开源、本地优先的通用 Agent Harness。一个 `partner` 进程在本机运行 Agent 循环、工作区工具、桌面操作（CUA）、子 Agent 与持久化 Event Flow Job；`http://127.0.0.1:8765/` 的网页控制台是唯一用户入口。

文档：[docs/README.md](docs/README.md)

## 开发者预览

Partner 处于 _开发者预览_ 阶段，正在快速迭代。**未来将出现破坏兼容性的变更。**

运行前请阅读 [AGENTS.md](AGENTS.md) 与 `docs/` 中的安全说明。密钥、令牌、内网地址与个人标识不得提交：本地私有数据（`docs-local/`、`benchmark/local/`、`config/`）不入库。

## 运行

### 一行安装

环境要求：**Git**、**Python 3.10 及以上**。安装脚本会创建独立的 `.venv`，不改动系统 Python，无需 sudo / 管理员权限。

Linux / macOS：

```sh
curl -fsSL https://raw.githubusercontent.com/zty522/partner/main/scripts/install.sh | bash
```

Windows（PowerShell）：

```powershell
irm https://raw.githubusercontent.com/zty522/partner/main/scripts/install.ps1 | iex
```

启动本机核心并打开控制台：

```sh
partner
```

打开 <http://127.0.0.1:8765/>。首次使用：点输入框旁的 **API 设置**（或左侧栏最底部的 **设置**），填写 `base_url`、`model` 与 API Key；配置保存在 `<工作区>/config/api.json`，不会入库、不会回显。`partner --help` 查看端口、工作区、`--status` 与 `--stop`。

Windows 上安装器还会安装桌面壳（`<安装目录>\app\PartnerApp.exe`），并在桌面与开始菜单创建 **Partner** 快捷方式：双击即可启动核心并打开窗口（关闭窗口会停止核心）。Linux / macOS 使用上面的浏览器页面。

### 设置与数据存放位置

左侧栏最下方只有一项——**设置**。设置里有三节：

- **远程服务器**（可选）：通过 SSH 隧道连接另一台机器上的 Partner 核心（`ssh -N -L 8766:127.0.0.1:8765 user@host`）。远程只是功能之一，不连时 Partner 在本机独立运行。
- **API 配置**：与输入框旁「API 设置」同一张表单（默认 provider、模型、Key）；Key 只写不读，存在 `<工作区>/config/api.json`。
- **安装与位置**：安装目录、工作区、桌面数据根目录、对话记录目录，带复制 / 打开文件夹（打开文件夹需要有图形界面的本机）。

对话记录存放在 `<工作区>/conversations/` 下的 JSON 文件里（例如 Windows 的 `%LOCALAPPDATA%\Partner\workspace\conversations`，服务器上的 `~/partner_workspace/conversations`）；侧栏按最新排序，打开某条对话时才按需加载。

### 从源码运行

```sh
git clone https://github.com/zty522/partner.git
cd partner
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
partner
```

`partner` 是 `pip install -e .` 安装的命令行入口；打包安装路径见 `scripts/install.sh` / `scripts/install.ps1`。

## 安装位置

| 系统 | 安装目录（代码 + `.venv`） | `partner` 命令 | 工作区（配置、状态、日志） |
|---|---|---|---|
| Linux / macOS | `~/.partner` | `~/.local/bin/partner` | `~/.local/share/partner-desktop/workspace` |
| Windows | `%USERPROFILE%\.partner` | `%USERPROFILE%\.partner\partner.cmd` | `%LOCALAPPDATA%\Partner\workspace` |

安装路径可用 `--dir` / `-InstallDir` 与 `--bin-dir` / `-BinDir` 修改；工作区可用 `--workspace <目录>` 或
`PARTNER_WORKSPACE=<目录>` 指定。桌面数据根目录（Windows 为 `%LOCALAPPDATA%\Partner`，其它系统为
`~/.local/share/partner-desktop`）还包含 `config/`、`run/`、`logs/`。API Key 写在
`<工作区>/config/api.json`，不会离开本机。 Windows 的桌面壳位于 `<安装目录>\app\`（见 `desktop/windows/app/README.md`）。

## 社区与支持

- 通过 [GitHub Issues](https://github.com/zty522/partner/issues) 提交反馈或 bug 报告。

## 参与贡献

工作契约与验证规则见 [AGENTS.md](AGENTS.md)。

## 开发

先读[文档索引](docs/README.md)与 [AGENTS.md](AGENTS.md)。

`bash scripts/ci.sh` 运行完整检查（compileall、pytest、前端测试、文档检查、benchmark fast、flow 定义、field wiring、发布与架构检查）；前端在 `partner/web/frontend_src`（`npm test -- --run`、`npm run build`）。

`docs/` 入库；`docs-local/`、`benchmark/local/` 仅本地保留。每次 push 前运行 `scripts/security/prepush_check.sh`。

## 许可证

[Apache-2.0](LICENSE)
