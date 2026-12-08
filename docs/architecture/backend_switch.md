# 底层 LLM 后端切换（ollama ↔ 云端 API）

> updated_at: 2026-10-18
> 状态: 生效

Partner 的 LLM 调用统一走 `partner/adapters/adapter.py` 的适配层。底层后端由
`config/partner_config.json` 的 `agent.backend` 决定，一条命令即可切换。

## 后端一览

| 后端 | config 值 | 模型 | 特性 |
|---|---|---|---|
| 本地 ollama | `ollama_lite` | 分层：qwen3:4b（快速分类）/ qwen2.5:7b（语义判断）/ qwen2.5:14b（执行产出） | 免费、离线、CPU 推理慢（单次 0.5-8 分钟）、质量中等 |
| 云端 qwen API | `direct` | qwen3.8-max（pro，读 `config/api.json` 的 `default_provider`） | 快（秒级）、质量高、消耗 token 配额 |

分层模型规则见 `partner/adapters/adapter.py` 的 `OllamaLiteAdapter._chat_impl`：
- `execute_model`（qwen2.5:14b）：execute/design/落地类 purpose
- `text_model`（qwen2.5:7b）：learning_/improvement_/judge/narrative/source_ 等语义判断
- `model`（qwen3:4b）：intent/classify/cycle 等结构化分类
- 所有结构化决策类 purpose 强制 `format=json`（qwen2.5/qwen3 均适用）

## 切换命令

```bash
# 切到本地 ollama
bash ~/partner/scripts/messaging/switch_backend.sh ollama

# 切到云端 qwen API
bash ~/partner/scripts/messaging/switch_backend.sh api
```

脚本做的事：
1. 健康检查（ollama 可达 / api.json 有 key）
2. 改写 `config/partner_config.json` 的 `agent.backend` 与 `classifier_backend`
3. 重启 5 实例 + 5 worker（新后端立即生效）
4. `_intent_ctx` 与运行时均按 config 建 adapter，链路一致

## 说明

- 云端 qwen 配额在 2026-10-24 重置；配额耗完（HTTP 429）时切回 ollama 顶住。
- 切换会中断正在运行的任务（重启实例），执行前确认队列无重要任务。
- 硬件事实：本机 GPU 为 Intel Arc Pro（2GB），Ollama 对 Intel GPU/NPU（AI Boost）
  支持有限，ollama 实际走 CPU 满载 + 24GB 内存（WSL `.wslconfig` 已配置高性能）；
  Windows 电源计划已设为「高性能」。

## 相关文件

- `scripts/messaging/switch_backend.sh` — 切换入口
- `config/partner_config.json` — backend 权威配置
- `config/api.json` — 云端 provider 配置（qwen/deepseek/minimax 等）
- `partner/adapters/adapter.py` — OllamaLiteAdapter / DirectAdapter
