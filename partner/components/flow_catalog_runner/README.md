# flow_catalog_runner

组件协议 v1 的 `flow` 类真实样例：把 `partner.event_flows.registry` 里真实的
Event Flow 定义暴露成组件能力。它证明组件可以读取运行时目录数据并做有意义的
规划，同时证明组件**不能**绕过正常路径直接执行 flow。

## 用途

- `list_flows()`：列出全部 flow 的 name / version / description / 节点数 /
  入口节点。
- `describe_flow(name)`：返回节点列表（含 `event_type`、`depends_on`、
  `when_route`、`branch_id`），以及入口节点、终止节点、路由、条件节点。
- `run_flow(name, dry_run=True)`：按依赖关系生成**干跑执行计划**：入口节点、
  拓扑节点序列、预计事件数。
- `run_flow(name, dry_run=False)`：**明确拒绝**。真实执行必须走正常的
  `/api/turn` 工作路径（web 入口 → Job → shared_worker），由运行时管理状态与
  receipts；组件不得拥有自己的执行捷径。

## 接口

| 方法 | 返回 | 说明 |
| --- | --- | --- |
| `start()` | `{"status": "ready", ...}` | 标记就绪，不加载 flow |
| `stop()` | `None` | 标记停止 |
| `health()` | `{"status", "started", "loaded", "flows", "plans"}` | 状态探针 |
| `describe()` | `{"name", "version", "kind", "summary", "started", "loaded", "flow_count", "plans", "dry_run_only"}` | 组件自述 |
| `list_flows()` | `[{"name", "version", "description", "node_count", "entry_nodes"}]` | 目录清单 |
| `describe_flow(name)` | `{"ok", "name", "version", "description", "node_count", "nodes", "entry_nodes", "terminal_nodes", "routes", "conditional_nodes", "branches"}` | 单个 flow 详情 |
| `run_flow(name, dry_run=True)` | `{"ok", "dry_run", "name", "version", "description", "entry_nodes", "node_sequence", "node_count", "estimated_events"}` | 干跑计划 |
| `run_flow(name, dry_run=False)` | `{"ok": False, "dry_run": False, "rejected": True, "reason": "..."}` | 拒绝真跑 |

## 示例

```python
from pathlib import Path
from partner.agent.component import ComponentContext, load_manifest, resolve_entrypoint

component_dir = Path("partner/components/flow_catalog_runner")
build = resolve_entrypoint(load_manifest(component_dir / "manifest.json"), component_dir)
component = build(ComponentContext(workspace=Path("/tmp/demo")))
component.start()

names = [row["name"] for row in component.list_flows()]
assert "project_iteration" in names and "self_improvement_cycle" in names

plan = component.run_flow("project_iteration", dry_run=True)
print(plan["entry_nodes"], plan["estimated_events"])   # ['understand'], 29

refused = component.run_flow("project_iteration", dry_run=False)
print(refused["ok"], refused["reason"])                # False, 含 /api/turn
```

## manifest 要点

- `kind=flow`，`provides={"flow": "flow_catalog_runner@1"}`
- `requires={"flow": "^1"}`：声明依赖的是 flow 能力目录
- `emits=["component/flow_catalog_runner/planned"]`：生成计划时发出
- `entrypoint="component.py:build"`，`docs="README.md"`

## 生命周期

| 阶段 | 行为 |
| --- | --- |
| `build(ctx)` | 只保存 workspace，不加载 flow |
| 首次 `list/describe/run` | `build_flow_registry(str(workspace))` 懒加载（会 mkdir `<workspace>/state/event_flows`） |
| `start()` / `stop()` | 仅置标记 |

## 失败模式

- 未知 flow：`{"ok": False, "error": "未知 flow：…", "available": [...]}`。
- `dry_run=False`：`rejected=True`，`reason` 指向 `/api/turn`，不产生任何 Job。
- flow 定义成环/依赖缺失：registry 本身会先拒绝；干跑拓扑对残余节点做兜底追加，
  不会死循环。

## 限制

- 只读：不注册、不修改 flow 定义。
- 不执行：没有 Job、没有事件投递、没有 worker 调用。
- 加载会创建 `<workspace>/state/event_flows` 目录，测试使用 `tmp_path` 即可。

## 相关契约

- `partner/event_flows/registry.py`、`partner/event_fabric/flows.py`
- `partner/agent/component.py`（manifest / context / entrypoint）
- `partner/spec/schemas/component.schema.json`
