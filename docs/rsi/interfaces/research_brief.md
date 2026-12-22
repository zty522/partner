---
id: rsi_interface_research_brief
title: research_brief 研究简报 flow
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, flow, research, latency, workspace]
schema_ref: ""
max_chars: 12000
---

# research_brief 研究简报 flow

用于“证据已经在工作区里”的研究请求（例如“阅读 `papers/` 下的论文并写报告”、
“读 `external/` 并比较”）。它是一次有界的研究交付，而不是项目迭代轮。

## 选择条件（确定性）

- 消息是 research intent（`partner.routing.classify_request` 的 research 词）；
- 消息点名了**工作区内已存在**的证据路径（`papers/`、`external/`、`config/app.yaml` 等）；
- 没有“外部/最新/网上/在线/arXiv/GitHub/检索”等外部意图；写“不要外部检索”不算外部意图。

不满足时仍走 `project_iteration`（外部研究）或 `quick_action`（本地操作）。

## 节点（v1.1.0，9 个）

```
understand → inspect → research → plan → execute → verify → compose → send
→ delivery_verify
```

v1.1.0（自进化闭环应用）：`critic` 被 canary 证据判定为最高延迟的可移除节点后删除，
`send` 直接依赖 `compose`；canary（papers + held-out missing，2 attempts）baseline
162.55s → candidate 107.82s（33.7% 提速），应用提交与回执见 evolution ledger。

- `research` = `active_learning.source_retrieve`：本地范围时只登记本地来源，不发起外部检索；
- `plan` 复用入口决策的 `precomputed_plan`（0 模型调用）；
- `execute` 带 `parameters={"inline_execute": true}`：同步执行，`verify` 能拿到真实回执；
- 不含 settlement / route / report_decision / notification / reconcile / remember /
  evolve / notes.promote 等项目管理节点。

## 质量与安全

- 工作区文件契约、诚实失败（blocked + 原因）、消息 compose/critic、引用/模板门禁都保留；
- 不改变审批/沙箱：写操作仍走工具流水线（审批 provider 照常生效）；
- external/最新/arXiv 研究暂不进入该 flow，仍走完整项目流程（后续再扩展）；外部资料检索的统一契约见 [research-external.md](research-external.md)。

## 验收

`tests/test_research_brief.py`：flow 节点/依赖/`inline_execute` 参数；本地证据路径识别
（含否定式外部检索）；`start_work` 对本地证据研究 pin `workstream_type=research_brief`。
agent_benchmark（外部沙盒）t3/t5 均 PASS；8 题全量总耗时 377s→302s，t3 116s→70s。
