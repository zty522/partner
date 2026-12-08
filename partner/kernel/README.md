# partner.kernel

Kernel 层（L0）的公共契约。目标：**kernel 不 import 任何具体能力包或产品包**，
上层通过 `KernelContext` 注入实现。

## 文件

| 文件 | 作用 |
|---|---|
| `interfaces.py` | 能力协议（LLMProvider / ToolInvoker / ToolRegistryLike / SessionLogLike / EventCatalogLike / FlowRegistryLike / JobRepositoryLike）与值类型（ToolCall / LLMResponse） |
| `context.py` | `KernelContext`：线程安全的服务注册表（register/get/require/describe/snapshot） |
| `errors.py` | 错误分类：KernelError / MissingServiceError / DuplicateServiceError / LLMError / ToolError / ApprovalDenied |

**依赖规则**：本包只允许标准库。`python scripts/check_architecture.py` 会拦截
kernel 层对上层包的 import。

## 用法

```python
from partner.kernel import KernelContext, LLMProvider, ToolInvoker

ctx = KernelContext(settings={"profile": "local"})
ctx.register("llm", provider, version="1")
ctx.register("tools", pipeline, version="1")

loop = AgentLoop(ctx.require("llm"), ctx.require("tools"), session_log)
```

能力实现侧只需满足协议（结构化类型），不需要继承任何基类；错误类型从
`partner.kernel.errors` 继承，kernel 调用方即可统一捕获。

## 与自进化的关系

`KernelContext.describe()` / `snapshot()` 输出机器可读的服务清单（名字、版本、实现类），
自进化据此发现"系统里有哪些可替换能力"，再对照
`docs/spec/component_protocol.md` 生成新组件。
