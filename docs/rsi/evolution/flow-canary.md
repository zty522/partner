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

flow 生产应用（`apply_flow_candidate`）在写任何文件前：
1. 结构校验（schema/版本/依赖/事件/交付节点）；
2. 必须存在匹配 `flow` 的 canary 场景，否则拒绝；
3. baseline 与 candidate 都必须完成场景（状态、产物、关键消息内容）；
4. candidate 不能比 baseline 慢（当前以完成时间为准），否则 inconclusive/rejected；
5. 通过后才写 JSON+index、刷新 frozen contracts、commit，并继续 benchmark fast + flow check；
   任一失败自动 revert。

## 已知限制

- 单次 canary 受模型/网络波动影响；下一步需多 attempt/中位数与更细的质量断言；
- 场景只覆盖 research_brief（其他 flow 加场景后才能应用候选）；
- canary 使用真实模型/端点，不进 GitHub CI，只作为本地/自进化门禁。
