<div align="center">

# Partner — 伙伴（AI 自主研究伙伴）

### 一个网页工作台驱动的长期项目推进运行时

</div>

---

> **2026-12-07 基线说明**：Partner 现在是**单入口、单用户、网页工作台驱动**的本地系统。仓库按 `AGENTS.md`
> 的闭源规则只保留本地提交，不推送任何远端。本文档描述的入口与服务就是当前产品形态，历史文档见 `docs/archive/`。

## 快速开始（当前生产环境：CPU-3）

```bash
# 1) 启动网页工作台（127.0.0.1:8765）
cd ~/partner
export PYTHONPATH=~/partner
unset PARTNER_OLLAMA_BASE_URL PARTNER_OLLAMA_MODEL PARTNER_OLLAMA_TIMEOUT PARTNER_OLLAMA_ENABLED
nohup ~/miniconda3/envs/partner/bin/python \
  scripts/runtime/run_partner_web.py --workspace ~/partner_workspace \
  > ~/partner_workspace/logs/web_console.log 2>&1 &

# 2) 启动执行 runtime（3 个 shared worker 槽位）
nohup ~/miniconda3/envs/partner/bin/python \
  scripts/runtime/run_instance_native_runtime.py \
  --workspace ~/partner_workspace --bounded-acceptance \
  > ~/partner_workspace/logs/runtime_01.log 2>&1 &
```

浏览器打开 `http://127.0.0.1:8765/`（远程机器用 `ssh -L 8765:127.0.0.1:8765 -p 22223 …` 转发）。
完整运维步骤见 `docs/operations/runbook_current.md`。

## 产品边界（2026-12-07 定稿）

**唯一用户入口**：网页工作台。

- 在页面里输入一条消息 → `POST /api/submit` 建一个 Job → runtime 执行 Event Flow → 页面实时显示
  timeline / 事件 / 回执 / 产物。
- 没有 CLI、TUI、桌面端；没有 QQ/微信等外部消息通道；没有多实例切换（只有固定的通道 `01` 与 3 个
  worker 槽位）。
- 已删除的历史能力：潜空间世界模型（latent_forecast）与 JEV shadow、社交视频学习/小红书发布、
  Campaign / shadow / Sprint18 旧脚本族、多实例身份/绑定体系。

## 架构一句话

```text
网页输入 → Application Service（Job 入库/幂等/身份）
        → Runtime Event Worker（claim 租约、事件状态机、超时与 fencing）
        → Event Flow（研究循环 / 自进化循环等）
        → Adapters（模型调用走 workspace/config/api.json 的 provider）
        → Delivery（web 回执 + run_trace 投影 + 产物索引）
```

模型调用统一读 `partner_workspace/config/api.json`：当前 `default_provider=adream`，
`apis.adream.base_url=http://<adream-host>:8087/v1`，模型 `deepseek-flash`（OpenAI 兼容网关）。

## 目录速查

| 路径 | 说明 |
| --- | --- |
| `partner/` | 产品源码包（549 个模块，约 16 万行） |
| `partner/web/` | 网页工作台后端 + `frontend_src/` 前端源码与预构建 bundle |
| `scripts/runtime/` | 启动脚本（web console、native runtime） |
| `partner_workspace/`（仓库外） | 运行数据：config/、state/、logs/ |
| `docs/` | 本地知识库（被 .gitignore 排除，不随 Git 提交） |
| `benchmark/` | 本地测试套件（被 .gitignore 排除，不随 Git 提交） |

## 版本与来源

- 包版本：`1.1.0`（`partner/__init__.py` 与 `pyproject.toml` 保持一致）。
- 来源控制：只本地 tag/commit，不 push；详见 `AGENTS.md` → Source control。
