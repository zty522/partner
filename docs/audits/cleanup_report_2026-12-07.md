# 2026-12-07 清理与基线收口报告

**执行人**：lead（DSH agent，本机 Windows → CPU-3 SSH 22223）
**时间**：2026-12-07 17:00 – 23:40（Asia/Shanghai）
**范围**：Partner 仓库（`~/partner`，本地 main，未 push）

## 1. 目标（用户确认）

1. 保留 11-05 那批未提交 WIP（先立基线，可回退）。
2. 只留一个网页输入口：删 CLI / QQ / desktop-TUI / social-video 入口。
3. 删掉世界模型（latent_forecast）与 JEV。
4. 多实例概念收口（单人单实例 01）。
5. 模型 API 换成 adream（OpenAI 兼容，deepseek-flash）。
6. 从 adream 专用机 CPU-2 迁出，改跑 CPU-3。
7. 按用户"直接执行"授权：清理冗余/死代码、修版本与文档基线、把测试基线弄好。

## 2. 落地的提交（本地 main，未 push）

| commit | 内容 | 规模 |
| --- | --- | --- |
| `955e23f` | 保 11-05 WIP 快照（branch `wip-11-05`，tag `wip-11-05-baseline-20261207`） | 219 files, +17,234/−1,354 |
| `a9653f3` | 去掉 runtime launcher 里硬编码的 WSL-ollama env，模型改由 `config/api.json`（adream） | 1 file |
| `95044c7` | 多实例收口：用户可见面固定 01，前端删实例下拉 | 14 files, +391/−67 |
| `bbacc15` | 删世界模型 latent_forecast 与 JEV 阴影特性 | 47 files |
| `8568171` | 网页成为唯一入口：删 CLI 包/`__main__`/`shells/`/social_video/`scripts/messaging` | 72 files, +158/−11,351 |
| `95050e6` | 删 QQ 投递通道与机器人时代遗迹（delivery 改 web-only） | 94 files, +790/−5,921 |
| `a002b22` | 清垃圾（55 个 .bak、tmp 图）、版本统一 1.1.0、修 regression 子 job 误触发 | 若干 |
| `ad84319` | 删死代码：未被引用的旧模块 + campaign/shadow 脚本 | 176 files, −40,552 |
| `686ec2d` | 入 git 的契约测试门禁、README/AGENTS 更新、删失效生信 manifest | 12 files |

## 3. 规模变化

- 跟踪的 `.py`：**171,304 行 → 127,731 行（−43,573，−25%）**；文件 628 → 417。
- `git diff --shortstat 58d8d8e HEAD`：**462 files changed, +18,089 / −60,514**（含 WIP 快照增量）。
- 另有 gitignore 的 `benchmark/` 下 34 个测试文件随模块删除（磁盘已备份 `/tmp/deleted_backup*.tgz`）。
- 死代码审计：DEAD **94 → 8 个模块（约 5.5k 行）**，TEST_ONLY 38 → 8，STRING_ONLY 13 → 18（字符串引用保活，保留）。

## 4. 验证

- `python -m compileall -q partner scripts` → RC=0；8 个核心模块 import 冒烟全过。
- 新契约门禁入 git：`pytest tests -q` → **7 passed**（默认 `testpaths=["tests"]`；`benchmark/` 改为 `PARTNER_BENCHMARK=1` 才收集）。
- 服务在 CPU-3：web 8765 + 1 supervisor + 3 shared worker，`/healthz` 200，Windows SSH 隧道可用。
- 端到端：网页 `POST /api/submit`（mode=self_improvement，CSRF）→ job 跑完 self_improvement_cycle 16 事件，`status=completed`，token_ledger 全部 `model=deepseek-flash`，run-trace 中 `qq` 出现 0 次。
- 模型网关：CPU-3 → CPU-2 内网 `http://<adream-host>:8087/v1`（同一 New API，公网 22255 在 CPU-3 不可达），`/v1/chat/completions` 实测 200。

## 5. 已知问题 / 剩余债务（按优先级）

1. **网页提交是同步的**：`POST /api/submit` 内部先做 1–2 次模型调用（intent counter/synthesize），实测 **~50s** 才返回 job_id；期间页面/客户端要等。建议改成"先收单返回 queued，再异步做意图"，或给 intent 调用降档/缓存。
2. **job 生命周期**：历史上有子 job（regression / autonomous_evolution）终态不收尾导致主 job 长轮询；本轮已修 regression 误触发（`a002b22`），但子 job 收尾本身未见专门修复，e2e 观察一次通过。
3. **测试基线仍红在 benchmark/**：`benchmark/` 被 .gitignore 排除（不入 git、无 CI 门禁），基线约 74F/11E（缺 torch/sklearn、版本断言、旧环境路径）。已加 markers 与契约门禁，中期应把 ~20 个契约测试迁入 `tests/`。
4. **服务仍是 nohup，不是 systemd**；`deploy/` 里的 unit 仍指向 `/home/os` 旧路径，没有 restart 策略。
5. **前端 bundle 需手动重建**（`partner/web/frontend_src` build 后产物入库）；改前端后要重新 build。
6. 级联死代码还剩 DEAD 8 个（约 5.5k 行）+ TEST_ONLY 8 个，需再跑一轮并连带删 benchmark 测试。
7. 生信 CLI wrapper（plink/iqtree/bcftools/cytobridge/diffexp/enrichment/pocketflow）原判定为死代码已删；其 manifest 也已删除。若需要恢复：`/tmp/deleted_backup.tgz` 内有 wrapper，manifest 可从 git 历史取回，但 manifest 里 command 仍是 `/home/os/miniconda3/bin/python3` 旧路径，需一并修。
8. `docs/current_status.md` 等文档本轮已重写；`docs/` 与 `benchmark/` 保持 gitignore 本地化（AGENTS.md 规则）。

## 6. 回退

- 回到本次清理前（11-05 WIP 保留）：`git reset --hard wip-11-05`（= `955e23f`）。
- 回到 WIP 之前的官方 HEAD：`git reset --hard 58d8d8e`。
- 全量备份：`~/partner_baseline_20261207/`（bundle 含全部分支/tag、`wip_tracked.patch`、状态快照）。
