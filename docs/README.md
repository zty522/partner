---
id: rsi_docs_index
title: partner RSI 文档入口
tier: L1
authority: canonical
updated_at: 2026-12-22
owner: partner
tags: [rsi, docs, index]
schema_ref: ""
max_chars: 40000
---

# partner 公开契约与 RSI 研究资产

> 产品主叙事与安装/使用说明见根目录 [`README.md`](../README.md)。本目录的 `rsi/**` 是**实验性 RSI / 证据门研究资产**（次级/实验入口，非产品主路径）：定义、接口、门禁、证据与知识；通用 Agent Harness 的桌面/子 agent/数据/评测/安全接口也在此维护。
本地现状/交接/审计/实验原始记录在 `docs-local/`（不入库）。

## 阅读顺序

1. [RSI 宪章](rsi/charter.md)：什么算自进化、不变量、人的角色。
2. [自主进化](rsi/autonomy.md)：后台 daemon、静默门槛、预算、暂停与恢复。
3. [使用档案](rsi/usage.md)：对话/任务如何记录、RSI 如何只读消费。
4. [接口契约](rsi/interfaces/)：kernel ports、事件 schema、usage/evolution/host API。
5. [进化协议](rsi/evolution/)：候选生命周期、门禁、lab runbook、Active Learning、知识发布。
6. [知识记忆](rsi/knowledge/README.md)：自进化沉淀的可检索知识。
7. [证据规范](rsi/evidence/receipts.md)：job/artifact/sha256/benchmark 引用方式。
8. [公开 ADR](rsi/adr/)：已脱敏的架构决策。
9. `benchmark/`：RSI 的可复现评测与门禁任务集（见 `benchmark/README.md`）。

## 2026-12 新增资产

- [RSI 现状与实验室做法（2026-12）](rsi/evolution/rsi-landscape-2026-12.md)：
  OpenAI / Anthropic / Google DeepMind 的 RSI 公开材料、可借鉴协议、与 Partner 现状的差距分析，
  以及 GPT-Ada 70-agent 运行这一动机案例。
- [RSI 最小原型](rsi/evolution/rsi-prototype-2026-12.md)：候选 -> 确定性验证 -> 人类闸门 -> promotion/rollback。
- [外部资料检索接口](rsi/interfaces/research-external.md)：arXiv / Crossref / OpenAlex / Semantic Scholar
  多源检索、统一记录、缓存与退避；[ADR 0123](rsi/adr/0123-external-research-adapters.md)。
- [CUA 接口与 Freefall 风格引擎](rsi/interfaces/web-cua.md)：逐行命令 planner、风险闸、模式与桥侧契约；
  [ADR 0125](rsi/adr/0125-freefall-cua-planner.md)。
- [仿真嵌入设计](rsi/design/simulation-embedding-design-2026-12.md) 与
  [文献图景](rsi/design/simulation-literature-2026-12.md)（讨论优先的数字器官科研工作台）；
  [ADR 0124](rsi/adr/0124-simulation-embedding-workbench.md)。
- [RSI 原型 ADR 0126](rsi/adr/0126-rsi-minimal-prototype.md)。

## 约定

- 文档是契约而不是流水账：描述“现在成立什么”，历史放 `docs-local/` 或 Git 历史。
- `docs/rsi/interfaces/**`、`rsi/charter.md`、`rsi/adr/**` 由人工维护并冻结；
  `docs/rsi/knowledge/**` 只能通过 `knowledge.publish` 门禁写入。
- 用户对话、workspace 路径、job 运行日志等隐私数据**永不进入本目录**。
