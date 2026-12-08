# memory_store

- **kind**: `capability` / **provides**: `memory:event-memory@1`
- **入口**: `component.py:build(ctx) -> MemoryStoreComponent`
- **来源**: `partner/memory/event_memory.py`（`EventMemory`、`MemoryProjector`）。

## 用途

把「按项目/查询召回记忆、追加语义笔记、回写记忆使用效果」做成可发现的能力组件。
组件不持有全局状态：`EventMemory` 在第一次使用时按 `ctx.workspace` 懒创建。

## API

| 方法 | 说明 |
| --- | --- |
| `recall(project_id="", query="", limit=8)` | 返回 `{notes, count}` |
| `append_semantic(kind, record)` | 追加一条语义笔记，返回 `{memory_id}` |
| `record_usage(event_id, flow_id, memory_ids, effect, status="referenced")` | 回写记忆是否被实际使用 |
| `health()` / `describe()` | 状态与能力描述 |

## 约束

- 只通过 `EventMemory` 的公开方法访问存储，不直接读写 JSONL。
- 召回失败向上抛，不返回伪造的空结果。
