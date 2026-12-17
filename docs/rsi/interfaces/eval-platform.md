---
id: rsi_interface_eval_platform
title: 评测底座（版本化测试集 · 确定性 runner · 回放 · 对比/回归 · CI gate）
tier: L1
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, interface, evaluation, benchmark, replay, regression, gate, evidence-gate-adapter]
schema_ref: ""
max_chars: 9000
---

# 评测底座（`partner/eval_platform/`）

把“Agent 行为是否回归”变成可版本化、可复现、可门禁的工程资产；**确定性检查/回放/统计优先**，LLM judge 只是默认关闭的可选补充。
证据门适配器槽位（`eval_platform/gate_adapter.py`）在本版**空置**：不接外部证据门包或路径、不内联 verdict/audit 规则，也不替代本评测体系。

## 模型

- **Suite（版本化）**：`suite_id` + `version` + 配置；`checks` 为确定性检查（`equals`/`contains`/`regex`/`threshold`/`in_set`/`replay_match` 等）；内置 suites：
  - `agent_contract` v1（6 checks）/ v2（7 checks，新增 workspace-write 工具策略检查）
  - `data_safety` v1（4 checks）
  - 覆盖：工具使用策略、子 Agent 生命周期/审批、数据质量/脱敏/lineage/backup、安全策略；fixtures 在 `eval_platform/fixtures/`。
  - workspace 自定义 suite：`<workspace>/state/eval/suites/<suite_id>/v<N>.json`（与内置分离）。
- **Run**：`run_id`、suite/version、seed/config、逐 check `status/passed/expected/actual/evidence`、trace（fixture 输入/输出摘要）、`pass_rate`、`duration_ms`、`cost_usd`（确定性测试为 0）、`model_calls`、`verdict`、`run_ok`；结果持久化在 `<workspace>/state/eval/`。
- **Replay**：按 run 的 suite/version/fixture 重放，比较 `checks_digest`/逐 check 结果（确定性；LLM judge 关闭）。
- **Compare**：`base_run_id` 与 `candidate_run_id` → `verdict`（`improved`/`regression`/`same`/`incomparable`）、逐 check 变化、`regressions`/`improvements`、`added/removed`；回归时退出/门禁失败。
- **Gate**：`gate(run_id, base_run_id, thresholds)` → `decision.verdict=pass|fail|inconclusive` + `reasons`（`run_ok`/`min_pass_rate`/`max_failures`/`required_checks`/`max_regressions` 等）；`run_and_gate` 一步完成；`evidence` 持久化 JSON/MD（含证据门适配器边界信息：`gate_adapter`、`rules_inlined=false`、`available=false`、`reason`）。
- **LLM judge**：`judge.py` 可注入 seam，默认 disabled；不计入确定性 gate 结论。

## CLI（`python -m partner.eval_platform -w <ws> ...`）

`list | runs [--suite] [--limit] | register <suite.json> | run <suite_id> [--version] [--seed] [--gate] [--run-id] | replay <run_id> | compare <base_run_id> <candidate_run_id> | report <run_id> [--markdown] | gate <run_id> [--base-run-id]`
退出码：run `--gate` 0 pass / 1 fail / 2 error；compare 0 非回归 / 1 回归 / 2 不可比。

## HTTP API（`partner/web/eval_api.py`，已由 app.py 注册；Web session + CSRF）

`GET /api/eval/suites`、`GET /api/eval/suites/<suite_id>`、`POST /api/eval/suites`、`GET /api/eval/runs`、`POST /api/eval/runs`、`GET /api/eval/runs/<run_id>`、`GET /api/eval/runs/<run_id>/report`、`POST /api/eval/runs/<run_id>/replay`、`POST /api/eval/replay`、`POST /api/eval/compare`、`POST /api/eval/gate`、`POST /api/eval/run-and-gate`、`GET /api/eval/evidence[/<id>]`。
UI：侧边栏「底座」→ 评测（suite 列表、运行并门禁、最近 runs/verdict）。

## 真实样例与测试

- `tests/test_eval_platform.py`、`tests/test_eval_platform_api.py`、`tests/test_evidence_gate_adapter.py`；`agent_contract` v1 6/6、v2 7/7、`data_safety` v1 4/4；v1 replay `checks_digest` 匹配；v1→v2 `improved` 0 回归；v2 gate pass（exit 0）；回归探针 v2 失败 → `regression`、gate fail（exit 1，reasons 全列）；证据门适配器边界：本版空槽 `available=false`、verdict 为 `inconclusive`，不改变确定性 gate 结论。
- 样例：`docs-local/evidence/20261217-desktop-harness/data-eval/samples/eval/`（runs/traces/reports/replay/evidence）。
- 证据门边界：`eval_platform/gate_adapter.py` 记录空槽边界（`adapter=""`、`available=false`、中文 `reason`），不导入 `partner.evolution`、不读外部路径；`partner/evolution/evidence_gate_adapter.py` 同样不接外部包，`evaluate_verdict()` 返回 `inconclusive`。

## 边界与 gap

- 当前内置 suites 是**fixture 级确定性契约**（不做真实 runtime 执行/多 seed 统计/长稳）；LLM judge 默认关闭且非确定性。
- 未接管旧 `partner/eval`/`partner/benchmark` 全部历史产物；CI gate 目前是显式命令/API，未默认阻断主 CI 每个任务（可按需接入 `scripts/ci.sh`）。
- 失败/回归的自动 issue/告警、跨机器结果汇总暂未实现。
