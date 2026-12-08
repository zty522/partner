# Document Discipline — emit_progress 从未生效的根因 (2026-09-14)

## 症状

emit_progress（每个 round 节点完成后发进度消息）设计、注册、测试都做了，
但线上从没真正发出一条进度消息。worker log 里 TRACE_EMIT ENTER 累计 28+，
EXIT 恒为 0，outbound 目录 0 个 progress 文件。

## 根因

`partner/runtime/event_worker.py` 的 `_emit_progress_message` helper 里：

```python
from partner.events.emit_progress import emit_progress
from partner.event_fabric import EventContext   # ← ImportError!
ctx = EventContext(...)
```

`EventContext` **不在** `partner.event_fabric` 包——它定义在
`event_worker.py` 模块内（line 44，dataclass）。`partner.event_fabric.__init__`
导出的 `__all__` 里没有 `EventContext`。

这行 import 抛 ImportError，被调用处 `try/except Exception: pass` 静默吞掉，
导致 emit_progress 从未真正执行。单测没暴露是因为单测用 SimpleNamespace
mock ctx，绕过了 EventContext。

## 修复

删除错误的 import，直接用模块内的 EventContext：

```python
from partner.events.emit_progress import emit_progress
# EventContext 定义在本模块 line 44，不要从 partner.event_fabric import
ctx = EventContext(...)
```

## 验证

| 测试 | 结果 |
|---|---|
| 修复后 emit_progress 真实调用 | 0.7s 返回, ok=True, text="已提出项目计划。" |
| outbound 写盘 + QQ 投递 | job_test_emit4.sent, text_delivered=True |
| 回归 test_emit_progress_unit + F1 + F4 | 14 passed |
| 3 worker 重启 | PID 223024/25/26 |

## 教训

- **单测 mock 会掩盖真实的 import 错误**。emit_progress 单测用 SimpleNamespace
  替代 EventContext，绕过了 helper 里错误的 import。真实验证必须走 helper 的
  完整路径（真实 EventContext + 真实 adapter）。
- **静默 except Exception: pass 吞掉了根因**。helper 调用处和 emit_progress 内部
  都有 try/except，ImportError 被吞后只留下"ENTER 有 EXIT 无"的可疑痕迹。
  排查时靠 ENTER/EXIT 不对称才定位到 import 这行。
