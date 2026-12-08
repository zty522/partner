# 怎样自己查看 Partner 的真实运行

## 1. 启动网页观察台

在 WSL 终端执行：

```bash
cd ~/partner
python scripts/runtime/run_partner_web.py --workspace ~/partner_workspace
```

终端会显示本机访问地址。浏览器直接打开 `http://127.0.0.1:8765/`；专用启动脚本只给 loopback 请求建立本机管理员会话，不生成、打印或保存访问凭据。直接调用 Flask app 时仍使用签名 token 认证。

进入“会话与任务”。左侧是当前账号有权查看的近期 Job；点击 Job 后可看到：

1. 发送给 Partner 的原始消息；
2. LLM 合成并冻结的意图契约；
3. 每个实际创建的 Flow 及节点状态；
4. Event 时间线；
5. 点击任一 Event 后的完整脱敏输入、等待状态、输出、耗时和错误；
6. Job 产物。

`completed / running / failed / skipped / pending` 使用不同状态样式。Flow 图中的 skipped 来自持久化 Flow state，不是页面猜测。运行中的 Job 每三秒刷新，终态后停止轮询。

可直接打开某个 Job：

```text
http://127.0.0.1:8765/?job=<job_id>
```

## 2. 启动 QQ Bot

每个实例使用自己的 Bot 配置。以实例 02 为例：

```bash
cd ~/partner
python scripts/messaging/run_qq_bridge_daemon.py \
  --workspace ~/partner_workspace \
  --instance 02
```

QQ 命令：

- `/status`：列出本实例在途 Job、当前 Flow、当前 Event 和 Event 数量；
- `/last`：查看本实例最近一个 Job；
- `/job <job_id>`：查看终态、Event 数和四条结果链；也支持唯一前缀；
- `/flow <job_id>`：查看所有实际 Flow 及每个节点的运行状态；
- `/events <job_id> [页码]`：每页列出十个 Event；
- `/event <job_id> <event_id或node_id>`：查看指定 Event 的脱敏输入和输出；
- `/result <job_id>`：查看终态记录和最后节点输出；
- `/log <job_id>`：返回同一 Job 的网页地址；
- `/help`：显示命令。

QQ 接受新任务后会返回网页详情链接。默认链接指向 `http://127.0.0.1:8765`；如浏览器入口不同，可在启动 QQ 前设置 `PARTNER_WEB_BASE_URL`。

只希望查询运行、不希望启动时清空历史主动发送队列，可使用：

```bash
python scripts/messaging/run_qq_bridge_daemon.py \
  --workspace ~/partner_workspace \
  --instance 02 \
  --commands-only
```

此时 `qq_delivery_state.json` 明确记录 `ready_commands_only`。用户主动发送上述命令仍会得到回复，但后台不会主动投递历史 outbox。

## 3. 不通过网页查看原始日志

每个 Job 的日志位于：

```text
~/partner_workspace/state/run_logs/<job_id>/
```

- `RUN_LOG.md`：人类可读；
- `events.jsonl`：机器可读；
- `flow_*.json`：运行时实际采用的版本化 Flow 图。

日志是便于查看的投影。权威执行事实仍是 Event Ledger、Flow state 和 Job Repository。日志写入失败不会改变业务执行；敏感字段递归脱敏；重复后台轮询只保留一次 waiting。

## 4. 当前真实样例

打开：

```text
http://127.0.0.1:8765/?job=job_7560e460d9b84155
```

页面应显示 56 个实际 Event、三个 completed Flow：`project_cycle`、`project_cycle_round` 和 `active_learning`。项目执行节点诚实记录为 failed，主动学习完整执行；父周期完成，消息两次 Web ACK 成功，终态记录为 completed、`delivery_verified=true`。点击 `text_ack` 可看到 `channel=web`、`delivery_state=web_visible` 的输入输出。

真实 QQ 报告交付样例：

```text
http://127.0.0.1:8765/?job=job_f1a35ac811744499
```

该页面显示 `pdf_report@2.1.0` 的 summaries、sources、visuals、claims、render、quality、send、verify，以及 QQ 平台返回后追加的 `delivery.channel_ack`。产物表可直接下载结果总结、运行总结、证据图、报告 Markdown 和 PDF。
