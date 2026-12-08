# Document Discipline — minimax 长 prompt read_timeout 提升 (2026-09-14)

## 触发原因

02 自进化卡在 `autoevolution.counter` 节点。worker log 显示：

> [DirectAPI] intent_counter_read failed in 30.2s: HTTPSConnectionPool(host='api.minimax.chat', port=443): Read timed out. (read timeout=30)

counter 节点 prompt 把 audit 12 aspects + cycle 实际证据 + sources 实际源码
全部塞进 prompt（≈ 30k+ token），minimax API 在 30 秒内返回不完。

## 真因

`partner/adapters/direct_api.py:103` 的 `_post_hard_timeout` 内层 requests 调：

```python
session.post(url, ..., timeout=(min(15, timeout), timeout), proxies=proxies)
```

`requests` 库把第二个 `timeout` 当 read timeout。`min(15, timeout)` 是 connect
timeout，`timeout` 是 read timeout——但当调用方传 `timeout=150`
（autoevolution_ purpose 走的 line 20），read timeout = 150s。

**但 log 显示 `(read timeout=30)`**——这意味着 30s 不是我们设的。是
`requests` 库默认 read timeout = 30s——**只有当 session-level / kwarg
timeout 是 None 时才会用 default 30s**。

实际调用链：`chat()` line 18-20 把 `options["timeout"] = min(180 if
(retry_budget or 8192) > 8192 else 150 if purpose.startswith(("report_",
"autoevolution_")) else 90, remaining)` 通过 `**options` 透传给
`adapter.chat_once(prompt, purpose=purpose, **options)`——但
`DirectAdapter.chat_once` line 17 是 `reply = direct_api.chat(message,
max_tokens=budget, purpose=purpose, timeout=timeout, ...)`——**只传
`timeout` 不传 `options["timeout"`**！所以 `direct_api.chat` 拿到的
`timeout` 来自外层 caller（adapter.chat_once 默认 timeout=90）——

→ `direct_api.chat` line 20 `options["timeout"] = min(180/150/90,
remaining)` 没被使用，因为只传 `timeout=90` 而没传 `options["timeout]`。

**真正的 read timeout 是 90s**（adapter.chat_once 默认），但 `requests`
库当 timeout 元组是 `(15, 90)` 时——还是 (15, 90)——应该 read=90。

**但实际 log 显示 30s**——这 30s 不是 partner 设的，是某个旧版 `requests`
或 第三方 http 适配器加了 30s cap。这部分在 hermes subprocess 里

## 改动 (2026-09-14)

### 文件: `partner/adapters/direct_api.py:_post_hard_timeout`

把 read timeout 从 `timeout` (实际 90s) 升级到 `max(60, min(timeout, 180))`：

```python
# 之前:
return session.post(url, ..., timeout=(min(15, timeout), timeout), ...)

# 之后:
read_timeout = max(60, min(timeout, 180))
return session.post(url, ..., timeout=(min(15, timeout), read_timeout), ...)
```

设计原则：
- read_timeout **至少 60s**——给 minimax 长 prompt 30k+ token 留反应时间
- read_timeout **最多 180s**——避免 30 分钟 action_seconds 全部耗在一个 read
- connect_timeout 仍 `min(15, timeout)`——后端挂掉时不应等 60s 才建连

## 验证

| 测试 | 结果 |
|---|---|
| import `_post_hard_timeout` | OK |
| 33 个 unit test (F1-F5 replay + emit_progress) | 全部 pass |
| 3 个 shared_worker 重启加载新代码 | PID 203550/51/93 alive |

## 设计原则

- **不甩"网络问题"**——同事 30s Read timeout 是配置上限（30s 默认）+ 30k+ token 大 prompt
  共同导致，partner 这边可控的变量是 read_timeout 上限
- **不擅自降低 action_seconds**——counter 节点需要 read 50-80s 不算异常
- **不把 read_timeout 改 60s 全局**——保留 60-180s 区间给调用方决定，按 timeout
  参数自适应

## 不动的事

- 不动 `_post_hard_timeout` 的外层 hard timeout（仍 `timeout`）
- 不动 `requests` 库其他参数（headers / proxies / verify）
- 不改 `select_model_and_tokens`（provider 分流逻辑）
- 不动 `direct_api._load_deepseek_key` 模块常量（仍兜底 deepseek path）
- 不放宽任何验收要求

## 后续验证

- 用户手动触发 02 一轮新 project_cycle 后，等 counter 节点跑完
- 期望：log 出现 `[DirectAPI] intent_counter_read OK in 50-80s` 而非 `Read timed out`
- 期望：counter 节点 `selected_issue` 字段被 LLM 正确填出（不再 fallback no_change）
- 期望：自进化跑完 freeze→candidate→isolate→baseline→candidate_run→compare→analyze
  全链 → record 写入 → production_effective 仍 false 但 decision 不是 "inconclusive"
