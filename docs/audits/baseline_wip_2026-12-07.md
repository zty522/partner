# 2026-12-07 WIP 基线 + 抢救记录

> 本文件由 2026-12-07 会话写入（本地文档，不提交、不 push）

## B1：11-05 WIP 基线（已落地）

| 项 | 值 |
| --- | --- |
| 提交 | `955e23f` chore(baseline): preserve 2026-11-05 WIP snapshot |
| 父提交 | `58d8d8e`（= origin/main，pre-WIP 回退点） |
| 分支 | `main`（本地领先 origin/main 1 个提交，未 push）、`wip-11-05` |
| tag | `wip-11-05-baseline-20261207` |
| 内容 | 219 文件，+17234/−1354（166 个修改 + 新增 evolution/runtime/quality/scripts 等源文件） |
| 未纳入 | `temp.md`（问题清单）、`tmp_replay_figs/`（生成图片）——原处保留，另复制到备份目录 |

### 备份目录 `~/partner_baseline_20261207/`

- `partner_repo_20261207_all.bundle`（43MB，`git clone` 可直接还原全部历史）
- `wip_tracked.patch`（1.1MB，11-05 对已跟踪文件的完整 diff）
- `status_before.txt`（216 条原始 git status）、`head_before.txt` / `head_after.txt`、`staged_status.txt`
- `temp.md` 与 `tmp_replay_figs/` 副本

### 回退方式

```bash
cd ~/partner
git reset --hard 58d8d8e            # 回到 11-05 WIP 之前
git reset --hard wip-11-05          # 回到本基线快照
git clone ~/partner_baseline_20261207/partner_repo_20261207_all.bundle /tmp/restore_check
```

## 同日抢救动作（B 阶段前两步）

- **模型接入 adream**：`~/partner_workspace/config/api.json` 新增 `apis.adream`（base_url=`http://127.0.0.1:8087/v1`，model=`deepseek-flash`），`default_provider=adream`；备份 `api.json.bak_20261207_adream`。
  - 说明：用户给的 `localhost:3000` 在 CPU-2 上不可达；同一 New API 网关在 CPU-2 本机监听 `127.0.0.1:8087`（公网映射 `<cluster-host>:22255`），`/v1/models` 与 `/v1/chat/completions` 均验证可用。
- **Web 控制台**：`scripts/runtime/run_partner_web.py --workspace ~/partner_workspace`，监听 `127.0.0.1:8765`，healthz 200，前端静态包正常（Vite 构建）。
- **Runtime**：`scripts/runtime/run_instance_native_runtime.py --instances 01 --bounded-acceptance` 已起（channel host 01 + shared worker）。
- **端到端冒烟**：`partner_submit.py --instance 01 --mode direct_answer` 提交 `job_9acfb429bdfe4936`，事件 Runtime 真实执行（self_improvement_cycle）。

## 注意

- 服务均为 nohup 后台进程（非 systemd），重启机器后需重新拉起；deploy/ 里的 systemd unit 仍指向旧路径，尚未修。
- 下一步：C 阶段（网页唯一入口，删除 QQ/CLI/世界模型/jev 入口）需先给 web 入口补一个「只留网页」的收口方案，再动代码。

## 17:22 更新：端到端冒烟通过 + 修掉一个真 bug

- 首次冒烟 `job_9acfb429bdfe4936` 在 `promote` 事件失败：`RuntimeError: model failed after 2 attempts: ollama unreachable`（<ip>:11434）。根因：`scripts/runtime/run_instance_native_runtime.py` 里硬写死 `os.environ.setdefault("PARTNER_OLLAMA_BASE_URL", "http://<ip>:11434/v1")`（WSL+Windows ollama 时代遗留），而 `direct_api._resolve_api_json()` 让该 env **优先于 api.json**，于是所有模型调用都走 ollama。
- 修复：注释掉该脚本里全部 `PARTNER_OLLAMA_*` setdefault（本地提交 `a9653f3`），LLM 统一由 `config/api.json` 决定（`default_provider=adream`）。备份 `scripts/runtime/run_instance_native_runtime.py.bak_20261207_login`。
- 重启后冒烟 `job_a9629d41eb1d4460` **completed**：self_improvement_cycle 16 个事件全过，模型调用真实走 `provider=adream, model=deepseek-flash`（如 notes_promote 18.2s / 1729+194 tokens），无 error。
- 注意：`run_partner_web.py` 启动需 `PYTHONPATH=~/partner`，否则 `ModuleNotFoundError: partner`。
