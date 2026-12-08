# storage_index

- **kind**: `storage` / **provides**: `storage:indexed@1`
- **入口**: `component.py:build(ctx) -> StorageIndexComponent`
- **来源**: `partner/index/resource_catalog.py`、`partner/index/artifact_repository.py`。

## 用途

kernel 通过 `partner.kernel.storage` façade 读写索引层；本组件把**只读查询**
以组件形式暴露给注册表，让自进化/诊断工具可以 `describe()` 发现索引层能干什么。

## API

| 方法 | 说明 |
| --- | --- |
| `jobs(limit=20)` | 最近 job 记录（read-only） |
| `artifacts(job_id)` | 某个 job 已登记的产物 |
| `health()` | 状态 + workspace + 查询次数 |
| `describe()` | 名称/版本/kind/provides/API |

## 约束

- 只读：不写索引、不触发 bootstrap/reconcile。
- 查询失败时异常向上抛，不吞掉。
