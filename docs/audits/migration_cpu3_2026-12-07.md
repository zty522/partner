# Partner 迁移记录：CPU-2 → CPU-3（2026-12-07）

## 决策
- CPU-2（SSH 22222）专跑 adream 的 New API（:8087），不再跑 partner。
- partner 迁到 CPU-3（SSH 22223，36 核 / 250G，迁移时 load 0.00）。`~` 为 NFS 全节点共享，代码与 workspace 无需搬迁。

## 已执行
1. 清空 CPU-2 上的 partner 进程（runtime / worker / web）；New API（`~user/newapi-runtime/new-api --port 8087`）未动。
2. `~/partner_workspace/config/api.json`：`apis.adream.base_url` 由 `http://127.0.0.1:8087/v1` 改为 `http://<adream-host>:8087/v1`（CPU-2 内网地址）。备份：`api.json.bak_cpu3_20261207`。
   - `<cluster-host>:22255`（公网映射）在 CPU-3 上 connection refused，不可用；`<adream-host>:8087` 实测 200。
3. 在 CPU-3 以 nohup 启动（env：`PYTHONPATH=~/partner`，已 unset `PARTNER_OLLAMA_*`）：
   - web：`python scripts/runtime/run_partner_web.py --workspace ~/partner_workspace` → `127.0.0.1:8765`（pid 315689）
   - runtime：`python scripts/runtime/run_instance_native_runtime.py --workspace ~/partner_workspace --instances 01 --bounded-acceptance`（pid 315698）
   - shared_worker：pid 315701，env 中无 PARTNER_OLLAMA_*
4. Windows 侧 SSH 本地转发：`ssh -N -L 8765:127.0.0.1:8765 -p 22223 <user>@<cluster-host>`，浏览器打开 `http://127.0.0.1:8765/`。

## 验证
- `GET /healthz` → 200 `{"ok":true,"workspace":"~/partner_workspace"}`；`GET /` → 200（Partner 工作台 SPA）。
- web 提交（POST /api/submit）：`job_adb3391cb1474dd8` → **completed**，self_improvement_cycle 16 个事件全过；token_ledger 4 条全部 `model=deepseek-flash`（lifecycle_publish_gate ×2、improvement_narrative_humanize、notes_promote）。
- `/api/jobs/<id>` 可查；web 链接 `/?job=<id>`。

## 注意事项（踩过的坑）
- web `/api/submit` 需要 CSRF：先 `GET /api/session`（拿 cookie + csrf_token），POST 时带 cookie 与 `X-CSRF: <token>` 头；body 必须含 `project_id` / `mode` / `direct_answer` 之一（否则 400）。
- CLI `partner_submit.py --mode direct_answer` 走同步直答路径，返回 `job_id=""` 是设计行为，不是失败（不是每个提交都会创建 Job）。
- 服务仍是 nohup 管理，没有 systemd；`deploy/` 里的 unit 仍指向旧路径 `/home/os`（无效）。

## 回退
- 更换节点：只需停进程、在新节点用同样命令启动；若新节点网络不同，改 `api.json` 的 adream base_url。
