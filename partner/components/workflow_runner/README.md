# workflow_runner

数据驱动 workflow 的**可发现契约**组件（kind=flow）。

- 提供：`workflow:runner@1`
- 读取：`<workspace>/workflows/*.json`（schema 见 `partner/spec/schemas/workflow.schema.json`）
- 支持的步骤：`agent_turn` / `subagent` / `eval`
- 执行：inline 由 `WorkflowRunner` 同步执行；`dispatch=scheduler` 落任务图后由 worker 逐节点派发。
- 本组件只列出/描述编排，不执行流程；这样自进化可以先读取编排结构再决定修改。
