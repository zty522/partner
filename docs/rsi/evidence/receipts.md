---
id: rsi_evidence
title: 证据与回执引用规范
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, evidence, receipt, sha256]
schema_ref: ""
max_chars: 40000
---

# 证据与回执

自进化结论必须可回读。引用格式：

- **Job**：`job_id`（12–32 hex）；运行时 Job 记录在 workspace 的 state 目录下。
- **Artifact**：`artifact_id` + `name` + `sha256`；下载/回读路径记录在回执里。
- **Benchmark**：`benchmark_run_id` + task ids + `report.json` 路径 + 汇总分数。
- **隔离实验**：`experiment_id` + `manifest.json` 的 `patch_sha256/manifest_sha256`。
- **进化周期**：`evolution_run_id` + step 事件序列 + 本次改动 commit（如有）。
- **知识**：`knowledge_id` + 来源（commit/receipt/url）+ 门禁记录。

规则：没有回执的数字、链接、结论不得进入 promote 证据；不能用模型自述替代回执。
