---
id: rsi_evolution_feature_candidates
title: Feature 复合候选
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, feature, candidate, composite]
schema_ref: ""
max_chars: 9000
---

# Feature 复合候选

用户需求经过变更路由器选为 `feature` 后，不能只改一个文件；一个功能通常需要
handler/code、文档、flow、测试、UI/config 一起变化。`feature_candidate.py` 把它们作为
一个候选验证和隔离 staging。

## 工件契约

```json
{
  "feature_id": "...",
  "title": "...",
  "artifacts": [
    {"artifact_type": "code_patch", "unified_diff": "...", "target_files": ["partner/..."]},
    {"artifact_type": "docs_patch", "unified_diff": "...", "target_files": ["docs/rsi/..."]},
    {"artifact_type": "flow", "flow_document": {...}},
    {"artifact_type": "tests", "target_files": ["tests/..."]}
  ]
}
```

- 必须包含 `code_patch` 与 `docs_patch`；
- 允许 `flow`、`tests`、`ui`、`config`、`skill`、`prompt`；
- code/UI/config 路径必须在 `partner/` 且不能碰 docs/tests/benchmark、frozen 层；
- flow 文档走 schema/依赖/事件/交付节点校验；
- docs 走 docs 路径/隐私检查；
- 风险固定为 high，必须审批，回滚为 feature commit 回退。

## 隔离 staging

`stage_feature_candidate()`：

1. 在隔离源码树（优先 git worktree；旧 git 用 `git archive HEAD | tar -x` + patch）
   同时应用所有 diff；
2. flow 工件写入隔离树的 definitions/index；
3. 运行 `build_docs_catalog`、`check_docs`（可选）和声明的 tests；
4. 写 `state/evolution/features/<id>/feature.json` 回执；结束清理隔离树。

任何校验/检查失败都不应用生产仓库。低风险 docs 可走 docs 专用闭环自动应用；
feature 必须经过风险审批与灰度（后续任务）。
