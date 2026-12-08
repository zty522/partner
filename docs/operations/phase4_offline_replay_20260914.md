# Phase 4 — 离线回放 5 个 REPLAY_CASE (2026-09-14)

> 目标: 在 partner runtime 不动的情况下, 跑 5 个 REPLAY_CASE, 收集 evidence (event trace / prompt / source version / test hash / expected vs actual / decision). 不允许放宽验收.

## 1. 跑测结果

| Case | Source | source_sha256 | 结果 | time | 实际机制文件 |
|---|---|---|---|---|---|
| F1 validate_constraints | benchmark/evolution/test_replay_F1_request_budget.py | 见 REPLAY_REPORT.json | **8/8 PASS** | 0.83s | partner/runtime/request_budget.py |
| F2 synthesize route retry | benchmark/evolution/test_replay_F2_synthesize_route_retry.py | 同上 | **6/6 PASS** | 0.75s | partner/events/interaction.py |
| F3 assess_next guard | benchmark/evolution/test_replay_F3_assess_next_guard.py | 同上 | **5/5 PASS** | 0.57s | partner/events/decision.py |
| F4 message_critic audit cache | benchmark/evolution/test_replay_F4_message_critic_audit_cache.py | 同上 | **3/3 PASS** | 1.32s | partner/events/presentation.py |
| F5 sources path normalize | benchmark/evolution/test_replay_F5_sources_path_normalize.py | 同上 | **8/8 PASS** | 0.91s | partner/events/autonomous_evolution.py |

**30/30 pass across 5 cases, 0 fail.**

## 2. 关键决策 (每个 case)

### REPLAY_CASE_F1 — pass

真机制 `validate_constraints` 在 7 个 known keys 全部 type/range check 通过, 7 条契约 (已知 key / unknown reject / 7 个 bool / action_seconds clamp / run_until_epoch reject / max_rounds 1-50 / empty dict) 全部 work. 无回归.

### REPLAY_CASE_F2 — pass

真机制 `_intent` 在 route 是数组 / dict / 错值时正确触发一次 retry, 仍非法 raise ValueError. model_calls 计数 = 1 或 2, 不无限重试. 6 个 case (直答 / project_iteration 接受 + list retry 成功 + invalid string retry 成功 + 双 invalid raise + missing field raise) 全 work.

### REPLAY_CASE_F3 — pass (含 2 个真机制 quirk pinned)

- Q-1: `assess_next` 总是把 `route=continue_project` 标 `continuation_kind='remediation'` + `business_delta=False`, 不区分 verify 是否成功. Pinned 在 F3 第 2 test.
- Q-2: `value` dict 引用传递, retry 内 `value.update(...)` 修改 primary_route. 副作用模式. Pinned 在评估注释.
- 真机制 work: weight < 0.25 → waiting, primary_route not in allowed → invalid_primary_route, 3 重不通过 → fail.

### REPLAY_CASE_F4 — pass

真机制 `message_critic` 跨 attempt 复用 fact_audit. 3 个 case (首次跑 LLM 写盘 / 同 fingerprint 复用 cache / 不同 fingerprint 失效 cache) 全 work. 修复的 24 万字符超时问题 (line 142-148 `cached_audit` + `save_message_review`) 真有效.

### REPLAY_CASE_F5 — pass

真机制 `sources` 在绝对路径 / 仓库外路径 / 非 .py 路径 / 非 partner/ 路径 全部正确 skip 或 raise. resolve + normalize + raise 三道防御全 work.

## 3. 决策

**0 fail, 0 放宽, 0 跳过**. 5 个真机制契约都被 partner runtime 自动 work. Phase 2 写的 30 个 unit test 锁住这些契约, 任何后续重构破坏就 fail.

## 4. 收集的 evidence

存 `/home/os/phase4_replay/`:
- `REPLAY_REPORT.json` 综合报告
- `test_replay_F{1-5}_*.json` 每 case 详细 (source hash, test results, partner source versions per file, full stdout)
