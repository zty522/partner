<div align="center">

# Partner — 伙伴（AI 自主研究伙伴）

### 一个网页工作台驱动的长期项目推进运行时

</div>

---

> **2026-12-08 基线说明**：Partner 现在是**单入口、单用户、网页聊天式工作台**。
> 网页进程只提供界面与 API（聊天在后台线程即时回答），工作 Job 由独立监督进程执行；
> **重启或关闭网页不会打断正在跑的工作**，刷新页面后气泡会自动补齐结果。
> 仓库是公开仓库（`zty522/partner`），push 前必须运行 `scripts/security/prepush_check.sh`；
> `docs/` 与 `benchmark/` 保持本地、不入库。历史文档见本地 `docs/archive/`。


## 单入口（2026-12-08）

- 打开 `http://127.0.0.1:8765/` 就是唯一入口：一个对话页。发一条消息后由后端自动路由，
  能直接回答的就是普通对话（`direct_answer`），需要多步执行/查证的就变成一个工作（Job）。
- 工作气泡可收束：折叠时显示状态、已用时间、当前阶段；展开可看逐事件轨迹（时间/阶段/详情）、
  最终结果和产物下载链接。气泡只追加、不覆盖，历史记录与耗时都保留。
- 不再有 `/work` 工作台页（旧的 `/work` 会跳回 `/`）；原来的报告 PDF 也不会在每轮结束时自动生成，
  只有显式要求时才跑 `pdf_report`。

## 快速开始（当前生产环境：CPU-3，端口 8765）

架构：**web 前端进程**（`run_partner_web.py`，只提供 UI/API）+ **单 executor 进程**
（`scripts/runtime/run_executor.py`，进程内并发池默认 2）。两者独立重启：

```bash
# 只重启网页（不影响正在跑的工作）
pkill -f "scripts/runtime/run_partner_web.py"; bash ~/partner/scripts/runtime/partner_start.sh

# 启动全部（幂等；已健康时直接退出）
bash ~/partner/scripts/runtime/partner_start.sh

# 状态 / 停止
bash ~/partner/scripts/runtime/partner_status.sh
bash ~/partner/scripts/runtime/partner_stop.sh
```

浏览器打开 `http://127.0.0.1:8765/`；远程机器用
`ssh -L 8765:127.0.0.1:8765 -p 22223 <user>@<cluster-host>` 转发后访问本机地址。
开机自启（CPU-3 无 systemd 用户实例，用 crontab）：

```cron
@reboot    bash $HOME/partner/scripts/runtime/partner_boot.sh >> $HOME/partner_workspace/logs/boot.log 2>&1
*/2 * * * * bash $HOME/partner/scripts/runtime/partner_boot.sh >> $HOME/partner_workspace/logs/boot.log 2>&1
```

完整运维步骤见本地 `docs/operations/runbook_current.md`。

## 怎么用

- **聊天（默认）**：底部输入框发消息即问即答。`POST /api/chat` 立即返回，回答由后台线程生成，
  页面 1s 轮询增量显示；不建 Job、不跑事件流程。
- **工作（深度任务）**：需要多步执行时后端自动转成工作 Job（`POST /api/turn` 路由；
  也可直接 `POST /api/submit`），由**独立 executor 进程**执行 Event Flow。页面气泡显示实时进度，
  完成后变成「用时 + 摘要 + 产物链接」。`/work` 已合并回首页（302 到 `/`）。

## 产品边界（2026-12-08 定稿）

- **唯一用户入口**：网页工作台（聊天气泡 + 任务）。没有 CLI、TUI、桌面端，没有 QQ/微信通道，
  没有用户可见的多实例切换（固定通道 `01`，并发由进程内 worker 数控制）。
- 已删除：潜空间世界模型（latent_forecast）与 JEV shadow、社交视频/小红书、QQ 投递通道、
  Campaign/shadow/Sprint18 旧脚本族、多实例身份绑定、`benchmark/` 旧测试套、死代码与 .bak 垃圾。

## 架构一句话

```text
浏览器（聊天 / 深度任务）
  → Flask web（partner/web/：CSRF、会话、/api/chat、/api/submit、任务视图）
  → executor 进程（EventWorker，claim 租约 + 事件状态机）
  → Event Flow（direct_answer / self_improvement_cycle / project_research_cycle …）
  → Adapters（workspace/config/api.json 里的 provider，当前 adream / deepseek-flash）
  → 网页回执 + run trace + 产物索引
```

模型调用统一读 `~/partner_workspace/config/api.json`：`default_provider=adream`、
`apis.adream.base_url=http://<adream-host>:8087/v1`、模型 `deepseek-flash`（OpenAI 兼容网关）。

## 目录速查

| 路径 | 说明 |
| --- | --- |
| `partner/` | 产品源码包（约 400 个模块 / 12.7 万行） |
| `partner/web/` | 网页后端（聊天 + 任务 API）+ `frontend_src/` 前端源码 + 预构建 bundle |
| `partner/runtime/` | EventWorker / 事件运行时 |
| `scripts/runtime/` | `partner_start.sh` / `partner_stop.sh` / `partner_status.sh` / `partner_boot.sh` |
| `tests/` | 进 git 的契约冒烟测试（`pytest tests -q`） |
| `docs/` | 本地知识库（被 `.gitignore` 排除，不随 Git 提交） |
| `benchmark/` | 本地旧测试套（同样是 `.gitignore` 排除） |

## 已知问题

- 聊天回答、深度任务都依赖模型网关（`adream`）可用；网关不可达时聊天会显示错误气泡。
- 前端 bundle 需在有 node/pnpm 的机器上构建（CPU-3 无 node），构建步骤见
  `partner/web/frontend_src/README`（或本地运行记录）。
- 仓库历史里仍保留 2026-12-08 之前推送的旧 docs/benchmark 内容（HEAD 已干净）。

## 版本与来源控制

- 包版本：`1.1.0`（`partner/__init__.py` 与 `pyproject.toml` 保持一致）。
- 仓库：公开 `zty522/partner`；**每次 push 前必须** `scripts/security/prepush_check.sh` 通过；
  永不提交 `.env`、密钥、内部主机名/路径、第三方用户名。详见 `AGENTS.md`。


## 当前产品形态（2026-12-09）

- 网页是唯一入口：`/`（单页对话 + 工作卡片）。`/work` 302 到 `/`。
- 每条消息统一走一条路：`POST /api/turn` → 建 Job → executor 认领 → **1 次入口决策**：
  - `direct_answer` → 直接把回复写回气泡（不跑 flow）；
  - `project_iteration` → 决策产出的 plan 写回 Job，flow 复用（`plan_propose` 零模型调用）。
- 执行进程只有一个：`scripts/runtime/run_executor.py --workspace ...`（并发默认 2）。
  web 进程重启不会打断工作；executor 重启不会打断网页。
  启停：`partner_start.sh` / `partner_stop.sh` / `partner_status.sh`。
- 路由与计划集中在 `partner/routing/`：`rules.json`（关键词/档位配置）、`classifier.py`（`classify_request` 给出 mode/profile/research_intent）、`planner.py`（quick/deep 计划模板）。改关键词或档位只改这里，flow 不再各自判断。
- 工作档分 `quick`（本地读写/检查等，同步执行 `action_execute_inline`，跳过 round_plan LLM、message_critic、reflect LLM）和 `deep`（研究/多步任务，完整 flow）。
- quick 档走专用短 flow `quick_action`（`partner/event_flows/quick_action.py`，8 节点：understand → inspect → plan → execute → verify → compose → send → delivery_verify），不再跑 29 节点的 `project_iteration`；deep 档继续用 `project_iteration`。
- deep 档的轮级规划（`supervise.round_plan`）以 **用户请求 + 路由计划** 为不可改写锚点，笔记账本只用于约束/偏好/待修补缺陷，避免把内部议题误当成用户目标（`tests/test_round_plan_anchor.py`）。
- durable action 子进程统一从 `scripts/runtime/run_background_action.py` 启动：先安装组合根（kernel ports），再执行后台动作；`python -m partner.runtime.background_actions` 只是兼容入口，缺失组合根会直接失败。
- 普通运行默认不派发自进化；自进化在独立 lab 显式运行：`scripts/runtime/run_evolution_lab.py --workspace ... --reason ...`（需要已有失败证据）。
