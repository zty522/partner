# tool_registry

- **kind**: `tool` / **provides**: `tools:registry@1`
- **入口**: `component.py:build(ctx) -> ToolRegistryComponent`
- **来源**: `partner/tools/{registry,builtin}.py`。

## API

| 方法 | 说明 |
| --- | --- |
| `list_tools()` | 内置工具描述（名称/描述/schema/副作用/审批） |
| `describe_tool(name)` | 单个工具的完整描述 |
| `health()` / `describe()` | 状态与能力描述 |

## 约束

- 只读：不执行工具、不绕过审批与 PathGuard。
- 工具执行仍走 `ToolPipeline`，组件只暴露契约。
