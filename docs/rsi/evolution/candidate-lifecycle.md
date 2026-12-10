---
id: rsi_candidate_lifecycle
title: 候选生命周期
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, candidate, lifecycle, promotion]
schema_ref: ""
max_chars: 40000
---

# 候选生命周期

状态：`proposed → isolated → validated → gated → promoted | rejected → retired`

1. **proposed**：来自使用信号/用户指令/Active Learning/人工；必须写来源与假设。
2. **isolated**：在硬链接快照/隔离目录验证，冻结测试与 manifest；记录 sha256。
3. **validated**：确定性证据（reproducer/regression/benchmark）；失败则 rejected 或退回。
4. **gated**：证据门禁（consistency/outcome/benchmark/安全）+ 审批（高风险动作）。
5. **promoted**：生产应用（可回滚）或登记为知识/能力；`production_effective` 必须可验证。
6. **retired**：被更好候选替代或回滚；保留历史，不删除。

要求：每个候选有唯一 id、artifact_type（code_patch/workflow/knowledge）、source_episode_ids、
success_criteria、applicability、rollback 说明。状态转换写事件，供控制台与审计读取。
