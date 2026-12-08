# Partner Benchmarks

这里同时保存可执行 benchmark、人工预期效果基线和历史验收材料。Partner 的特色 benchmark 不只评价最终分数，还评价一条消息经过 Event/Flow 后是否形成真实、可追溯、可交付的闭环。

## 目录

- `expected_runs/v1`：最初的完整运行外观基线。
- `expected_runs/v2`：研究内容优先、动态迭代和双渠道交付基线。
- `expected_runs/v3`：三条真实链（项目迭代、自进化、主动学习）的因果与实质进展基线。
- `reference_docs`：benchmark 架构、标注协议、数据卡和历史结果。
- `commitment_loop`、`core_v1`、`event_runtime`、`partner_loop_bench`、`real_tasks`：现有可执行套件。

Expected Run 是 benchmark 的“行为规格层”：它声明应该出现哪些 Event、证据、消息、报告和终态。机器指标、确定性检查与独立 LLM/Jev 评价只能在这份冻结规格内评分，不能在看到结果后修改标准。
