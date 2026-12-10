---
id: rsi_active_learning
title: Active Learning：外部学习（初版）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, active-learning, github, external-sources, license]
schema_ref: ""
max_chars: 40000
---

# Active Learning（外部学习）

## 目标

自进化不仅从本地用户使用学习，也能主动/被触发地从外部学习（如 GitHub 有用的代码实现、
官方文档、论文），把“可复用的模式/方法/契约”转成候选，经门禁后进入能力或知识。

## 初版范围（G13）

1. 来源：GitHub 代码搜索/单仓库 README + 官方文档（arXiv 后续）。
2. 许可：允许列表（MIT/Apache-2.0/BSD 等）；未知/受限许可拒绝，并记录原因。
3. 安全：外部内容只放进 `benchmark/local/external/` 或隔离目录；**不执行**不可信代码；
   抽取是文本/结构分析，不跑陌生脚本。
4. 产出：知识条目候选（`docs/rsi/knowledge`）+ 代码候选假设（交 lab 隔离验证，不自动改生产）。
5. 证据：url/commit/license/sha256/抽取理由写入 run 证据与知识 front matter。

## 初版实现（G13）

`partner/research/external_learning.py`：

- `LearningSource(local_path,url,commit,license,kind)`：输入本地已 clone/fixture 的外部源；
- 许可门禁 `detect_license()`：允许 MIT/Apache-2.0/BSD/ISC/MPL-2.0/CC0/CC-BY-4.0/Unlicense；
  GPL/AGPL/未知/声明与检测不一致 → `LearningError`；
- 安全扫描：跳过 .git/二进制/超大文件/非文本；拒绝越界 symlink、secret-like 内容
  （sk-/ghp_/api_key=/PRIVATE KEY）；进入学习的文件记 sha256/chars；
- 证据：`url/commit/license/manifest_sha256/files[{path,sha256,chars}]/fetched_at`，随候选保存；
- 抽取：只读 README/docs/Python docstring 文本，按 pattern/contract/should/must/做法/机制/接口
  等 cue 选段落，生成知识候选（`production_effect=false`、`requires_approval=true`）；
- 候选只写 `<workspace>/state/active_learning/{candidates,index.json}`，**不写** `docs/rsi/knowledge`；
- `promote_candidate(id, approved=True)` 是唯一入库路径：显式审批后经
  `RSIKnowledgeStore.publish` 门禁写入公开知识库（版本/来源/敏感校验照常生效）；
- CLI：`python -m partner.research.external_learning --workspace ... --path ... --url ... --commit ...`，
  审批发布用 `--promote <id> --approve`；
- 评测：`benchmark/tasks/active_learning/external_learning`（MIT 通过/GPL 拒绝/证据/候选 gated/
  不写生产）。

## 真实网络抓取（GitHub）

```bash
python -m partner.research.external_learning --workspace <ws> --fetch-url https://github.com/<owner>/<repo>
python -m partner.research.external_learning --workspace <ws> --fetch-url <repo> --ref <branch|tag|sha>
```

- 通过 `https://codeload.github.com/<owner>/<repo>/tar.gz/<ref>` 下载公开仓库 tarball；
  用 GitHub commit API 解析真实 commit sha（`GITHUB_TOKEN` 可选，用于限流）；
- 归档安全：拒绝绝对路径/`..`/设备/硬链接、symlink 跳过、成员数与解压总量上限、
  下载大小上限；隔离临时目录，学习完成后删除源文件（只保留文本证据与候选）；
- 许可/安全/证据门禁与本地源一致；`fetched` 记录 `{url, commit, tarball_sha256, network:true}`；
- 网络失败/归档不安全 → `LearningNetworkError`，不会半写入候选。

真实验证（2026-12-10）：`https://github.com/npm/ini`（ISC）抓取成功，commit
`3c96c74f…`、tarball sha256、4 个文本文件与 2 个知识候选，`production_effect=false`。

## 后续方向

学习→候选→benchmark→隔离验证→晋升的自动化；负知识（学而无用/有害）也保留，
避免重复学习。Active Learning 的评测任务见 `benchmark/tasks/active_learning/`。
