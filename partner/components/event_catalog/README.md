# event_catalog

- **kind**: `capability` / **provides**: `events:catalog@1`
- **入口**: `component.py:build(ctx) -> EventCatalogComponent`
- **来源**: `partner/event_fabric/catalog.py`。

## API

| 方法 | 说明 |
| --- | --- |
| `version()` | catalog 版本与事件数量 |
| `list_events()` | 全部事件名 |
| `describe_event(name)` | 单个事件的公开定义（schema 等） |
| `health()` / `describe()` | 状态与能力描述 |

## 约束

- 只读：不注册事件、不修改 catalog。
