# Partner 现状审计与收敛方案（2026-12-07）

> 只读审计，未改动任何代码。审计对象：`<user>@<cluster-host>:22226` 上的 `~/partner`（v0.7.0）。
> 证据来自：代码静态盘点、git 状态、import/编译/测试收集检查、配置与引用计数。

## 0. 一句话结论

Partner 的问题不是"某个功能没写好"，而是**规模失控 + 没有干净基线 + 验收靠人盯**，于是出现"机制全有、效果全未证"。
好消息：**代码本身没有腐烂**——主包能 import、173 个未提交改动全部能编译、1615 个测试可收集。这是可以收敛的，不需要重写。

## 1. 事实盘点

### 1.1 规模（已经是一个平台，不是一个项目）
- **590 个 .py / 180,710 行 / 70 个顶层模块 / 180 个测试文件**
- 重心：`evolution` 29.5k 行(78 文件)、`events` 29.5k(44)、`governance` 20.3k(59)、`runtime` 8.4k(29)、`benchmark` 7.4k(41)、`core` 6.7k、`application` 6.5k。
- 含义：前三个模块约占 44% 代码量。复杂度集中在这里，任何单点改动都难判断影响面。

### 1.2 运行状态：现在是停的
- 没有 partner 进程；`systemctl` 无活动 unit（`0 loaded units`）。
- `deploy/partner-instance-native.service` 用 `/home/os/miniconda3/bin/python`（**别的用户路径**），当前用户 `<user>` 下直接起会踩坑。
- 可用环境：`~/miniconda3/envs/partner`（Python 3.10.18）。

### 1.3 健康度（能救的证据）
- `import partner` → OK，`__version__=0.7.0`。
- 关键模块 `events / runtime.event_worker / application.service / adapters.direct_api / web.app / world_model.client` 全部 import OK。
- 173 个未提交改动的 .py **全部 `py_compile` 通过**（rc=0）。
- `pytest --collect-only`：**1615 个测试可收集**；7 处 collection error（`benchmark/research`、`benchmark/social`，大概率是可选依赖缺失，非语法问题）。

### 1.4 未提交 WIP（当前最大风险）
- **216 个文件未提交，166 files changed，+11,377 / −1,354 行。**
- 集中：`events` +6,375/26 文件、`runtime` +2,233/10、`adapters` +959/2、`presentation` +390/2、`messaging` +234/3。
- 最后改动时间：代码约 **2026-11-05 18:30**，`temp.md` 18:41。
- 含义：有一整批功能开发完但**没提交、没打 tag、没验收**。现在任何回滚都困难，等于踩在沙子上。

### 1.5 文档/细节债
- `docs/temp.md` 4,976 行、70+ 条问题，**编号重复**（问题 28/30/31/32/37 都出现多次）。
- `docs/current_status.md` 最新停在 **10-09**，而 `temp.md` 记到 **11-05** → 文档事实源已分叉。
- `docs/fix_progress.md` 有 "2026-**01**-06" 的日期错字。
- **63 个 `.bak* / .orig / *~` 备份文件**（partner 49、engineering 8、scripts 4、benchmark 2）。

## 2. "使用 / 效果 / 细节"三层问题

| 层 | 具体表现 | 根因 |
|---|---|---|
| 使用 | 入口太多（QQ/Web/CLI/TUI/5 实例/共享 worker），没有一条稳；现在干脆起不来 | 复杂度花在"接入口"，没花在"走通一条路" |
| 效果 | 几乎每项都是"已实现、效果未证明"（项目迭代/主动学习/自进化）；世界模型与 jev 明确 shadow，无决策增益证据 | 贪广不深；闭环断半路；反馈慢 |
| 细节 | 216 未提交、重复编号、陈旧文档、日期错字、63 个备份文件、service 指向别人家路径 | 没有守门人：进没进、算不算完成，无硬规矩 |

## 3. 删除牵涉面（决定删除是"rm 一下"还是"动核心"）

### 3.1 世界模型 + jev（你要删的）
引用密度高、且**耦合进主循环 flow**：
- `event_flows/cycle.py` 21 处、`events/core_v1.py` 17 处、`world_model/` 19 处、`event_flows/builtins.py` 9 处、`cli/world_model_cli.py` 25 处、`events/benchmark.py`/`events/cycle.py`/`events/orchestration.py`/`events/v5_research.py` 各 3–5 处，`evolution/world_model_*.py` 若干。
- **结论：不能直接 rmdir。** 正确做法是"从 cycle flow 里摘除 → 重接主链 → 再删模块"，预计动 6–10 个文件，必须配合回归测试。

### 3.2 其他输入渠道（你要收到的"唯一入口=网页"）
- 引用计数：`qq` 636、`cli` 583、`wechat` 30、`messaging` 29、`social_video` 28、`tui` 27、`browser_video` 24。
- **结论：QQ/CLI 引用密度高，但大多集中在各自模块内**（`messaging/`、`cli/`、`social_video/`），可以按模块剥离，不必改核心事件流。真正的主干是 `application/service.py` 的统一 `submit()`。

## 4. 目标架构（按你的新决定）

```
            ┌─────────────────────────────┐
   用户 ───▶ │  唯一入口：Web（partner/web） │
            └──────────────┬──────────────┘
                           ▼
              application.service.submit()   ← 统一受理（保留）
                           ▼
              Event Runtime（events/runtime）  ← 主干（保留）
                           ▼
        LLM 统一调用 call_model → adream (localhost:3000, deepseek-flash)
                           ▼
              产物 + 网页展示（报告/进度/回执）
```

要做的三刀：
1. **入口收敛**：只留 Web；停用/删除 QQ、CLI/TUI、social_video、wechat。
2. **砍掉影子机制**：删除 `world_model` 与 `jev`，并从主循环 flow 重接。
3. **模型切换**：主 LLM 走 adream。

## 5. 模型切换的前置阻塞（必须先解决）

- adream：`http://localhost:3000`，模型 `deepseek-flash`（OpenAI 兼容）。
- **实测：`localhost:3000` 在 GPU 服务器 `<cluster-host>` 和本机都 Connection refused。**
  → 需你确认 adream 网关到底跑在哪台机器。**若它在你本地/Adream 宿主、而 partner 在 GPU 服务器，`localhost` 是不通的**，需要端口隧道（如 `ssh -L 3000:...`）或把网关也部署到服务器/同网可达地址。
- 配置落点：`config/api.json`（主 LLM 与 `default_provider`）、`config/model_services.json`（jev/world_model，将随删除一并清理）。
- 安全：密钥只写本地 config，**不打印、不入 git、不进文档**。

## 6. 收敛路线（阶段 B/C，一次只动一刀）

- **B1 立基线**：把 216 个未提交改动分类（保留/半成品/丢弃），打一个**本地** tag 作可回退点（按 AGENTS.md 不 push）。
- **B2 救活最小链**：修正 service 里的 python 路径 → 起 Web → 单实例 → 一条"提交→执行→产物→网页展示"的链端到端绿一次。
- **B3 换 adream**：确认端点可达后写 `api.json`，用同一条链验证真实模型调用成功。
- **C 执行删除（两批）**：
  - 第一批（低风险）：63 个备份文件、`social_video`、wechat、TUI/CLI 用户入口。
  - 第二批（动核心）：世界模型 + jev 摘除并重接 `cycle` flow，跑回归。
- **持续**：把"10 分钟冒烟/一个小 benchmark"当尺子，每次改完先量再合。

## 7. 需要你拍板的 3 件事

1. **adream 网关跑在哪台机？** 决定 localhost 怎么连（隧道 / 同机 / 改地址）。
2. **11-05 那批未提交 WIP（events/runtime/adapters）**：当作好东西保留，还是先丢弃回到上一个 commit？
3. 是否同意"**先删低风险（备份/QQ/CLI/social），世界模型/jev 放第二批重接**"这个顺序？

---
*本报告只读产出，未修改任何代码或配置。*
