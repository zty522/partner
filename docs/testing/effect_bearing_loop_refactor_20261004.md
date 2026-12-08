# 效果型自主闭环改造验证（2026-10-04）

## 本轮修复的可复现根因

- 分子 benchmark runner 把 `PARTNER_BENCHMARK_TASK_ID=three_hour_v4_02_target_kmer32` 当作特征名，baseline/candidate 因未知特征共同失败。现在 task ID 只用于溯源，`PARTNER_DECLARED_FEATURE` 独立决定候选特征，并在同一解释器、目录和环境中支持 `--validate-only`。
- 项目轮蓝图以前只是产物，固定 Flow 仍照常全跑。现在 critic 输出会物化成实际执行子图，planned/actual 哈希可复算。
- 主动学习以前所有内容都落入相同 readiness fixture。现在不同机制使用不同 evaluator；没有 evaluator 时 abstain。
- 自进化目标门以前错误要求测试路径与源码路径相同。现在验证测试是否导入模块或引用源码符号。
- 新 meta Event 使用了未注册的 `decision` series，完整 catalog 检查发现后改为 `planning`。

## 自动检查

- 新增效果合同测试：10 passed。
- 项目周期、自进化、主动学习、索引、通知聚焦组合：81 passed。
- 全仓首轮：1561 passed、4 skipped、3 failed，耗时 1738 秒。
- 修复三项失败后相关集合：60 passed。
- `git diff --check`：通过。

全仓首轮三项失败分别为重试次数旧断言、Flow 版本旧断言、meta series 真缺陷。修复只涉及对应机制并已由相关测试覆盖；没有再次耗费约 29 分钟重复整个全仓套件。

## 真实数据预检

命令在真实 `~/partner_workspace/benchmark_data/davis_pairs.csv` 上，以 candidate、`target_kmer32` 和长任务标签运行 validate-only。结果：`valid=true`，读取 30,056 行，声明特征保持 `target_kmer32`，任务标签单独保存。

## 仍需真实运行回答的问题

下一次三小时五实例运行需要证明：项目轮产生不同动作签名和新增实证；主动学习来源改变后续动作并得到内容相关 matched comparison；自进化能从本轮日志发现未预编码缺陷并完成因果定位、红测、候选、隔离比较和晋升/拒绝；最终 QQ、Web、PDF 使用同一 FinalRunState。未得到这些运行证据前，状态是“实现并通过静态/受控验证”，不是“长期效果已通过”。
