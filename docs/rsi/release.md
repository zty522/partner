---
id: rsi_release_engineering
title: 发布与版本工程（版本 / CHANGELOG / tag / CI report）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, release, versioning, changelog, ci, github]
schema_ref: ""
max_chars: 16000
---

# 发布与版本工程（G16）

## 版本

- 单一版本源：`pyproject.toml`、`partner/__init__.py` 必须一致（`release_check` 强制）；
- 语义版本：公开接口/协议变化升 minor；只有兼容修复升 patch；
- 当前 `1.3.7`：flow 候选增加真实行为 canary（隔离 flow 安装 + 临时 partner 跑场景 + baseline/candidate 对比），canary 失败/更慢则拒绝应用；1.3.6 的 flow 候选/JSON 权威与 1.3.5 的研究 flow 仍有效。

## CHANGELOG

- 根 `CHANGELOG.md` 以 `## [<version>] - <date>` 开头；每个 release 必须有一条；
- 只写“当前事实/新增能力/变更”，历史过程留在 commit/docs-local。

## 发布检查

```bash
python scripts/release_check.py --check                 # docs/benchmark/prepush/tag 全检
python scripts/release_check.py --check --skip-benchmark # 快速本地检查
python scripts/release_check.py --check --require-tag v1.3.0
```

检查项：版本一致、CHANGELOG 条目、CI workflow（含 artifact upload）、docs catalog/check、
公开树无 `docs-local`/`benchmark/local` 跟踪文件、prepush 泄漏扫描、benchmark fast 门禁、
可选 tag 存在。报告写到 `docs-local/release/ci_report.json`（本地，不入库）。

## GitHub CI / artifact

`.github/workflows/ci.yml`：push main/tag、PR 时安装依赖，执行 `scripts/ci.sh`
（单测 + docs + benchmark + flow drift + architecture），并把
`benchmark/.report/report.json` 作为 **benchmark-report-<sha>** artifact 上传。
公开树（`docs/rsi/**`、`benchmark/**`）随代码发布；`docs-local/**`、`benchmark/local/**`
永不进入公开仓库。

## Tag / push

- 发布 tag：`git tag -a v1.3.0 -m "..."`；push tag 仍需 owner 当轮明确授权，
  且 push 前必须 `scripts/security/prepush_check.sh` 通过；
- 已打本地 tag、未 push 时，release_check 的 `--require-tag` 仍通过（tag 本地存在）；
- GitHub 可见性/actions 实跑只能在 owner 授权 push 后由远端验证；本仓库不擅自 push。

## 0116 遗留矛盾关闭

0116 的“差距表”已由 ADR 0117 的 G1–G16 实现逐项覆盖（组合/dump-config、生产应用 benchmark
门禁、session log 迁移、研究引用流水线、Host API、docs/benchmark 公开化、CI artifact 等）；
0116 状态更新为 **superseded/closed**，细节映射见公开 ADR 0116 文末“结项”节。

## 验收

`tests/test_release_engineering.py`：版本一致、CHANGELOG 条目、CI workflow artifact、公开树
无私有目录跟踪、release gate 可运行（跳过 benchmark 的快速检查）。真实 release_check 全检
（含 benchmark fast + prepush）通过后创建本地 tag `v1.3.0`。
