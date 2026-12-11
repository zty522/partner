---
id: rsi_evolution_multi_candidate_rounds
title: 多候选轮执行与选择（round_plan flows -> candidates -> selector）
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, research, candidates, round_plan, selection]
schema_ref: ""
max_chars: 9000
---

# 多候选轮执行与选择

## 机制

`round_plan` 可以为一个研究轮提出多个 flow。之前这些 flow 只是建议；现在 worker：

1. 从当前 `round_plan.semantic_output.flows` 提取去重后的候选 flow（最多 3 个）；
2. 只保留在当前 flow registry 中真实存在的 flow（无效名称跳过）；
3. 为每个候选创建一个独立候选 Job，共享同一 `root_event_id`、原始请求、附件摘要与上一轮证据；
4. 候选 Job 不自行续轮，只产出证据与回执；
5. 全部候选终态后，按候选组创建**一个确定性 selector Job**（job id 由组 id 哈希固定，避免并发重复）；
6. selector 的输入包含每个候选的 job/status/execute summary/verify 回执，要求比较并选择证据最强的一项；都不合格时明确拒绝。

## 候选组查询

候选 Job 可能使用任意 flow（如 active_learning），不是父 flow 的 project_iteration；
因此候选组查询必须覆盖同一 root 的全部 flow。`related_jobs(..., flow_type=None)`
表示不按 flow 过滤；否则 selector 永远找不到候选，真实测试中曾因此没有创建 selector。

## 候选证据抽取

候选 flow 可能是 active_learning（没有 execute/verify 节点）。selector 输入必须从
send/report/synthesize/handoff/execute 中抽取 message/summary/evidence_refs/files，
否则只会看到 verify={}、误判“候选无证据”。真实测试中曾因此把三个有实质发现的候选全部拒绝。

selector 是候选比较轮，不重复外部检索；source_retrieve 对
`intent_contract.candidate_selector_for` 直接跳过并返回说明。

## 约束

- 候选 flow 来自当前 `round_plan` 与 flow registry，不在代码里硬编码任务主题或 flow 白名单；
- 每个候选必须有独立证据；selector 不得把“候选清单”直接当结论；
- 候选/选择器共享 root chain，因此续跑气泡、附件摘要、notes provenance 隔离继续生效；
- selector 的 `execution_constraints.max_rounds=1`，避免选择后再自动开新轮造成循环。

## 测试

`tests/test_candidate_rounds.py` 覆盖：
- round_plan flows 去重/字符串行；
- 通用候选/选择器 prompt；
- 只对 registry 中存在的 flow 创建候选；
- 全部候选终态后只 enqueue 一个 selector。
