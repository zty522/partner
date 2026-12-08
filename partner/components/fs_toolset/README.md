# fs_toolset

组件协议 v1 的 `tool` 类真实样例：把 `partner.tools.builtin` 的内置工具包装成
一个**只读**文件工具集组件。它证明组件可以真正驱动能力缝
（`partner.fs.seam.WorkspaceFS` + `partner.shell.seam.NullShell`），而不是只返回
硬编码字符串。

## 用途

- `list_tools()`：列出被包装工具的 descriptor 名称、描述、副作用、是否需要审批，
  以及本组件是否允许执行。
- `execute(name, arguments)`：执行一次工具调用，只允许 `fs_read` / `fs_list`
  这两个 `side_effects="read"` 的工具。
- 写类 / 执行类 / 网络类工具（`fs_write`、`shell_exec`、`http_get`）**一律拒绝**，
  并在错误信息里说明「写入必须走正常的工具流水线与审批」。

## 接口

| 方法 | 返回 | 说明 |
| --- | --- | --- |
| `start()` | `{"status": "ready", ...}` | 标记就绪，不建立网络/子进程资源 |
| `stop()` | `None` | 标记停止（工具实例仍可读） |
| `health()` | `{"status": "ok", "started": bool, "tools": int, "calls": int, "denied": int}` | 状态探针 |
| `describe()` | `{"name", "version", "kind", "summary", "started", "workspace", "tool_names", "read_only_tools", "calls", "denied"}` | 组件自述 |
| `list_tools()` | `[{"name", "description", "side_effects", "requires_approval", "allowed"}]` | 工具清单 |
| `execute(name, arguments)` | `{"ok", "tool", "call_id", "text", "meta", "error"}` | 只读执行；拒绝时 `ok=False` 且 `meta.denied=True` |

## 示例

```python
from pathlib import Path
from partner.agent.component import ComponentContext, load_manifest, resolve_entrypoint

component_dir = Path("partner/components/fs_toolset")
manifest = load_manifest(component_dir / "manifest.json")
build = resolve_entrypoint(manifest, component_dir)
component = build(ComponentContext(workspace=Path("/tmp/demo")))
component.start()

print([row["name"] for row in component.list_tools()])   # fs_list/fs_read 排前
result = component.execute("fs_list", {"path": "."})
print(result["ok"], result["text"])                       # True, JSON 条目数组

denied = component.execute("fs_write", {"path": "x.txt", "content": "no"})
print(denied["ok"], denied["error"])                      # False, 含「只读」
```

## manifest 要点

- `kind=tool`，`provides={"tool": "fs_toolset@1"}`
- `requires={"fs": "^1", "shell": "^1"}`：只声明能力缝，不解析真实依赖
- `emits=["component/fs_toolset/executed"]`：每次 `execute()`（含拒绝）后发出
- `entrypoint="component.py:build"`，`docs="README.md"`

## 生命周期

| 阶段 | 行为 |
| --- | --- |
| `build(ctx)` | 用 `WorkspaceFS(ctx.workspace)` + `NullShell(ctx.workspace)` 构造内置工具 |
| `start()` | 仅置标记，返回 ready |
| 使用中 | `execute()` 同步调用工具的 `run(call)` |
| `stop()` | 仅置标记，可再次 `start()` |

## 失败模式

- 工具名未知：`ok=False`，`error` 列出可用工具名。
- 非只读工具：`ok=False`，`error` 含「只读」与工具名，**不会**真正写入。
- 参数不合法：`validate_arguments` 的错误被拼进 `error`，`meta.denied=True`。
- 工作区外路径：由 `WorkspaceFS` 抛 `FsError`，被包装为结构化拒绝，不泄露堆栈。

## 限制

- 只读：故意不提供写能力，写操作必须经正常工具流水线审批。
- 不启动子进程：`NullShell` 的 `run` 恒抛 `ERR_SHELL_DENIED`。
- 不发网络请求：`http_get` 被归类为拒绝工具，不会被调用。

## 相关契约

- `partner/agent/component.py`（manifest / context / entrypoint）
- `partner/fs/seam.py`、`partner/shell/seam.py`（能力缝）
- `partner/tools/builtin.py`、`partner/tools/pipeline.py`（工具与调用）
- `partner/spec/schemas/component.schema.json`（manifest 校验）
