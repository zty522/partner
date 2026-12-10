---
id: rsi_charter
title: RSI 宪章：partner 的自进化定义与不变量
tier: L1
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, governance, promotion, invariants]
schema_ref: ""
max_chars: 40000
---

# RSI 宪章

## 定义

partner 的自进化（RSI）是：**从真实使用与外部学习中发现问题，生成可执行的候选
（代码/编排/知识/能力），用确定性证据与门禁验证，在隔离环境应用，采集真实 outcome，
并把结论沉淀为可检索知识**的闭环。仅仅是模型自述、反思文本或一次测试通过，都不算自进化。

## 五条不变量

1. **证据先于主张**：任何 promote 必须能回读到机器证据（测试/回执/benchmark/artifact/sha256）。
2. **失败必须可回滚**：生产应用在测试或 benchmark 失败时必须自动回滚，不允许“带病上线”。
3. **不干扰用户**：自动进化在后台、独立执行；用户会话/任务运行时不执行有副作用步骤，
   等用户活动结束后再继续。
4. **接口优于分支**：能力通过 kernel port / seam / 声明式组合替换，而不是在 flow 里写 if。
5. **知识可审计**：知识条目有来源、版本、门禁记录；不能由模型直接写入生产记忆。

## 人的角色

- 设定目标与边界（charter、预算、允许的来源与目标文件）；
- 审批高风险动作（生产应用、外部学习来源、删除/改写历史知识）；
- 查看进化控制台，能暂停/恢复/触发/否决/给指令。

## 晋升与回滚

- 候选生命周期见 `evolution/candidate-lifecycle.md`；
- 门禁见 `evolution/gates.md`；
- 生产应用与回滚见 `evolution/lab-runbook.md`（后台 daemon 复用同一流程）。
