<div align="center">

# Partner · 可自进化的智能体工作台

### 单入口 Web Agent Workbench · Event / Flow 执行 · 任务图调度 · 证据门禁自进化

</div>

Partner 是一个面向长期项目的单用户智能体工作台：**一个网页入口**接收消息，自动路由为
直接对话或有界工作；执行过程由持久化的 **Job + 任务图（TaskGraph）** 驱动，每一步 Event、
工具调用、证据和产物都留痕；系统还能在隔离环境里验证自己的改进，由晋升门禁决定是否采纳。

仓库是公开仓库。`docs/rsi/**` 与 `benchmark/**` 是**公开、可发布**的 RSI 契约与确定性评测资产；
本地私有数据（`docs-local/`、`benchmark/local/`、`config/`、运行工作区）不入库。
**push 前必须运行 `scripts/security/prepush_check.sh`**，任何密钥、令牌、内网地址、个人标识都不得提交。

---

## 1. 它现在是什么

- **单入口**：只有聊天页 `/`。一条消息由后端自动判断——普通问题直接回答，需要多步执行时
  转成一个工作（Job）。没有第二套工作台入口，没有手动“对话/工作”开关。
- **执行与界面分离**：Web 进程只提供 UI 与 JSON API；Job 由独立的 executor 进程执行，
  重启/关闭网页不会打断正在跑的工作，刷新后气泡自动补齐。
- **持久化执行**：Job 被镜像进任务图（`state/tasks/*.json`），worker 通过租约（lease）+
  fencing token 认领；同一 Job 任意时刻只有一个执行者，崩溃后可从中间状态恢复。
- **可追溯交付**：工作气泡的结果与交付产物始终可见，只有事件轨迹链可折叠；气泡只追加、
  never rewrite。产物只展示必要交付物（完整证据留在运行记录里）。
- **运行详情**：右上角「系统」展示后端真实位置、分层架构与预算、可替换组件、机器可读契约、
  任务图和运行时数据，全部来自实时接口，后端变化重新打开即更新。
- **受控自进化**：普通对话不会触发自进化；显式 lab 会在隔离副本里打候选补丁、跑真实测试、
  对比 baseline/candidate，再由证据门禁决定 promote/reject。
- **气泡内媒体与电脑操作**：用户上传的图片直接显示在用户气泡里，点开可放大查看、复制图片或下载；
  电脑操作（CUA）的审批卡、动作记录与截图挂在发起它的助手气泡内（按 `cua:<message_id>` 关联），
  不再固定显示在页面顶部。
- **本地能力**：Windows 常驻 CUA 桥除桌面键鼠/截图外，还提供 `local` 能力（`local_list`/`local_read`/`local_write`/`local_run`），
  由 `computer_use` 工具按同一审批/审计/账本链路调用；根目录白名单与 `.ssh/.dsh/keys` 拒绝规则在桥侧 `config.json` 配置。

## 2. 工作方式

```
用户消息 ──POST /api/turn──▶ Job（持久化）
                              │
                     entry decision（1 次模型调用）
                    ┌─────────┴──────────┐
             direct_answer            project_iteration
             直接写气泡               Event Flow 执行
                                          │
                              任务图（root + flow/plan 节点）
                              worker 认领 · 租约 · 失败传播
                                          │
                           settle → compose → critic → deliver
                                          │
                              工作气泡（结果 / 产物 / 轨迹）
```

- **Event / Flow**：Event 是最小执行步，Flow 是声明式的动作配方（`partner/event_flows/`）。
- **Job / TaskGraph**：Job 是一次用户请求的执行单据；TaskGraph 是调度台账
  （节点、依赖、状态、租约、fencing、预算、证据）。worker 只认领 root Job；
  `execution=scheduled` 的 workflow 图支持逐节点派发。
- **Workflow**：数据驱动的编排文档（`<workspace>/workflows/*.json`），步骤类型为
  `agent_turn` / `subagent` / `eval`；既可在进程内 inline 执行，也可交给 worker 调度。
- **单主守卫**：任务图租约 + Job 权威租约（SQLite `claim_job` + fencing token）双重保证，
  即使混合执行路径也不会重复执行同一个 Job。
- **模块化**：六层依赖约束（kernel → capability → domain → product → flows → web）、
  kernel 端口 seam、组件 manifest 协议、JSON Schema 机器可读契约；
  `scripts/check_architecture.py` 在 CI 中强制执行（kernel 向上依赖必须为 0）。

## 3. 自进化（显式 lab，默认关闭）

普通运行不会派发自进化。显式 lab 的流程：

```
observe（失败证据）→ diagnose（因果假设）→ candidate（最小补丁+测试）
→ critic（攻击）→ isolate（隔离副本 + 冻结测试 + 打补丁）
→ baseline（真实 pytest）→ candidate_run → compare（修复/回归）
→ decision（生产契约 + 确定性证据 + 一致性 + outcome 门禁）
→ promote/reject 结论
```

- 模型只能**提议**补丁；exit code、junit 回执和比较结论都由机器子进程产生。
- 隔离副本不带任何凭证；测试文件按 sha256 冻结；补丁只能改 `partner/**`。
- `promote` 需要生产执行契约与业务 outcome 证据，仅有测试通过不会自动改生产。

```bash
# 一次显式自进化实验（需要已有失败证据）
python scripts/runtime/run_evolution_lab.py \
  --workspace ~/partner_workspace \
  --reason "某类失败的原因" \
  --hypothesis "可证伪的因果假设" \
  --target-files partner/xxx.py \
  --patch-file candidate.patch \
  --reproducer-test tests/test_xxx.py::test_case \
  --regression-test tests/test_ok.py
```

## 4. 快速开始

要求：Linux/macOS、Python ≥ 3.9、Node 18+（仅在需要重新构建前端时使用）。

```bash
git clone https://github.com/zty522/partner.git
cd partner

# 1) 安装依赖（建议独立虚拟环境）
python3 -m venv .venv && . .venv/bin/activate
pip install -e .

# 2) 准备运行工作区（不要提交到仓库）
mkdir -p ~/partner_workspace/config
cat > ~/partner_workspace/config/api.json <<'JSON'
{
  "default_provider": "your-provider",
  "apis": {
    "your-provider": {
      "model": "your-model-name",
      "base_url": "https://your-endpoint/v1",
      "api_key": "PUT_YOUR_KEY_HERE"
    }
  }
}
JSON

# 3) 启动（Web 进程 + executor 进程；幂等）
bash scripts/runtime/partner_start.sh

# 4) 打开工作台
#    http://127.0.0.1:8765/  （回环访问自动登录）
#    远程机器：ssh -L 8765:127.0.0.1:8765 user@your-host
```

常用命令：

```bash
bash scripts/runtime/partner_status.sh   # 查看 web/executor 状态
bash scripts/runtime/partner_stop.sh     # 停止
python -m pytest tests -q                # 全量测试
bash scripts/ci.sh                       # compileall + pytest + 架构检查
```

> 后端位置、模型、工作区路径均由运行配置决定，前端不硬编码；
> 可在 `<workspace>/config/partner_config.json` 的 `runtime.backend_label` 中设置
> 面板显示的后端名称（例如「本地电脑」或「某服务器」）。

## 5. 主要 HTTP API（只读 + 单入口写入）

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/api/turn` | 唯一写入入口：一条消息自动路由为对话或工作 |
| GET | `/api/chat/<conversation_id>` | 读取对话气泡（含工作轨迹、结果、产物） |
| GET | `/api/chat/<conversation_id>/uploads/<name>` | 读取气泡附件（上传图片/文件的内联与下载） |
| GET | `/api/work/<job_id>/result` | 工作摘要 + 交付产物 |
| GET | `/api/tasks` / `/api/tasks/<root_job_id>` | 任务图列表 / 单图详情 |
| GET | `/api/arch` / `/api/arch/check` | 实时架构快照 / 运行架构检查 |
| GET | `/api/agent/teams` | 子 agent 团队任务图 |
| GET | `/api/session` | 会话、CSRF token 与后端运行位置 |

## 6. 目录结构

```
partner/
├── partner/                 # Python 包（六层：kernel/capability/domain/product/flows/web）
│   ├── kernel/              # 契约、TaskGraph、端口(ports)、会话与运行时契约
│   ├── event_fabric/        # Event/Flow 引擎
│   ├── events/              # 产品事件实现（研究、交付、改进、自进化…）
│   ├── runtime/             # executor、worker、租约、隔离执行
│   ├── orchestration/       # 任务调度器、任务存储、workflow、subagent、团队
│   ├── components/          # 可安装组件（manifest + README + 工厂）
│   ├── presentation/        # 用户可见文本与证据守卫
│   ├── spec/schemas/        # 机器可读 JSON Schema 契约
│   ├── web/                 # Flask API + 前端
│   └── ...
├── scripts/runtime/         # 启停、executor、自进化 lab 入口
├── tests/                   # 回归测试
├── scripts/ci.sh            # CI 聚合入口
└── README.md
```

## 7. 工程约定

- 生产行为变更必须配回归测试与文档更新；每个改动都要过 `scripts/ci.sh`。
- kernel 层禁止向上依赖（架构检查强制），能力接缝通过 kernel 端口组合根注入。
- 新能力应先成为可声明、可校验的组件（`partner/components/<name>/`）或数据化 workflow，
  自进化才能安全地读写和替换它。
- 公开仓库安全：`scripts/security/prepush_check.sh` 在每次 push 前运行；
  `docs/rsi/**` 与 `benchmark/**` 是可发布的公开资产（脱敏后）；
  `docs-local/`、`benchmark/local/`、`config/` 与运行工作区保持本地。
- 更细的设计约定见仓库根 `AGENTS.md`。

## License

Apache-2.0，见 [LICENSE](LICENSE)。

## RSI assets (public)

See `docs/README.md` (contracts) and `benchmark/README.md` (evaluation).
