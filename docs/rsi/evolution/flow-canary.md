---
id: rsi_evolution_flow_canary
title: Flow 候选行为 canary
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, flow, canary, benchmark, gate]
schema_ref: ""
max_chars: 14000
---

# Flow 候选行为 canary

flow 候选只通过结构校验不够：必须实际完成固定场景，才允许进入生产应用。
canary 用 `PARTNER_FLOWS_DIR` 把候选 flow 装进隔离 definitions 目录，启动临时
partner web+executor，跑 repo 内固定场景，比较 baseline（当前定义）与 candidate。

## 组成

- 场景目录：`benchmark/flow_canary/scenarios/<id>/`
  - `scenario.json`：`flow`、`prompt_file`、`workspace`、`timeout_seconds`、
    `expect.{status,files,message_contains}`；
  - `workspace/`：固定 fixture（不含用户/私有数据）；
  - `prompt.txt`：场景任务。
- 运行器：`partner/evolution/flow_canary.py`
  - `install_candidate_flow()`：复制定义树 + 候选 JSON/index，`PARTNER_FLOWS_DIR` 指向它；
  - `run_partner_scenario()`：临时 web+executor，`/api/turn` 提交，轮询终态，
    检查产物文件/消息子串；
  - `evaluate_flow_candidate()`：baseline + candidate 两次运行，写
    `state/evolution/canary/<id>/canary.json` 回执，decision=promoted/rejected/inconclusive。
- CLI：`python tools/flow_canary.py --candidate <flow.json> --workspace <ws> --config-source <ws>`
  （工具层安装 composer；evolution 模块不 import boot）。

## 门禁

- **晋升门禁**：`promotion_decide` 对 flow 候选要求 canary report 且
  `decision=promoted`；缺失/失败即 inconclusive，不允许仅凭结构校验晋升。
- **生产应用**（`apply_flow_candidate`）在写任何文件前：
1. 结构校验（schema/版本/依赖/事件/交付节点）；
2. 必须存在匹配 `flow` 的 canary 场景，否则拒绝；
3. baseline 与 candidate 都必须完成场景（状态、产物、关键消息内容）；
4. candidate 不能比 baseline 慢（当前以完成时间为准），否则 inconclusive/rejected；
5. 通过后才写 JSON+index、刷新 frozen contracts、commit，并继续 benchmark fast + flow check；
   任一失败自动 revert。

## 统计门禁（1.3.24）

attempts>=2 时，promoted 还要求 candidate ok-rate=100% 且 candidate median
seconds <= baseline median seconds；单 attempt 仍用 best-of。receipt 的
`stability.stable_gate` 记录使用哪种门禁，避免“best-of 偶然更快”被当作稳定改进。

## 质量优先 rubric（1.3.14）

场景可声明 `expect.quality`：

- `min_message_chars`（完整性/用户可读性）；
- `require_links`（证据/引用）；
- `forbidden_message_substrings`（禁止 simulated/placeholder/模拟）；
- `required_sections`。

canary 记录每次运行的 `quality.{ok,checks,score}` 与 `candidate_quality_mean`；
候选质量分低于 baseline 即 rejected，即使更快也不应用。产物/消息/诚实检查仍是硬门禁。

## 跨-flow A/B（1.3.11）

`evaluate_flow_ab()` 支持多场景、失败重试与质量优先裁决：只有 flow_b 全部场景通过、质量不降、
且不更慢才建议 retire；失败运行先重试，避免把基础设施抖动当 retirement 证据。
用 canary-only 环境变量（`PARTNER_CANARY_FORCE_FLOW` /
`PARTNER_CANARY_FORCE_PROFILE`）把同一场景强制跑两个 flow，比较质量/时延并给出
`retain_flow_a` / `retire_flow_a` 建议与回执。真实对比：
`quick_action` 66.89s vs `project_iteration` 132.07s（同场景双方都通过）→ 保留
`quick_action`。该机制也可用于未来“短流程是否值得保留”的证据化裁决。

## 场景与多 attempt

- 场景按 flow 分组：`scenarios_for_flow()` 返回全部匹配场景，apply 门禁要求全部通过；
- 运行时校验场景声明的 `flow` 与 Job 实际 `flow_type` 一致，候选不能靠路由到别的 flow“通过”；
- 已覆盖：`research_brief`（papers/missing/conflict/user_need）、`quick_action`
  （listing/config/quality）；quality 场景要求质量分、冲突论文必须双数字、用户需求场景必须给
  建议与风险；
- 场景支持 `files`/`files_content`（文件可位于 workspace 任意子目录）与 `forbidden_files`
  （防止伪造交付物）；
- `attempts>1`：每侧运行多次，取“先 ok、再最快”的一次，降低模型波动误判；
- held-out 场景 `research_brief_missing` 校验缺少证据时必须诚实 blocked、不得伪造 report.md。

## 已知限制

- canary 使用真实模型/端点，不进 GitHub CI，只作为本地/自进化门禁；
- 场景仍以 research_brief 为主，其他 flow 需先补场景才能应用候选；
- 稳定性依赖多 attempt，成本较高；下一步做中位数/置信区间与更细质量断言。
