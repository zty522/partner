# benchmark AGENTS

本目录是公开、可复现的 RSI 评测资产。

## 规则

- 按**被测能力路径**组织（tool_use/deep_research/code_patch/evolution/active_learning），一个目录一组任务；
- 每个任务必须有 `task.json`（id/kind/entry/fast/timeout/description）与确定性 `probe.py`；
- probe 只能读本任务 `fixtures/` 与 partner 的纯函数/确定性接口；**禁止网络、真实 LLM、录制会话、用户数据**；
- 输出必须可 JSON 序列化；同一输入重复运行结果一致（除耗时字段）；
- 阈值/baseline 由人工审阅（`rsi/baselines.json`），环境变量不得覆盖；
- CI 只跑 `--fast`（无网络、总时长受控）；完整运行生成 report artifact；
- 外部学习素材只进 `local/external/`（gitignored），永不提交。

## 新增任务

1. `tasks/<path>/task.json`；2. `probe.py:run(fixtures_dir) -> {ok, score, details}`；
3. fixtures 固定且审阅；4. 本地 `run_suite --fast` 通过；5. 在 README 说明它保护什么行为。
