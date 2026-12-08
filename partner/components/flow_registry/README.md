# flow_registry

- **kind**: `flow` / **provides**: `flows:registry@1`
- **入口**: `component.py:build(ctx) -> FlowRegistryComponent`
- **来源**: `partner/event_flows/registry.py`。

## API

| 方法 | 说明 |
| --- | --- |
| `list_flows()` | 全部 flow：名称、版本、节点数、描述、注册表版本 |
| `describe_flow(name)` | 单个 flow 的节点与依赖 |
| `health()` / `describe()` | 状态与能力描述 |

## 约束

- 只读：不注册新 flow、不执行 flow。
- flow 定义本身仍由 `partner/event_flows` 拥有；本组件只是注册表视图。
