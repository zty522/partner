# llm_provider

- **kind**: `llm` / **provides**: `llm:openai-compat@1`
- **入口**: `component.py:build(ctx) -> LLMProviderComponent`
- **来源**: `partner/llm/seam.py`（OpenAI 兼容 seam），配置解析复用 `partner.adapters.direct_api._resolve_api_json`。

## 为什么有这个组件

kernel 只依赖能力协议，不依赖具体 provider。`llm_provider` 是「模型调用」这一能力
在组件注册表里的可发现实现：自进化可以 `describe()` 读到它的 `provides`/`api`，
在测试或换后端时用 `registry.get("llm_provider")` 替换。

## API

| 方法 | 说明 |
| --- | --- |
| `configure(workspace="", provider="", model="")` | 读取 `<workspace>/config/api.json`（或 `~/.partner_workspace` 指针），返回 `{name, model}`；不返回任何密钥 |
| `chat(messages, tools=None, model="", max_tokens=2048, temperature=0.0)` | 执行一次对话，返回 `{content, model, provider, tool_calls, usage, elapsed_ms}` |
| `describe()` | 名称/版本/kind/provides/API 列表 |
| `health()` | `{status, configured, provider, model}`，不含密钥 |

## 约束

- 不在日志、异常、describe 中输出 `api_key`。
- 组件只通过 `ctx.workspace` 取工作区；不 import 其它组件实现。
- 真实网络调用由调用方决定（测试只验证 `configure`/`health`，不打外网）。
