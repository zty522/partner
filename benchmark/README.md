# benchmark/ — RSI 的可复现评测与门禁

benchmark 服务自进化（RSI），不是产品功能演示：

- **候选门禁**：晋升/生产应用前必须跑对应任务集，产出 receipt；
- **真实 outcome**：生产应用后跑任务集，把 scorecard 写回 apply 回执；
- **回归保护**：固定 fixture、确定性 probe、baseline 由人工审阅，env 不能覆盖阈值；
- **可发布**：任务输入是合成/审阅过的 fixture，不含用户对话、私有仓库或凭据。

## 结构

```
tasks/{tool_use,deep_research,code_patch,evolution,active_learning,domain}/
runners/run_task.py     # 单任务 → receipt JSON
runners/run_suite.py    # 套件 → report.json/html（--fast 进 CI）
rsi/scorecard.py        # 通过率/提升/回归/时延/成本
rsi/gates.py            # 门禁阈值：整体 pass_rate/时延 + 每个 domain 的 pass_rate
rsi/baselines.json      # 人工审阅基线
support/{schemas,fixtures}
local/                  # gitignored：大录制/真实运行/私有数据
```

## 运行

```bash
python benchmark/runners/run_suite.py --fast --out benchmark/.report
python benchmark/runners/run_task.py --task benchmark/tasks/tool_use/basic_tool --out /tmp/bench
```

## 任务集（G13：12 个 fast 任务，6 个 domain）

| domain | 任务 | 验证点 |
|---|---|---|
| tool_use | `basic_tool` / `approval_gate` | 工具调用回执；审批 provider fail-closed/read-only |
| deep_research | `citation_probe` / `synthesis_gate` | 引用要求；claims 强弱证据/引用门禁/模板剥离 |
| code_patch | `closing_summary` / `exact_patch` | 收尾总结；exact unified diff 唯一上下文 + allowlist |
| evolution | `scorecard_probe` / `benchmark_gate` | scorecard 数学；整体/domain 门禁判定 |
| active_learning | `license_probe` / `adoption_contract` / `external_learning` | 许可门禁；执行契约；外部学习证据/候选不写生产 |
| domain | `outcome_gate` | 下游 outcome 产物 + business delta |

门禁规则（`rsi/gates.evaluate_report`）：整体 pass_rate ≥ baseline、总时延 ≤ baseline，
且 `baselines.fast_suite.domains` 声明的每个 domain 都必须存在并达到阈值（缺任务=回归）。
`scorecard.summarize` 输出 `domains` 分域通过率/分数/回归；promotion decision 可用
`partner.evolution.benchmark_gate.apply_gate` 把 benchmark scorecard 作为晋升证据。

规则见 `AGENTS.md`。
