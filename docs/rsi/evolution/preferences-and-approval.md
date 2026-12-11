---
id: rsi_evolution_preferences_approval
title: 偏好运行时与风险审批
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, preferences, approval, rollback]
schema_ref: ""
max_chars: 9000
---

# 偏好运行时与风险审批

## 偏好运行时

`preference_runtime.py` 只使用 `consent_personalize=True` 的偏好信号：

- `effective_preferences(workspace, user_scope)` 合并默认值与用户偏好；
- `style_hint()` 生成表达方式提示（简洁/详细/语言/自定义风格）；
- `apply_preferences_to_contract()` 把偏好写入 `intent_contract.user_preferences`
  与 `response_style_hint`，不改变 flow/profile/workstream。

Web turn 在创建 Job 前读取当前用户偏好并写入 contract；`message_compose` 只在
提示里加入“用户偏好（仅影响表达，不改变事实/质量结论）”。因此偏好是用户级默认值，
不会绕过质量门禁或把研究任务送进快速档。

## 风险审批状态机

`approval.py`：

```
proposed -> approved | rejected
approved -> applied
applied  -> rolled_back
```

- 每次 transition 追加到 `state/evolution/approvals.jsonl`，带 `prev_hash/hash`；
- 非法 transition（如未审批直接 applied、未 applied 直接 rollback）被拒绝；
- feature 等高危工件必须走 approved -> applied；回滚留 reason/evidence。

审批状态机与 feature flag/cohort 灰度、自动 lab 是后续任务。
