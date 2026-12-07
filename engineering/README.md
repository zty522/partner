# Partner 工程规范（唯一入口）

> 本目录是 partner 项目**工程基线的唯一入口**。任何代码改动，都必须走下面的标准流程。
> 目标是消灭三类反复出现的问题：**加载旧代码**、**组件没启动**、**残留 API 调用/旧配置**。

## 1. 标准流程（改码后必走）

```
改代码
  ↓
bash engineering/deploy.sh        # ① 清pyc → ② 全量编译 → ③ import冒烟 → ④ 记录hash → ⑤ 停旧worker → ⑥ 按依赖序重启 → ⑦ 自动readiness
  ↓  任何 [FAIL] → 修代码 → 重新 deploy（不许带病继续）
bash engineering/smoke_e2e.sh "测试任务"   # 自动冒烟：写inbox → 分类 → job → flow推进（不依赖QQ）
  ↓
人工 e2e（发 QQ 消息，看完整链路：回执→检索→执行→总结→PDF→投递）
  ↓
在 docs/temp.md 记录：问题 / 预期 / 怎么改 / 修改状态 / 改后真实效果
```

**强制规则（违反=带病上线）**：
- 禁止手工拼凑重启（`pkill` 单个进程、手动 `setsid` 拉起等）。一律走 `deploy.sh`。
- `deploy.sh` 有 FAIL 时，不得发 QQ 消息测试功能。
- 改任何 backend/模型/网关配置，只能改 `partner_workspace/config/partner_config.json`（代码所有调用都从这里读，禁止硬编码 direct/api）。
- 部署完成后若发现进程启动时间早于最近 deploy（readiness 会报），一律重启。

## 2. 命令速查

| 命令 | 用途 |
| --- | --- |
| `bash engineering/readiness.sh` | 只读就绪检查（不重启任何东西），任何时候都能跑 |
| `bash engineering/deploy.sh` | 全量部署：编译校验+按序重启+自动就绪检查 |
| `bash engineering/smoke_e2e.sh "调研 xxx，生成PDF"` | 自动冒烟（写入 inbox 模拟 QQ 消息，轮询到 job 创建） |
| `bash scripts/cleanup_restart.sh` | 取消 running job + 杀 worker + 清 pyc（deploy 内部会调，一般不用手动） |
| `bash scripts/restart_workers.sh` | 只拉 worker slot 0/1（带 ollama env） |
| `/home/os/partner_scripts/restart01.sh` | 幂等直启实例 01（crontab 自愈同款，已在跑则跳过） |
| `bash scripts/start_supervisor.sh 01` | 拉实例 01 的外层监督环 |

## 3. readiness 检查项（每项含义 & 失败怎么修）

| 检查项 | 通过条件 | 失败排查 |
| --- | --- | --- |
| ollama 可达 | `<ip>:11434/api/tags` 有响应 | Windows 侧 ollama.exe 未运行 → `Start-Process ollama.exe serve` |
| 模型在 | `qwen3.6:27b`、`qwen3-vl:30b` | `ollama pull qwen3.6:27b` 等 |
| config 单一来源 | `partner_config.json agent.backend=ollama_lite`；`api.json llm_backend=ollama` | 改 config，别改代码 |
| worker ≥6 | 6 个 `shared_worker --slot-index 0..5` | 少槽 → `deploy.sh` 重拉 |
| 实例 01 存活 | 进程在 + 线程≥4 + boot log 有 Bot ready + delivery_ready=true | `restart01.sh`（幂等）；若线程<4 查 message-agent 是否启动 |
| supervisor | `partner.runtime.supervisor --instance 01` 进程在 | `start_supervisor.sh 01` |
| 代码新鲜度 | 关键进程启动时间 ≥ 最近 deploy 时间戳（`state/deploy/deploy_time.txt`） | 旧进程 → 重启（deploy.sh） |
| inbox 无积压 | 全局 inbox 无 1 小时以上未消费消息 | 查 message-agent 线程是否在消费 |

## 4. 环境契约（不可变事实，改动必须同步更新此文档）

- 代码路径：Windows `~/partner` = WSL `~/partner`
- workspace：`~/partner_workspace` = `~/partner_workspace`
- Python：`/home/os/miniconda3/bin/python`；pyc 缓存统一 `/tmp/partner_pyc`（deploy 清）
- **ollama 在 Windows 侧**（`<local-workspace>\AppData\Local\Programs\Ollama\ollama.exe`），WSL 访问网关 **`http://<ip>:11434`**（127.0.0.1 不通）
- 模型：主 `qwen3.6:27b`（16.5GB）、视觉 `qwen3-vl:30b`（18.2GB）；**禁用小模型**
- qwen3 必须关 thinking：原生 `/api/chat` + `options.think=false`（/v1 OpenAI 兼容端点关不掉）
- 硬件：Intel Ultra 9 185H / 31.5GB RAM / Intel Arc 核显 2GB（GPGPU 不可行，CPU 推理）
- 用户 QQ openid：`676D0B2809EDED9F5EC34912E2E38FD1`（ZLL）
- 实例 01 workspace：`~/partner_workspace/instances/01`；bridge root=全局 workspace，消息写**全局 inbox** `state/application/inbox/`
- 日志：`state/logs/api_calls.jsonl`（ts=UTC）、`state/logs/ollama_lite_chat.jsonl`（新，走本地）、`state/logs/message_classify.jsonl`、`/tmp/partner01_boot.log`

## 5. 历史踩坑清单（教训，别重蹈）

1. **旧代码进程**：PYTHONPYCACHEPREFIX=/tmp/partner_pyc 里的 pyc 可能比源码旧；改码后必须清 pyc + 重启相关进程。deploy.sh 已内置。
2. **pkill 竞态**：restart01.sh 旧版 `pkill -f 'partner --instance-id 01'; exec ...` 会把正在跑的实例杀掉、且被 crontab 卷走 → 实例反复死亡。已改为**幂等直启**（pgrep 在跑则 exit 0）。
3. **ollama 网关**：WSL 内 127.0.0.1 不通 ollama，必须用 `<ip>:11434`。
4. **云路径残留**：message_classify 曾硬编码 `DirectAdapter`（云）走 DeepSeek → 已改为读 config backend（ollama_lite）。
5. **双消费重复 job**：实例内 message-agent 与外部测试可同时 read_pending 同一条消息 → 重复提交 job。**单条消息消费需加锁/标记**（TODO：inbox 消费原子性）。
6. **实例被杀无日志**：进程消失但 boot log 无 traceback = 被 SIGKILL；排查 crontab 自愈 / supervisor reconcile。
7. **drvfs mtime 不可靠**：/mnt/e 下 __pycache__ 校验可能误判 → pyc 统一放 /tmp/partner_pyc。
8. **创建 adapter 参数名**：`create_adapter(backend, workspace_path=...)`，不是 `workspace`。
9. **消息要写对 inbox**：bridge 写**全局** inbox（root=partner_workspace），MessageAgent 用 root+persona_hint 读；别搞混实例 inbox。
10. **"收到"刷屏 / 机器词**：消息必须 LLM 生成、人话、可读；禁止固定模板数字编号。
11. **部署成功 ≠ 运行通**：readiness 13/13 全绿后，smoke 仍暴露 worker 卡死 30 分钟（详见
    docs/temp.md 问题49）。**慢的根源是 LLM 排队**：Windows ollama 单模型 27b CPU 推理一次
    6-15 分钟，supervise 环（judge 349-930s）+ worker + message-agent 三方抢同一模型，
    低优先级调用（worker 的 round_plan）会被饿死。ollama `/api/tags` 秒回但 `/api/chat`
    排队——**别只看探活，要看推理请求是否在排**。
12. **分类占位符 ≠ 分类失败**：`OllamaLiteAdapter._chat_impl` 开头 `if not probe_available:
    return 占位符`；probe 失败有 300s 冷却（unavailable_cooldown_sec），ollama 忙时分类
    直接短路，raw 全是 `__PARTNER_AGENT_STILL_RUNNING_OR_UNAVAILABLE__` 且不进
    ollama_lite_chat.jsonl 账本。排查分类：先看 message_classify.jsonl 的 raw，再看账本有无记录。
13. **无互斥的并发 LLM 调用 → ollama 队列堆积饿死**：Windows ollama 单模型 NUM_PARALLEL=1
    硬串行。supervise/worker/message 三方并发调用会让低优先级请求排队 10-30 分钟甚至
    http=000 超时（ollama /api/ps 显示 expires 被刷新=有推理在跑，11434 端口 Established
    连接堆积=队列）。修复：LLM Gatekeeper（adapter 层 flock 锁，同一端点同时只 1 个推理；
    优先级 P0 消息>P1 执行>P2 监督让路）——见 docs/architecture/resource_scheduling.md 与
    temp.md 问题50。

## 6. 当前冻结/不做（见 docs/temp.md 问题清单）

世界模型 / JEV 冻结；小红书只拉文献不浏览（账号警告过）；GitHub 闭源（commit 只留本地）。

## 7. 修复优先级对照（常见症状 → 查哪）

| 症状 | 第一步 |
| --- | --- |
| 发消息没反应 | readiness.sh 看实例/线程/message-agent；boot log 有无 `[QQ c2c]` |
| 有 `[QQ c2c]` 但无 job | inbox 有无新 msg；message-classify 是否消费；双消费锁 |
| job 建了但很快 failed | `state/logs/api_calls.jsonl` 看是否有 ollama 调用；flow 的 node_summaries 看哪节点 failed |
| 消息还是机器词/编号 | 消息生成路径是否走 LLM（compose），外层监督是否在发固定模板 |
| 资源占用高但没进展 | worker 是否在空转（agent_runs.jsonl 时间戳）；supervisor judge 是否过长 |
