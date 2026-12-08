# knowledge_search

- **kind**: `capability` / **provides**: `knowledge:search@1`
- **入口**: `component.py:build(ctx) -> KnowledgeSearchComponent`
- **来源**: `partner/knowledge/searcher.py`。

## 用途

把「检索 / 格式化 / 生成检索式」三步能力登记到组件注册表，自进化可以
`describe()` 发现它，再用 `registry.get("knowledge_search")` 调用。

## API

| 方法 | 说明 |
| --- | --- |
| `search(topic, max_results=5, allow_dialog_context=True)` | 返回 `{results, count}` |
| `format_results(results, max_items=10)` | 把结果格式化成 markdown 文本 |
| `suggest_queries(topic)` | 返回 `{queries, count}` |
| `health()` / `describe()` | 状态与能力描述 |

## 约束

- 组件不改变检索策略、不缓存结果；`search` 可能触发外部检索，测试不直接调用。
- 检索失败向上抛。
