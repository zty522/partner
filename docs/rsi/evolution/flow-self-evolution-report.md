---
id: rsi_evolution_flow_self_evolution_report
title: 自进化改进 Event Flow：闭环验收报告
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, flow, canary, quality, report]
schema_ref: ""
max_chars: 16000
---

# 自进化改进 Event Flow：闭环验收报告

## 结论

质量优先的 flow 自进化闭环已打通，并用真实行为证据完成过一次应用、一次稳健拒绝：

1. **已应用**：`research_brief` v1.1.0（删除 `critic`，`send` 直连 `compose`）。
   canary（papers + held-out missing，2 attempts）baseline 162.55s → candidate
   107.82s（33.7% 提速），全部质量检查通过；应用 commit 与 apply receipt 见
   `state/evolution/applied/`，flow check + benchmark fast 通过。
2. **已稳健拒绝**：模型生成的多节点候选（例如 `execute.continue_on_failure=false`、
   新增 `post_execute_inspect` 质量门）经多候选 canary 搜索被拒绝/搁置：
   - 快但质量分 0.667 < baseline 1.0 → rejected，不具备选择资格；
   - 质量 1.0 但更慢（79.7s vs ~68s）→ inconclusive，不应用。
3. **lab e2e 拒绝**：隔离 lab 中 `research_brief@1.2.0`（remove inspect）的
   isolate 自动 canary 判定 rejected（baseline 42.79s vs candidate 62.10s），
   compare/decision 携带 canary 证据并拒绝，未应用。证据：
   `state/evolution/lab_e2e/lab_20261211-125633/`。

## 能力清单（对应任务图）

| 任务 | 落地 | 关键证据/测试 |
|---|---|---|
| 质量优先 rubric | canary `expect.quality`：完整性/证据链接/禁止模拟/必需段落；质量分回退即使更快也 rejected | `tests/test_flow_candidate.py`、`docs/rsi/evolution/flow-canary.md` |
| 语义路由 | 入口决策同一次模型调用输出 flow 建议；规则只做先验与护栏；worker 在节点执行前安全切换 flow | `tests/test_entry_decision.py`、`docs/rsi/interfaces/semantic-routing.md` |
| 场景扩充 | papers/missing/conflict/user_need + quick listing/config/quality | `benchmark/flow_canary/scenarios/` |
| 模型多节点候选 | `flow_designer.py`：模型在 schema/operation 约束下生成增删节点/依赖/参数候选 | `tests/test_flow_designer.py` |
| 多候选搜索 | `flow_search.py`：质量优先排序、共享 baseline、失败重试、预算上限 | `tests/test_flow_search.py` |
| flow+handler 复合 | `flow_code.py`：代码补丁与 flow 一起在隔离 worktree canary；冻结层检查 | `tests/test_flow_code.py` |
| quick_action 证据化 | 多场景 A/B：quick 63.74s vs project 211.46s，质量不降 → 保留；flow 缺失时 fallback | `state/evolution/canary/ab_...`、`tests/test_quick_routing_guard.py` |
| lab 自动 canary e2e | isolate 自动 canary → compare → decision，canary 进入 promotion criteria | `state/evolution/lab_e2e/`、`tests/test_flow_candidate.py` |
| 防 reward-hacking | freeze boundary 修复并冻结 canary 评测器/场景；negative knowledge；搜索预算；稳定性指标 | `partner/governance/freeze_boundary.yaml`、`tests/test_flow_search.py` |

## 复现命令（本地）

```bash
# canary（候选 flow JSON + workspace/config）
python tools/flow_canary.py --candidate candidate.json \
  --workspace ~/partner_workspace --config-source ~/partner_workspace

# 模型生成多候选 + 搜索（可选 --apply）
python tools/flow_search_once.py --flow research_brief \
  --design-count 2 --scenarios research_brief_papers --attempts 2

# quick_action 多场景 A/B
python - <<'PY'
from partner.boot.composer import install; install(force=True)
from partner.evolution.flow_canary import evaluate_flow_ab
r = evaluate_flow_ab('repo', 'quick_action_listing',
    flow_a='quick_action', flow_b='project_iteration',
    scenario_ids=['quick_action_listing','quick_action_quality'],
    workspace_root='~/partner_workspace', config_source='~/partner_workspace')
print(r['recommendation'], r['a_seconds'], r['b_seconds'])
PY

# 全量验证
bash scripts/ci.sh
```

## 剩余风险

1. **模型波动**：单次 canary 仍受端点延迟影响；用多 attempt/重试/median 指标缓解，
   但尚未以统计置信区间作为晋升硬条件。
2. **场景覆盖**：目前覆盖 research_brief 与 quick_action；其他 flow 尚未有场景，
   不能安全自进化；held-out 仍有限。
3. **已应用改动的质量风险**：research_brief v1.1.0 删除 critic，held-out 只覆盖
   缺证据诚实失败；如出现质量问题，应增加对抗场景并回滚（apply receipt 含回滚路径）。
4. **知识驱动仍偏弱**：benchmark/usage/knowledge 已作为提案证据，但节点选择主要仍由
   run-log 延迟主导。
5. **lab e2e 成本**：隔离 canary 需要更长事件超时（lab 进程设置
   `PARTNER_OLLAMA_DEEP_TIMEOUT_SEC=900`）；canary 不进 GitHub CI，属于本地/定时门禁。
6. **发布**：所有提交仍在本地，未 push；发布前需运行 `scripts/security/prepush_check.sh`
   并决定 tag。

## 验证

- 全量 CI：666 passed；前端 7；benchmark fast 12/12；docs 37；architecture OK；
- 版本 1.3.22；提交序列见 `git log`；`prepush_check` OK；未 push。
