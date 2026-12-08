# session_log

- **kind**: `storage` / **provides**: `session:log@1`
- **入口**: `component.py:build(ctx) -> SessionLogComponent`
- **来源**: `partner/session/log.py` + `partner/session/projection.py`。

## API

| 方法 | 说明 |
| --- | --- |
| `create(title="", model="")` | 新建会话，返回 `{session_id, title}` |
| `append(session_id, type, data, actor="component", turn_id=None)` | 追加一条事件，返回 `{session_id, seq}` |
| `events(session_id, from_seq=1, limit=None)` | 读取事件列表 |
| `bubbles(session_id)` | 用纯函数投影出 `{bubbles, summary}` |
| `list_sessions(limit=20)` | 最近会话列表 |

## 约束

- 只通过 `SessionLog` 公开方法读写，append-only 语义由日志层保证。
- 不修改历史事件、不吞异常。
