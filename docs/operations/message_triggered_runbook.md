# 通过消息触发 Partner 运行

> 更新日期：2026-10-05  
> 代码目录：`~/partner`  
> 工作区：`~/partner_workspace`

本文说明怎样像真实用户一样给指定 Partner 实例发送消息，由统一 Application Service 创建 Job，再由 Event Runtime 执行。它适用于项目迭代、主动学习、自进化和带对照要求的研究任务。

## 1. 先理解消息经过的路径

```text
Web / QQ / partner_submit.py
  → PartnerApplicationService.submit
  → Intent Contract
  → Application Job
  → 版本化 Event Flow
  → Shared Worker
  → Event 执行与证据账本
  → Settlement
  → Web / QQ 消息与研究 PDF
```

生产入口是 `scripts/messaging/partner_submit.py`、Web API 或 QQ Bot。不要使用 `scripts/messaging/send_manual_task.py`；它写入旧 `desktop_inbox.jsonl`，只用于追溯历史兼容路径，不是当前生产入口。

实例只是消息身份、角色和执行资源。项目是独立的长期对象。给 01 发消息不等于任务必须属于“01 的固定项目”；`--project-id` 才是项目身份。

## 2. 运行前检查

### 2.1 模型配置

唯一模型配置入口是：

```text
~/partner_workspace/config/api.json
```

不要生成 `agent_api_config.json`，不要在源码、提示词或命令历史中粘贴 API key。Qwen、Jev、世界模型和以后新增的辅助模型，都应在 `partner_workspace/config/` 下使用各自配置文件，并由统一适配器读取。

### 2.2 避免启动两套 Runtime

先检查：

```bash
cd ~/partner
ps -ef | rg 'run_instance_native_runtime|partner.runtime.shared_worker|python -m partner'
systemctl --user status partner-instance-native.service --no-pager
```

如果 systemd 的 `partner-instance-native.service` 已在运行，不要再手工启动第二套 supervisor。

### 2.3 查看实例状态

```bash
cd ~/partner
PYTHONPATH=. python scripts/runtime/partner_status.py \
  --workspace ~/partner_workspace
```

生产服务已安装时，可以用：

```bash
PYTHONPATH=. python scripts/runtime/partner_control.py status
PYTHONPATH=. python scripts/runtime/partner_control.py resume 01
```

`partner_control.py` 控制实例和 supervisor，不用于取消单个 Job。

## 3. 启动 Runtime

### 3.1 生产方式

```bash
systemctl --user start partner-instance-native.service
systemctl --user status partner-instance-native.service --no-pager
```

生产方式会运行实例 Channel Host、共享 Worker、终态续跑桥和 readmission watchdog。

### 3.2 单实例有界观察方式

只观察一个实例、并且不希望后台自动续跑时：

```bash
cd ~/partner
PYTHONPATH=. python scripts/runtime/run_instance_native_runtime.py \
  --workspace ~/partner_workspace \
  --instances 01 \
  --bounded-acceptance
```

这个进程需要保持在前台。结束时按 `Ctrl+C`，等待它停止实例 Host 和 Shared Worker。只有进程不能正常退出时才检查并终止残留进程。

## 4. 启动 Web 观察台

```bash
cd ~/partner
PYTHONPATH=. python scripts/runtime/run_partner_web.py \
  --workspace ~/partner_workspace
```

浏览器打开：

```text
http://127.0.0.1:8765/
```

指定 Job：

```text
http://127.0.0.1:8765/?job=<job_id>
```

网页应展示原始消息、Intent Contract、实际 Flow、Event 时间线、每个 Event 的脱敏输入输出、消息回执、产物、研究结论、主动学习与自进化状态。

## 5. 准备一条项目运行消息

推荐把长消息写入文件，例如 `/tmp/partner_01_task.md`：

```markdown
请在严格只读边界下推进 xiaohongshu_operations 项目，研究如何识别高质量科研与 AI 内容线索。

要求：
1. 先冻结研究问题、合格语料标准、baseline、candidate、评价指标和失败条件；
2. baseline 与 candidate 必须使用同一冻结输入、同一预算；
3. 输入不足以计算声明指标时，先补标注或对照协议，不得用文件生成冒充研究改善；
4. 由 LLM 根据每轮真实结果判断继续、主动学习或停止；
5. 主动学习必须形成来源绑定 handoff，并在后续行动中被实际消费；
6. 项目结束后审查 Partner 自身在消息、Flow、执行、迭代、主动学习和报告方面的问题；
7. Web 与 QQ 报告开始、关键进展、迭代决策和最终结论；生成以研究内容为主体的 PDF。
```

持续运行约束写入 `/tmp/partner_20m_constraints.json`：

```json
{
  "continuation_mode": "until_deadline",
  "run_duration_seconds": 1200,
  "finalization_reserve_seconds": 300,
  "action_seconds": 240,
  "evolution_cycle": true,
  "evolution_apply": false,
  "notification_mode": "standard"
}
```

这些字段的含义：

| 字段 | 含义 |
|---|---|
| `continuation_mode=until_deadline` | Settlement 驱动持续运行，不把固定轮数当目标 |
| `run_duration_seconds` | 总运行窗口 |
| `finalization_reserve_seconds` | 停止开启新研究轮，预留给审计、消息和 PDF 的时间 |
| `action_seconds` | 单个真实执行 Event 的有界预算 |
| `evolution_cycle` | 项目结束后运行 Partner 自身问题审计与自进化门控 |
| `evolution_apply` | 是否允许通过隔离实验的修改进入生产源码；观察任务建议为 `false` |
| `notification_mode` | 用户消息节奏；`standard` 发送关键里程碑 |

固定轮数与持续时间二选一。短验收可以使用 `max_rounds`；长期运行优先使用 deadline 语义。不要添加未经代码支持的字段，例如旧文档中的 `deadline_seconds`、嵌套 `budget` 或 `active_learning_policy`。

## 6. 先 Preview，再真实提交

Preview 只校验参数、身份和指纹，不创建 Job：

```bash
cd ~/partner
PYTHONPATH=. python scripts/messaging/partner_submit.py \
  --instance 01 \
  --project-id xiaohongshu_operations \
  --message-file /tmp/partner_01_task.md \
  --constraints-file /tmp/partner_20m_constraints.json \
  --reply-to web \
  --request-id "xhs-preview-$(date +%s)" \
  --preview
```

真实提交到 Web：

```bash
PYTHONPATH=. python scripts/messaging/partner_submit.py \
  --instance 01 \
  --project-id xiaohongshu_operations \
  --message-file /tmp/partner_01_task.md \
  --constraints-file /tmp/partner_20m_constraints.json \
  --reply-to web \
  --request-id "xhs-run-$(date +%s)" \
  --submit
```

输出中的 `job_id` 是之后查看、取消和验收的主键。`request_id` 至少八个字符且必须唯一；用相同 `request_id` 和相同内容重试会返回原 Job，用相同 ID 发送不同内容会被幂等门拒绝。

## 7. 同时发送到 Web 和 QQ

QQ 必须使用已授权的真实接收者绑定。若该 Bot 只绑定了一个允许用户，CLI 可以自动推断；否则必须显式提供：

```bash
PYTHONPATH=. python scripts/messaging/partner_submit.py \
  --instance 01 \
  --project-id xiaohongshu_operations \
  --message-file /tmp/partner_01_task.md \
  --constraints-file /tmp/partner_20m_constraints.json \
  --reply-to both \
  --recipient-ref 'inst01_<已授权用户引用>' \
  --request-id "xhs-both-$(date +%s)" \
  --submit
```

不要把 Bot ID、CLI 审计身份或随便编造的字符串当接收者。真实绑定位于实例工作区的身份记录中；文档、日志和 Git 不应记录 OpenID 明文。

QQ Bot 自己接收用户消息时，不需要运行上述 CLI。启动对应 Channel Host 后，用户直接在 QQ 中发消息即可走同一 Application Service。

## 8. 三种主要任务怎样触发

### 8.1 项目迭代

使用明确 `--project-id`：

```bash
PYTHONPATH=. python scripts/messaging/partner_submit.py \
  --instance 02 \
  --project-id molecular_generation \
  --message-file /tmp/molecular_task.md \
  --constraints-file /tmp/constraints.json \
  --reply-to web \
  --request-id "mol-$(date +%s)" \
  --submit
```

项目消息应写清研究问题、baseline、candidate、预期、guardrail、重复协议和失败条件。若消息要求 baseline/candidate，运行级预检会冻结项目内匹配比较；不要只写“跑一下 benchmark”。

### 8.2 单独主动学习

```bash
PYTHONPATH=. python scripts/messaging/partner_submit.py \
  --instance 02 \
  --mode learning_improvement \
  --scope partner \
  --message "读取 ~/partner_workspace/external 中与当前项目有关的论文和代码，形成来源绑定主张，提出可证伪的新假设，并证明它改变后续选择；不修改外部来源。" \
  --reply-to web \
  --request-id "learn-$(date +%s)" \
  --submit
```

主动学习成功至少需要：真实来源下载或本地哈希绑定、逐来源阅读、claim 与原文绑定、handoff 冻结、后续行动引用，以及匹配比较。只生成摘要或学习文件不算改善。

### 8.3 单独 Partner 自进化

```bash
PYTHONPATH=. python scripts/messaging/partner_submit.py \
  --instance 03 \
  --mode self_improvement \
  --scope partner \
  --message "读取最近真实运行日志，找出一个可复现的 Partner 机制缺陷；冻结目标源码、baseline、candidate、独立评价器和回滚条件。项目科学指标不能作为 Partner 自进化目标。" \
  --reply-to web \
  --request-id "evolve-$(date +%s)" \
  --submit
```

观察运行建议保持 `evolution_apply=false`。允许修改生产源码时，必须显式设为 `true`，并接受隔离验证、全量回归和回滚门。

## 9. Benchmark 标志

有两种不同含义：

1. **项目内匹配比较**：在普通项目消息中明确 baseline、candidate、相同输入、相同预算、指标和失败条件。它属于项目 Flow，推荐使用。
2. **冻结独立 benchmark**：需要已经存在的 `benchmark_protocol_id`、输入和 evaluator。只有这些合同完整时才设置 `benchmark_embedded=true`，或使用 `scripts/benchmark/` 下相应 wrapper。

不要仅因为想看运行效果就在消息开头添加 `/benchmark`。旧式 `/benchmark` 可能把整个 Job 路由为独立 benchmark，而不是“项目推进＋主动学习＋自进化”的完整链。

## 10. 观察运行

### 10.1 Web

打开：

```text
http://127.0.0.1:8765/?job=<job_id>
```

重点看：

- Intent 是否保留原始目标；
- `research_preflight` 是否冻结研究问题与问题池；
- 实际 Flow 是否包含输入资格、指标充分性、Core、执行、输入消费、Verify、Settlement 和 next decision；
- 每个 Event 是否有真实输入、输出、耗时、模型回执和证据；
- 主动学习是否有真实来源及 handoff；
- 自进化目标是否真的是 Partner 源码机制；
- 消息和 PDF 是否来自同一个 FinalRunState。

### 10.2 本地运行日志

```text
~/partner_workspace/state/run_logs/<job_id>/RUN_LOG.md
~/partner_workspace/state/run_logs/<job_id>/events.jsonl
```

权威状态还包括：

```text
state/application/jobs/<job_id>.json
state/event_flows/<flow_id>.json
state/cycles/<job_id>/
state/event_runtime/work/<job_id>/
```

不要通过遍历所有历史 JSON 判断当前任务；先使用 Job、Flow、资源索引和当前 Job 目录。

### 10.3 QQ 查询命令

- `/status`
- `/last`
- `/job <job_id>`
- `/flow <job_id>`
- `/events <job_id> [页码]`
- `/event <job_id> <event_id或node_id>`
- `/result <job_id>`
- `/log <job_id>`

## 11. 暂停或取消

优先在 Web 的 Job 页面点击取消。命令行取消单个 Job：

```bash
cd ~/partner
PYTHONPATH=. python - <<'PY'
from partner.application.service import PartnerApplicationService
service = PartnerApplicationService('~/partner_workspace')
print(service.control_job('<job_id>', 'cancel'))
PY
```

运行中的非幂等 Event 不会被中途硬杀；取消请求在安全检查点生效。若是手工有界 Runtime，同时按 `Ctrl+C` 停止 supervisor。不要只杀一个 Shared Worker 后留下 supervisor 自动重启它。

## 12. 一次完整运行的预期结构

```text
接收消息与 ACK
→ Intent Contract
→ 运行级研究协议与问题池
→ 输入解析、资格和指标充分性
→ LLM 候选动作与独立 critic
→ Core state / forecast / Jev / Commitment
→ 真实执行
→ 输入消费、产物和科学主张分层核验
→ Settlement
→ LLM 判断继续、主动学习或停止
→ 必要时主动学习并由后续轮消费
→ 项目结束后的 Partner 机制审计与自进化门
→ FinalRunState
→ 发送前主张审计、修复和复审
→ Web/QQ 结论与研究 PDF
→ 跨渠道一致性核验
→ 经验、成长和习惯候选
→ 最终总结并停止
```

当前代码已经实现这套结构，但 2026-10-05 最新的输入消费、指标充分性和发送前修复版本尚未经过新的端到端运行验收。首次使用时应先跑一个实例、一个项目、二十分钟；通过后再并发实例或运行三小时。

## 13. 常见故障

| 现象 | 检查 |
|---|---|
| 提交很久没有 Job | Qwen 网络、Intent 共享超时、是否提供明确 project ID/mode |
| Job queued 不执行 | Shared Worker、资源调度 slot、Job/Flow ready queue |
| QQ 没有消息 | recipient binding、outbox、平台 ACK、是否错误使用 CLI sender ID |
| Web 有消息而 QQ 没有 | `--reply-to both`、`delivery_channels`、QQ ACK |
| 有文件但没有研究结论 | 输入消费、指标充分性、comparison 和 scientific claim gate 是否通过 |
| 主动学习显示失败 | 精确 URL、本地冻结来源、retrieve/read/handoff 各 Event |
| 一轮后提前停止 | deadline、finalization reserve、问题池与 budget guard |
| PDF 失败 | claim verifier、四个研究章节、证据引用、图和排版质量门 |
| HTTP 429/SSL EOF | 代理影响、Qwen 服务状态；不要无限并发重试 |
| Job 显示旧 child error | 使用最新 Runtime；父 Flow 恢复后当前错误应清除，子 Flow 仍保留失败证据 |
