# chat_responder

组件协议 v1 的 `llm` 类真实样例：通过 `partner.llm.seam.build_provider` 构造
真实的 OpenAI 兼容 provider，并把「配置 → 脱敏自述 → 单次对话」暴露成组件能力。
它证明组件真的能调用模型能力，而不是返回占位文本。

## 用途

- `describe()`：返回 provider / model / 脱敏 base_url（只留 `host:port`），
  以及是否已配置、调用次数、构造失败原因（只含异常类型名）。**绝不返回 api_key**。
- `async respond(prompt, max_tokens=512)`：向模型发一次 `user` 消息，返回
  `{text, model, provider, elapsed_ms}`。

## 接口

| 方法 | 返回 | 说明 |
| --- | --- | --- |
| `start()` | `{"status": "ready", ...}` | 标记就绪（不建连接） |
| `stop()` | `None` | 标记停止 |
| `health()` | `{"status", "started", "configured", "calls", "error"}` | 状态探针 |
| `describe()` | `{"name", "version", "kind", "summary", "started", "calls", "configured", "provider", "model", "base_url", "error"}` | 脱敏自述 |
| `async respond(prompt, max_tokens=512)` | `{"text", "model", "provider", "elapsed_ms"}` | 单次对话 |

## 示例

```python
import asyncio
from pathlib import Path
from partner.agent.component import ComponentContext, load_manifest, resolve_entrypoint

component_dir = Path("partner/components/chat_responder")
build = resolve_entrypoint(load_manifest(component_dir / "manifest.json"), component_dir)
component = build(ComponentContext(workspace=Path("/tmp/demo")))
component.start()

print(component.describe()["base_url"])        # 例如 "api.example.com:443"
result = asyncio.run(component.respond("你好", max_tokens=64))
print(result["text"], result["model"], result["elapsed_ms"])
```

测试不需要真实网络：`monkeypatch.setattr(partner.llm.seam, "build_provider", ...)`
注入 fake provider 即可（组件在调用时读取该模块属性）。

## manifest 要点

- `kind=llm`，`provides={"llm": "chat_responder@1"}`
- `requires={"llm": "^1"}`：声明依赖 LLM 能力
- `emits=["component/chat_responder/responded"]`：每次成功应答后发出
- `entrypoint="component.py:build"`，`docs="README.md"`

## 生命周期

| 阶段 | 行为 |
| --- | --- |
| `build(ctx)` | 只保存 workspace/settings，不读配置、不建 provider |
| 首次 `describe()` / `respond()` | 懒调用 `build_provider(str(workspace), settings["llm_provider"])` |
| `start()` / `stop()` | 仅置标记；不关闭 provider 连接 |

## 失败模式

- workspace 没有可用配置：`build_provider` 抛 `LLMError(ERR_LLM_CONFIG)`；
  `describe()` 返回 `configured=False`，`error` 只有「provider 构造失败（LLMError）」，
  不含任何密钥或 URL；`respond()` 抛 `ERR_LLM_CONFIG`。
- provider 请求失败：异常原样上抛（不吞错、不伪造成功）。
- 空 prompt：`ValueError`。

## 脱敏约定

- `base_url`：只输出 `host[:port]`，丢弃 scheme、path、query、userinfo。
- 任何异常 message 都不写入组件状态或返回值，只记录异常类型名。
- `describe()` 结果可安全打印/入库，不含 token、cookie、key。

## 限制

- 不实现流式输出、工具调用、多轮记忆；一次 `respond` 就是一次请求。
- 不在 `start()` 时预热/验证网络，避免组件加载触发外部副作用。
- 组件不拥有独立配置来源，只跟随 workspace 的 LLM 配置。

## 相关契约

- `partner/llm/seam.py`（`build_provider` / `LLMResponse` / `LLMError`）
- `partner/agent/component.py`（manifest / context / entrypoint）
- `partner/spec/schemas/component.schema.json`
