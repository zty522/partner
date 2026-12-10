# benchmark/ — RSI 的可复现评测与门禁

benchmark 服务自进化（RSI），不是产品功能演示：

- **候选门禁**：晋升/生产应用前必须跑对应任务集，产出 receipt；
- **真实 outcome**：生产应用后跑任务集，把 scorecard 写回 apply 回执；
- **回归保护**：固定 fixture、确定性 probe、baseline 由人工审阅，env 不能覆盖阈值；
- **可发布**：任务输入是合成/审阅过的 fixture，不含用户对话、私有仓库或凭据。

## 结构

```
tasks/{tool_use,deep_research,code_patch,evolution,active_learning}/
runners/run_task.py     # 单任务 → receipt JSON
runners/run_suite.py    # 套件 → report.json/html（--fast 进 CI）
rsi/scorecard.py        # 通过率/提升/回归/时延/成本
rsi/gates.py            # 门禁阈值（promotion/daemon 调用）
rsi/baselines.json      # 人工审阅基线
support/{schemas,fixtures}
local/                  # gitignored：大录制/真实运行/私有数据
```

## 运行

```bash
python benchmark/runners/run_suite.py --fast --out benchmark/.report
python benchmark/runners/run_task.py --task benchmark/tasks/tool_use/basic_tool --out /tmp/bench
```

规则见 `AGENTS.md`。任务集在 G9 扩展；G1 先保证 runner/schema/CI 骨架可跑通。
