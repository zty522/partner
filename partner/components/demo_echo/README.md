# demo_echo

组件协议 v1 的示例组件，类型 `kind=tool`。它的唯一作用是演示一个组件目录
最少需要哪些文件、manifest 怎么写、工厂函数怎么被注册表加载，以及工具调用
长什么样。生产工具不要复用这个名字。

## 用途

把调用方传入的 `text` 原样返回。没有网络、文件、模型调用，因此适合作为
冒烟测试与自进化生成组件的模板。

## 输入

```json
{
  "type": "object",
  "additionalProperties": false,
  "properties": {"text": {"type": "string"}},
  "required": ["text"]
}
```

## 输出

```json
{
  "type": "object",
  "properties": {"text": {"type": "string"}},
  "required": ["text"]
}
```

## 示例

```python
from pathlib import Path

from partner.agent.component import ComponentContext, load_manifest, resolve_entrypoint

component_dir = Path("partner/components/demo_echo")
manifest = load_manifest(component_dir / "manifest.json")
factory = resolve_entrypoint(manifest, component_dir)

component = factory(ComponentContext(workspace=Path(".")))
component.start()
result = component.execute({"text": "你好，组件"})
assert result == {"text": "你好，组件"}
component.stop()
```

或者通过注册表：

```python
from partner.agent.registry import ComponentRegistry

registry = ComponentRegistry(workspace=Path("."))
registry.discover()          # 扫描 partner/components/*/manifest.json
registry.start_all()         # 失败组件只标记 failed，不影响其他组件
print(registry.describe("demo_echo")["docs_text"][:200])
registry.stop_all()
```

## 生命周期

| 方法 | 说明 |
|---|---|
| `start()` | 标记已启动，返回 `{"status": "ready"}` |
| `stop()` | 标记停止，幂等 |
| `health()` | `{"status": "ok"\|"stopped", "started": bool, "calls": int}` |
| `describe()` | 组件自描述（JSON 可序列化） |
| `execute(arguments)` | 回显 `arguments["text"]` |

## 失败模式

- `arguments` 不是对象 → `ValueError("arguments must be an object ...")`
- 缺 `text` → `ValueError("missing required field: text")`
- `text` 不是字符串 → `ValueError("field 'text' must be a string")`

## 相关契约

- `docs/spec/component_protocol.md`
- `partner/spec/schemas/component.schema.json`
- `tests/test_component_protocol.py`
