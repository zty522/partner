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

## 后续方向

学习→候选→benchmark→隔离验证→晋升的自动化；负知识（学而无用/有害）也保留，
避免重复学习。Active Learning 的评测任务见 `benchmark/tasks/active_learning/`。
