# 固定回放案例 (Phase 2) — 2026-09-14

> 每个 case 包含: REPLAY_CASE_id, 描述, **预期行为 (硬契约)**, 当前实现状态, 回放测试位置, 失败则 partner 需修。
> **不允许放宽验收**——预期行为从 ADR 0103 + operation log 直接推导, 不模糊化。
> 触发者: 后续 Phase 4 离线回放 + Phase 5 真实周期。

## REPLAY_CASE_F1 — validate_constraints 已知 7 个 key 全部 type / range check

**描述**: `partner.runtime.request_budget.validate_constraints` 必须拒收未知 key + 拒收类型错 + 拒收范围越界。

**预期行为 (硬契约)**:
- 7 个 known keys: `run_until_epoch, max_rounds, proposal_only, read_only_paths, evolution_cycle, evolution_apply, action_seconds`
- 未知 key → `ValueError('unknown execution constraint')`
- `evolution_cycle` / `evolution_apply` 非 bool → `ValueError('{key} must be boolean')`
- `action_seconds` 越界 (< 60 或 > 1800) → clamp 到 [60, 1800], 不抛
- `run_until_epoch` 非有限正数 → `ValueError('invalid observation deadline')`
- `max_rounds` 不在 1..50 → `ValueError('request round limit must be 1..50')`

**当前实现状态**: `partner/runtime/request_budget.py:6-30` 已 work. **回归保护** 缺 — 无 `benchmark/runtime/test_request_budget.py`.

**回放测试**: `benchmark/evolution/test_replay_F1_request_budget.py` (待写, Phase 2)

**失败判定**: 任何一条契约破 → case 失败.

## REPLAY_CASE_F2 — intent_synthesize route 必须是字符串枚举

**描述**: 02 第二次提交因 `route` 是数组被拒. 现在 synthesize 自动 retry 一次; 仍非法 → raise ValueError.

**预期行为 (硬契约)**:
- synthesize 收到 LLM 输出 `value.get('route')` 必须是 `'direct_answer'` 或 `'project_iteration'`
- 任何其他值 (包括 list / dict / None / 数字 / 字符串变种) → 触发一次 retry, 提示"违反 route 类型契约"
- retry 仍非法 → `raise ValueError('intent synthesize route remains invalid after one schema repair')`
- model_calls 应记录 1 或 2, **不允许无限 retry**

**当前实现状态**: `partner/events/interaction.py` 第 50-80 行的 `_intent` 函数已 work. 包含 `value.get('route') not in ('direct_answer', 'project_iteration')` retry 分支.

**回放测试**: `benchmark/evolution/test_replay_F2_synthesize_route_retry.py` (待写, Phase 2)
- case 1: route = `["project_iteration"]` (list) → 触发 retry, 第 2 次给 `'project_iteration'` → 通过, model_calls=2
- case 2: route = `'invalid_str'` (无引号枚举值) → 触发 retry, 第 2 次给 `'project_iteration'` → 通过
- case 3: route = `['foo','bar']` 第 2 次也错 → raise ValueError, model_calls=2

## REPLAY_CASE_F3 — assess_next 缺 next_event_candidates 时自动降级

**描述**: 02 + 03 首次 assess 短输出, `next_event_candidates` 字段空, 整轮被截断丢下游 delivery/evolve 链. 现在有 weight + continuation_kind + waiting 三道兜底.

**预期行为 (硬契约)**:
- `primary_route == 'continue_project'` 时, 如果 `verify.business_delta == False` AND `next_event_candidates` 空 AND `resume_event` 空:
  - 自动 `value['continuation_kind'] = 'remediation'`
  - 自动 `value['business_delta'] = False`
  - **自动改写 `primary_route = 'waiting'`**, reason 写"本轮未推进且没有具体修复动作，保留阻塞证据"
- `reflect.semantic_output.weight < 0.25` 时:
  - 记录 `value['weight_at_route'] = weight`
  - 自动改写 `primary_route = 'waiting'`
- `primary_route` 在 6 选 1 之外 (None / 错值) → `ok=False, status='failed', error='invalid_primary_route'`, **不**让 LLM 任意值透传到 selector downstream

**当前实现状态**: `partner/events/decision.py:assess_next` 第 18-40 行 (相对位置) 已 work. 三道兜底 + invalid 路径都齐.

**回放测试**: `benchmark/evolution/test_replay_F3_assess_next_guard.py` (待写, Phase 2)
- case 1: LLM 给 `route=continue_project, candidates=[]` 且 `verify.business_delta=False` → 返回 `primary_route=waiting, business_delta=False, continuation_kind=remediation`
- case 2: LLM 给 `route=continue_project` 且 `reflect.weight=0.1` → `primary_route=waiting, weight_at_route=0.1`
- case 3: LLM 给 `route='not_a_valid_route'` → `ok=False, error='invalid_primary_route'`

## REPLAY_CASE_F4 — message_critic fact_audit 复用同一 attempt 的 fact_audit 结果

**描述**: message_critic 三次重写循环里, 第一次做完 fact_audit 后, 第二/三次修订**不应该**重跑 LLM fact_audit (省 token + 避免 24 万字符超时). 但修订稿本身必须重审.

**预期行为 (硬契约)**:
- `attempt == start_attempt + cached_audit != None` → 直接复用, **不**调 LLM fact_audit
- 修改稿重审时 (`attempt != start_attempt` 或 `cached_audit == None`) → 重置 fact_audit = {} 重跑 LLM
- 每次修订后数字 / 模板标签检查 + 修改稿 message_critic 仍走完整审

**当前实现状态**: `partner/events/presentation.py:129-164` 已 work. 关键代码 `fact_audit = cached_audit if attempt == start_attempt and cached_audit is not None else {}`.

**回放测试**: `benchmark/evolution/test_replay_F4_message_critic_audit_cache.py` (待写, Phase 2)
- case 1: 同一 message 第一次审 unsupported_claims = 3 → 第二次重写完, `fact_audit.unsupported_claims` 应仍为 3 (cached) 但 message 长度重算
- case 2: 不同 attempt 复用 (attempt 0 vs 2) cached_audit 是 attempt 0 的结果

## REPLAY_CASE_F5 — sources() 拒绝绝对路径 + 空 readable 抛 ValueError

**描述**: 02 read_plan 返回 `~/partner/partner/...` 仓库内绝对路径, 旧 sources 静默丢后错误说"已读取". 现在 sources 强制 resolve + 归一 + 空 readable 抛.

**预期行为 (硬契约)**:
- 输入 `selected = [{'path': '~/partner/partner/foo/bar.py'}]`:
  - resolve 后必须 in `experiment.REPO` 否则 `continue` 跳过
  - 归一为相对路径 `partner/foo/bar.py`
  - 相对路径不以 `partner/` 开头或后缀非 `.py` → `continue` 跳过
  - 若 `selected` 非空但 `files` 仍空 → `raise ValueError('none of the requested source paths resolved to readable Partner Python files')`
- 合法输入 → 返回 `{files: {relative: {sha256, line_count, source}}, existing_tests: [...]}`

**当前实现状态**: `partner/events/autonomous_evolution.py:305-322` 已 work. resolve + 归一 + raise 都齐.

**回放测试**: `benchmark/evolution/test_replay_F5_sources_path_normalize.py` (待写, Phase 2)
- case 1: 绝对路径 `~/partner/partner/observe/precedents.py` → resolve 后 relative='partner/observe/precedents.py', 进 files dict
- case 2: 仓库外路径 `/tmp/foo.py` → continue 跳过
- case 3: 非 .py 后缀 (e.g. `partner/observe/precedents.txt`) → continue 跳过
- case 4: selected 非空但全部都被 skip → raise ValueError

## 范围

这 5 个 case 都是"已被 codex 在上次试点中修改过的 partner 真机制"——**只是没回放测试保护**。Phase 2 给每个加一个 `benchmark/test_replay_F<n>_*.py` 防回归。

下列未纳入 Phase 2 固定回放 (理由):
- B-5/B-7: prompt-only 改动, 写固定 case 容易过拟合到 LLM 行为
- B-8: MiniMax-M3 32k 截断需外部 adapter 层改, 不是 partner.py
- B-9: test_review 接受 mock 已在 `autoevolution.freeze` 阶段 prompt 禁, 是防御 prompt 链不是硬契约
- B-10: assess_next next_event_candidates 空已由 B-3 覆盖 (waiting 兜底)
