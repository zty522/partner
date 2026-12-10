---
id: rsi_interface_capability_seams
title: 能力 seam（llm / fs / shell）与 cap.* 事件
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, capability, seam, protocol, cap-events, interfaces]
schema_ref: ""
max_chars: 14000
---

# 能力 seam 与 cap.* 事件

自进化要能“换一个 provider 就换产品行为”，而不是在 flow 里写 if。三个基础 seam 已按
**Service Definition（Protocol）+ Service Provider（默认实现）+ Consumer（工具/Event）** 固化：

| seam | Protocol | 默认 provider | 消费者 |
|---|---|---|---|
| LLM | `partner.llm.seam.LLMProvider`（runtime_checkable） | `build_provider()`（OpenAI-compatible） | agent loop / events |
| FS | `partner.fs.seam.FileSystemPort` | `WorkspaceFS`（可包 `ReadOnlyFS`） | fs 工具 / 报告落盘 |
| Shell | `partner.shell.seam.ShellPort` | `SubprocessShell`（或 `NullShell`） | shell 工具 / 动作执行 |

契约测试：`tests/test_capability_seams.py`（原有）+ `tests/test_capability_seams_v2.py`
（结构 Protocol、注入 provider 后工具行为不变、execute 路径不直接 import adapter）。

## execute 路径

- `partner/events/project.py`、`partner/events/_llm.py` 不再 `from partner.adapters...`；
  统一经 kernel 端口 `create_adapter()` / `direct_api()` / `direct_adapter_class()`；
- `partner/runtime/action_execution.py` 已经只用端口；
- 测试用 AST 检查上述文件不得出现 `partner.adapters` 直接 import。

## cap.* 事件（审计，不进入模型历史）

`partner/kernel/cap_events.py` 定义三个类型：

- `cap/fs/write-intent`：工具即将改文件（记录 call_id/tool/path，**不记录文件内容**）；
- `cap/shell/pre-execute`：工具即将执行命令（记录 call_id/tool/command）；
- `cap/llm/request`：模型请求即将发出（记录 purpose/prompt_chars/prompt_sha256/model，**不记录 prompt 文本**）。

写入 Job 的 v1 会话日志（`session_id_for_job`，按需创建）；payload 做密钥脱敏与截断；
模型历史投影只读取 `message/*`，因此 cap 事件**永不进入模型上下文**，但可被 RSI 读取/审计。

## 验收

- Protocol 结构检查通过；
- 注入 fake fs/shell 后工具行为一致（不绕过 seam）；
- execute 路径无 adapter 直接 import；
- cap 事件写入会话日志、payload 无敏感内容、`model_messages` 不包含它们。
