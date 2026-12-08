# Partner 当前状态（基线：2026-12-07）

> 本文取代 2026-10-09 之前的长流水账（旧版已移入 `docs/archive/current_status_legacy_2026-12-07.md`）。
> 只记录“现在真正成立的能力 + 已知问题 + 下一步”。历史过程看 `docs/archive/`。

## 一句话

Partner 现在是一个**网页工作台唯一入口**的本地单用户系统：网页输入 → Job → Event Flow →
模型调用（adream / deepseek-flash）→ 网页回执与产物。运行在 **CPU-3（SSH 端口 22223）**。

## 本次基线周期（2026-11-05 → 2026-12-07）完成的事

| # | 提交 | 内容 |
| --- | --- | --- |
| 1 | `955e23f` | 保存 11-05 未提交 WIP（219 文件 / +17234，本地 branch `wip-11-05` + annotated tag `wip-11-05-baseline-20261207`，bundle 备份在 `~/partner_baseline_20261207/`） |
| 2 | `a9653f3` | 修复 runtime 强制注入 WSL-ollama env 的问题（模型调用改回 config/api.json） |
| 3 | `95044c7` | 实例收口：用户可见的多实例切换塌缩为固定 `01`（web/CLI 默认值、前端下拉移除） |
| 4 | `bbacc15` | 删除潜空间世界模型（latent_forecast）与 JEV shadow（47 文件） |
| 5 | `8568171` | 网页成为唯一入口：删 CLI/TUI/shells/social_video/scripts-messaging（72 文件 / −11351 行） |
| 6 | `95050e6` | 删除 QQ/机器人投递面与旧绑定体系；delivery 只保留 web/local/log/file（94 文件 / −5921 行） |
| 7 | `a002b22` | 清理 55 个 .bak/temp 垃圾、版本统一 1.1.0、`regression_mode` 只在系统回归时开启 |

## 现在真正成立的能力（已验证）

- **网页工作台**：`127.0.0.1:8765`，`/healthz` 200，`/` 返回 Vite 构建的「Partner 工作台」；
  `POST /api/submit`（带 CSRF）→ Job → timeline/events/run-trace/artifacts 全部可查。
- **执行 runtime**：`run_instance_native_runtime.py --bounded-acceptance` 拉起 3 个 shared worker 槽位；
  Job 的 claim 租约、fencing token、事件状态机正常。
- **模型链路**：`config/api.json` 的 `default_provider=adream`，OpenAI 兼容网关
  `http://<adream-host>:8087/v1`（CPU-2 上的 New API），模型 `deepseek-flash`；`direct_api.chat` 与
  真实 Job 的 token_ledger 都记录 `provider=adream`。
- **端到端验收**：多个 `autonomous_evolution` / `project_research_cycle` Job 完整跑到 completed
  （含产物 PDF 报告、web 回执、run_trace 投影）。

## 已知问题（按优先级）

1. **服务是 nohup 后台，不是 systemd**：机器重启/会话结束即消失；`deploy/` 里的 unit 仍指向旧路径
   `/home/os`。→ 下一步：写 CPU-3 专用 unit 或带 supervisor 的启动脚本。
2. **测试基线是红的且不在 Git 里**：`benchmark/` 被 `.gitignore` 排除，165 个测试文件游离在仓库外；
   全量跑已知 74 failed / 11 errors（多为缺 torch/sklearn、旧版本断言、旧环境路径），0 个
   slow/integration marker。→ 下一步：加 markers/skipif，把 ~20 个契约测试抽到 `tests/` 入库当门禁。
3. **回归 Job 曾把主 Job 拖住**：`regression_mode` 之前在 `improvement.py` 里硬编码 `True`，
   普通网页消息也会投递一个 3 轮 research 回归子 Job，子 Job 卡在 last-event 收尾时主 Job 会长时间
   轮询。a002b22 已改成只有 `system_regression` 约束才开启；**子 Job 终态收尾的健壮性仍需单独修**。
4. **Job 生命周期收尾**：出现过 `completed_event_ids` 已满但 `status=running` 的 Job（子 Job
   `job_57c11b11637141a5` 当时卡 30 分钟，后来才 completed）。→ 下一步：查 event worker 的
   last-event→completed 提交与 reconcile 逻辑。
5. **前端 bundle 需手动重建**：CPU-3 无 node/npm，`partner/web/frontend_src` 改动需要本地构建后
   commit bundle（`partner/web/static/assets/`）。
6. 残留小债：`/api/session` 仍 advertise `allowed_instances 01–05`；少数硬编码绝对路径；
   `benchmark/` 里对已删模块的引用只能本地删。

## 下一步（按顺序）

1. 测试基线工程化（markers/skipif + `tests/` 契约门禁入库）。
2. Job 生命周期收尾修复 + 陈旧 Job 清理策略。
3. 部署形态固化（systemd unit / runbook 脚本）。
4. 文档收口（本页 + `docs/README.md` + `AGENTS.md` 的“唯一入口”表述）。

## 2026-12-07 23:30 清理收口

- 提交（本地 main，未 push）：`955e23f`（WIP 基线）→ `a9653f3` → `95044c7` → `bbacc15` → `8568171` → `95050e6` → `a002b22` → `ad84319` → `686ec2d`。
- 规模：跟踪的 `.py` 171,304 → 127,731 行（−25%）；`git diff --shortstat 58d8d8e HEAD` = 462 files, +18,089/−60,514。
- 入口：只剩 web（8765）。CLI/`shells/`/social_video/QQ 投递全部删除；delivery 只支持 web/gui/tui/local/log/file/sim，历史 channel 显式报错。
- 能力：世界模型(latent_forecast)+JEV 已删；多实例收口为固定 01；模型走 adream `deepseek-flash`（`http://<adream-host>:8087/v1`，CPU-3 可达）。
- 测试：默认门禁改为 `pytest tests -q`（7 passed，入 git）；`benchmark/` 需 `PARTNER_BENCHMARK=1` 才收集，仍是红基线（~74F/11E，缺 torch/sklearn）。
- 文档：根 README、AGENTS.md、docs/README、docs/operations/runbook_current.md 均已按 web-only 产品重写；完整清理报告见 `docs/audits/cleanup_2026-12-07.md`。
- 已知问题：网页提交同步做 intent 模型调用（实测 ~50s 才返回 job_id）；服务为 nohup 非 systemd；前端 bundle 需手动重建；死代码残余 DEAD 8 个（~5.5k 行）。
