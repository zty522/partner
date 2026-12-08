# ADR 0081：实验合成证据与真实 Issue 可回滚 Canary

**日期**：2026-09-09  
**状态**：Accepted

## 背景

Sprint 24 原实现把 `molecular_method_candidate_metrics.json` 中任意非空
`synthesis_success` 数字计作 `experimental_synthesis_evidence`。该字段可能来自计算代理、手写
fixture 或模型估计，不能证明发生过物理实验。Sprint 25 的 rollback drill 又只验证了路由开关，
没有绑定真实 Partner Issue，也没有比较 baseline 与 Candidate 行为。

本轮操作员明确授权：暂不把第三个自然日期作为本次验收条件，但其他门必须真实测试。该授权不改写
历史日期，也不删除默认严格门；只产生一个显式 `operator_authorized_without_calendar_day_gate` 审计口径。

## 决策

1. 新增 `experimental_evidence.py`。公开湿实验记录必须位于
   `external/literature`，重开源文件并核对 SHA-256、逐字 quote、稳定 citation、非 proxy 实验类型、
   数值测量与实验次数；docking、SA、simulation 均不能通过。
2. `synthesis_success` 旧字段改名为 `legacy_synthesis_proxy_trials`，永不再满足实验门。
3. Sprint 24 的实验门是“带 provenance 的公开/外部湿实验事实已被系统真实使用”。是否已有
   **Partner Candidate ID + canonical SMILES 对应的湿实验**另列为更强的 downstream check；当前仍为
   false，绝不声称 Partner 自己做过合成。
4. `assess_sprint24(ignore_calendar_days=True)` 只在显式调用时忽略两处日期门，默认仍严格要求自然日期。
5. production canary 可以绑定 append-only Issue。Issue 必须真实存在且仍为 open/investigating；绑定信息、
   原始证据、Candidate、预算和回滚原因全部进入 control/evolution 账。
6. 新增 `run_issue_bound_context_canary`：真实执行 baseline → authorize → resolve → allow-listed Event
   Candidate → outcome accounting → finally rollback → post-rollback resolve。任何异常也必须走回滚。

## 真实证据

### 公开湿实验记录

- 来源：`external/literature/discovered/2609.04564v1.md`
- 来源 SHA-256：`e7b12544a270656339941cb3fec167ea06f79f12fbd667e7370aa08941006893`
- 物理实验事实：五天 flow-chemistry、23 次实验、公开报告产率 30% → 59%。
- Evidence：`synth_evidence_b4e990e8042894fb`
- 判定：`external_published_wet_lab=true`；`partner_executed=false`；
  `partner_candidate_wet_lab_validation=false`。

### 真实 Partner Issue Canary

- Issue：`issue_7f1e077697f6`，04 续跑丢失上一轮 artifact handoff / Receipt。
- Candidate：`candidate_research_downstream_a420574f08ad`。
- Canary：`canary_14d182b37eff20c0`。
- baseline（同为 9000 字符预算）：Receipt protected=false、trajectory=0、research evidence=0，真实复现。
- Candidate：保住当前 `receipt_8192b06c76fe`，取回 3 条同项目 trajectory、2 个重新核验的源码/论文证据。
- outcome：accepted=1、failed=0；随后显式 rollback，post-rollback route inactive。
- Candidate 仍为 `candidate`、`production_effective=false`；这是一条受限生产观察，不是全量晋升。
- 机器结果：`share/mind/governance/experience_guided_policy/production_canary_evaluations/`
  `canary_14d182b37eff20c0/issue_bound_canary_result.json`。

首次授权被旧 readiness digest 挡住；根因是旧投影摘要与当前算法不一致。系统没有绕过校验，而是用原
MiniMax matched 实验路径和当前演化账重新生成 attestation 后重跑。失败尝试与成功尝试均保留。

## 边界

- 操作员口径下 Sprint 24 的非日期门已通过；默认严格口径仍保留日期要求。
- 公开实验事实不等于 Partner 生成分子的湿实验成功；后者仍是明确缺口。
- 本轮证明一个真实 context Issue 的 Candidate canary 与回滚，不证明任意代码补丁都可安全生产晋升。

