# Partner 运维手册（当前生产环境：CPU-3）

> 更新：2026-12-07。旧文档见 `docs/archive/`。本手册只讲“现在这套”——网页工作台 + native runtime。

## 0. 机器与路径

| 项 | 值 |
| --- | --- |
| 机器 | CPU-3，`ssh -i ~/.ssh/<ssh-key> -p 22223 <user>@<cluster-host>` |
| 仓库 | `~/partner` |
| 工作区 | `~/partner_workspace` |
| Python | `~/miniconda3/envs/partner/bin/python` |
| 日志 | `partner_workspace/logs/{web_console.log,runtime_01.log}` |
| 端口 | web `127.0.0.1:8765`（不对外暴露） |
| 模型网关 | CPU-2 `<adream-host>:8087`（New API，OpenAI 兼容） |
| 模型配置 | `partner_workspace/config/api.json` → `apis.adream` |

> 家目录 `~` 是 NFS 全节点共享，换机器不用搬代码和数据。

## 1. 启停

### 启动（顺序：web → runtime）

```bash
cd ~/partner
export PYTHONPATH=~/partner
unset PARTNER_OLLAMA_BASE_URL PARTNER_OLLAMA_MODEL PARTNER_OLLAMA_TIMEOUT PARTNER_OLLAMA_ENABLED
PY=~/miniconda3/envs/partner/bin/python
WS=~/partner_workspace

nohup $PY scripts/runtime/run_partner_web.py --workspace $WS > $WS/logs/web_console.log 2>&1 &
sleep 3
nohup $PY scripts/runtime/run_instance_native_runtime.py \
  --workspace $WS --bounded-acceptance > $WS/logs/runtime_01.log 2>&1 &
```

### 停止

```bash
pkill -f run_partner_web.py
pkill -f run_instance_native_runtime.py
pkill -f 'partner.runtime.shared_worker'
```

### 重启（只重启 runtime，不动 web）

```bash
pkill -f run_instance_native_runtime.py; pkill -f 'partner.runtime.shared_worker'
# 再按上面 runtime 那行 nohup 起
```

## 2. 健康检查

```bash
curl -s http://127.0.0.1:8765/healthz          # {"ok":true,...}
pgrep -af 'run_instance_native_runtime|shared_worker'   # 1 个 runtime + 3 个 slot
curl -s http://127.0.0.1:8087/../../  >/dev/null; curl -s -o /dev/null -w '%{http_code}\n' http://<adream-host>:8087/v1/models   # 401=可达且需鉴权
```

## 3. 从网页提交一次任务（等价于用户操作）

```bash
B=http://127.0.0.1:8765; JAR=/tmp/cj.txt; PY=~/miniconda3/envs/partner/bin/python
CSRF=$(curl -s -c $JAR $B/api/session | $PY -c 'import sys,json;print(json.load(sys.stdin)["csrf_token"])')
curl -s -b $JAR -X POST -H "Content-Type: application/json" -H "X-CSRF: $CSRF" -H "Origin: $B" \
  -d '{"instance":"01","channel":"web","mode":"self_improvement","message":"请说明当前工作台状态"}' \
  $B/api/submit
```

返回 `job_id` 后：

```bash
curl -s $B/api/jobs/<job_id>            # status / current_event_id / completed_event_ids
curl -s $B/api/jobs/<job_id>/timeline   # 时间线
curl -s $B/api/jobs/<job_id>/trace      # run-trace（含 delivery 回执）
```

网页直接看：`http://127.0.0.1:8765/?job=<job_id>`。远程访问用 SSH 隧道：
`ssh -N -L 8765:127.0.0.1:8765 -p 22223 <user>@<cluster-host>`。

## 4. 模型配置（adream）

`partner_workspace/config/api.json`：

```json
{
  "apis": {"adream": {"base_url": "http://<adream-host>:8087/v1",
                       "api_key": "<sk-...>",
                       "model": "deepseek-flash",
                       "cognitive_model": "deepseek-flash"}},
  "default_provider": "adream"
}
```

- 改 provider 只改这里，**不要**再用 `PARTNER_OLLAMA_*` 环境变量（已从启动脚本移除；该 env 会覆盖 api.json 并解析成 ollama，是本轮重大事故根因）。
- 自检：`PYTHONPATH=~/partner $PY -c "from partner.adapters import direct_api; print(direct_api.chat('Reply with OK', max_tokens=16)); print(direct_api.get_last_usage())"`。

## 5. 常见故障

| 现象 | 原因 / 处理 |
| --- | --- |
| `ModuleNotFoundError: No module named 'partner'` | 启动时漏了 `PYTHONPATH=~/partner` |
| `ollama unreachable … <ip>:11434` | 某个 shell 里残留 `PARTNER_OLLAMA_*`，`unset` 后重启 runtime |
| `POST /api/submit` 400 | body 里必须含 `project_id` / `mode` / `direct_answer` 之一；并带 CSRF 头与 Cookie |
| `POST /api/submit` 403 | 没带 `X-CSRF` 或 `Origin` |
| Job 一直 `regression_track` | 历史问题（回归子 Job 卡住）：a002b22 后普通消息不会再投递回归 Job；历史卡住的 Job 可直接 `/api/cancel/<id>` |
| 网页 404 "job not found" | job_id 写错，或该 Job 在别的 workspace 里 |

## 6. 数据位置

| 内容 | 路径 |
| --- | --- |
| Job 定义 | `partner_workspace/state/application/jobs/*.json` |
| 事件运行记录 | `partner_workspace/state/run_logs/<job_id>/`（RUN_LOG.md / events.jsonl / token_ledger.jsonl） |
| 产物 | `partner_workspace/state/event_runtime/work/<job_id>/` |
| 运行日志 | `partner_workspace/logs/` |
| 备份（11-05 基线） | `~/partner_baseline_20261207/`（bundle + patch + status） |

## 7. 回退

```bash
cd ~/partner
git log --oneline -10
git reset --hard <commit>      # 只本地操作，绝不 push
```
