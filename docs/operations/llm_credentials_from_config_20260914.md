# Document Discipline — LLM Credentials 必须从 workspace config 读 (2026-09-14)

## 触发原因

之前 02 任务反复出现 "HTTP 429 配额耗尽" 错误，根因不在网络也不在 minimax/deepseek
本身，而是 partner 的 LLM credential 解析路径会**优先**采用 shell 环境变量里
的 DEEPSEEK_API_KEY（在 `~/.bashrc` 中硬编码），导致 agent subprocess 把所有
LLM 请求都发到 api.deepseek.com 而非 config 里的 minimax。

直接证据：worker log 显示

> [DirectAPI] cycle_assess HTTP 429 in 0.4s: {"type":"error","error":{"type":"rate_limit_error","message":"已达到 Token Plan 用量上限"}}

而 `api.minimax.chat` 在同时刻返回 200 OK，没有限流。

## 真因 (两个缺陷叠加)

1. **`~/.bashrc` line 7-8** 在 bash 启动时硬 export：
 ```bash
 export DEEPSEEK_API_KEY=[REDACTED]
 export OPENAI_API_KEY=$DEEPSEEK_API_KEY
 ```
 watchdog / cron / agent 启动时 `bash -lic` 会 source .bashrc，结果
 OS 进程环境里就有 DEEPSEEK_API_KEY。

2. **`partner/agents/dispatcher.py` _resolve_llm_env_var()** 顺序：
 - os.environ 第一优先级（已被 .bashrc 注入了 deepseek key）
 - workspace config 兜底
 - bash -lic 注 deepseek key 兜底
 真实配置 minimax 时但凡 OS 环境里有 deepseek key，agent subprocess 就走 deepseek。

3. **`dispatcher.py` line 373-390** 额外做了"按 key 前缀推断 base_url / model / provider"：
 - sk-d* → api.deepseek.com
 - sk-ant* → api.anthropic.com
 - sk-*（兜底）→ api.openai.com
  即便 workspace config 说 minimax，只要 shell 里有 sk-d* deepseek key，agent
  仍会强行覆盖 OPENAI_BASE_URL = api.deepseek.com，绕过 minimax 配置。

## 改动 (2026-09-14)

### 文件 1: `~/.bashrc`

注释 line 7-8（不删，保留可恢复）：

```bash
# 2026-09-14: partner LLM must come from workspace config (api.json), not shell env
# 2026-09-14: ditto - OPENAI_API_KEY no longer set from DEEPSEEK here
```

验证：改完后 `bash -lic 'echo ${DEEPSEEK_API_KEY:0:10}'` 输出空。

### 文件 2: 新建 `config/agent_api_config.json`

```json
{
  "_说明": "Agent runtime LLM config (hermes subprocess / agent dispatch). Read by partner/agents/dispatcher.py _resolve_llm_env_var.",
  "_routing": { "default_agent": "hermes" },
  "hermes": {
    "provider": "minimax",
    "model": "MiniMax-M3",
    "base_url": "https://api.minimax.chat/v1",
    "api_key": "sk-cp-..."
  }
}
```

- 显式 provider = minimax
- 由 `desired_hermes_model_config()` 解析
- agent subprocess 通过 `dispatcher._resolve_llm_env_var` 注入

### 文件 3: `partner/agents/dispatcher.py`

1. **`_resolve_llm_env_var` 去掉第 3 步 bash -lic 注入**（已修）
 - 之前：`bash -lic 'echo $DEEPSEEK_API_KEY'` → 注入 deepseek key
 - 现在：返回空，强制调用者走 workspace config
2. **去掉 sk-d / sk-ant / sk-* prefix 推断**（已修）
 - 之前：heuristic 按 key 形状猜 provider + base_url + model
 - 现在：明确报"agent_dispatch: LLM api_key is set but base_url is missing"，
 让 operator 改 config 而不是 silently 走错 vendor
3. **`key_map` 扩展**（已修）
 - 加 MINIMAX_API_KEY / MINIMAX_BASE_URL / MINIMAX_CN_API_KEY 等 provider-named 字段
4. **`names[0] in (...)` allowlist 扩展**（已修）
 - 之前只允许 OPENAI_API_KEY / DEEPSEEK_API_KEY / OPENAI_BASE_URL / HERMES_MODEL / PARTNER_PROVIDER / HERMES_PROVIDER
 - 现在加 MINIMAX_API_KEY / MINIMAX_BASE_URL / QWEN_API_KEY / ANTHROPIC_API_KEY / XIAOMI_API_KEY 等

### 文件 4: 不动 `partner/adapters/direct_api.py`

- 它本身有 `API_KEY = _load_deepseek_key()` 模块常量作为 deepseek path 的 fallback。
- 当前 config 走 minimax 不会用 deepseek fallback，无实际副作用。
- 若未来明确用 deepseek 模块常量作为 deepseek path 的兜底，保留它有合理性。

## 设计原则

- **不再依赖 shell env**：所有 LLM credential 必须从 workspace config 读
 (`config/agent_api_config.json` 用于 agent subprocess，
 `config/api.json` 用于 partner internal LLM 调用)
- **不再做 prefix 推断**：`sk-d`/`sk-ant`/`sk-` 推断是 heuristic，会绕过用户配置
- **配置缺失时报错而不兜底**：让 operator 显式提供 base_url / model / provider
- **保留向后兼容**：现有 `config/api.json` 的 minimax / deepseek / qwen 等 apis 块不变

## 验证

| 测试 | 结果 |
|---|---|
| import `dispatcher` `_resolve_llm_env_var` 从 config 读 | OK |
| 5 个 key (DEEPSEEK_API_KEY / OPENAI_API_KEY / MINIMAX_API_KEY / MINIMAX_BASE_URL / OPENAI_BASE_URL) 都拿到 minimax 值 | OK |
| `bash -lic 'echo $DEEPSEEK_API_KEY'` | 输出空 (已修) |
| 33 个相关 unit test (F1-F5 replay + emit_progress unit) | 全部 pass |
| 3 个 shared_worker 重启加载新 dispatcher.py | PID 201432/33/512 alive |

## 不动的事

- 不动 `config/api.json` minimax / deepseek / qwen 等条目
- 不动 `direct_api.py` 模块常量 `API_KEY / API_BASE`（深seek path 兜底）
- 不动 `direct_api.py` 的 `selected_provider` 选 provider 逻辑（已正确走 cfg）
- 不放宽任何验收要求

## 后续验证（下一步）

- 用户手动触发 02 一轮 project_cycle 父流后，检查 worker log 是否还出现
  `cycle_assess HTTP 429` 这种 deepseek 错误
- 期望：log 出现 `[DirectAPI] cycle_assess OK in 1.5s` 这种 minimax 200 响应
- 期望：02 真发到 QQ 的 progress 消息（emit_progress daemon thread 5s timeout）按 round
  节点 6 条按顺序到


---

## 追加：`partner/evolution/pattern_improver.py` 硬编码 deepseek 修复 (2026-09-14 后续)

前一份文档漏了一处 **自进化代码生成** 的硬编码 deepseek 路径。

### 真因

`pattern_improver.py` 是 Partner 自进化里"用 LLM 生成 concrete 代码 patch"的模块
（PatternImprover._generate_code / _generate_plans_batch）。它有两个 call site
**直接硬编码**：

```python
req = _ur.Request("https://api.deepseek.com/chat/completions", ...)
resp = _ur.urlopen(req, timeout=30)   # 第一个 call site
resp = _ur.urlopen(req, timeout=120)  # 第二个 call site
...
payload = json.dumps({"model": "deepseek-chat", ...})
```

`_resolve_api_key()` 也只找 `DEEPSEEK_API_KEY`（env → ~/.hermes/config.yaml）。

结果：Partner 自进化要写代码 patch 时**永远打 api.deepseek.com**，deepseek 配额
用尽后 `timeout=30` 直接 Read timed out → 生成不出 patch → decision=inconclusive →
production_effective=false。这正是"自进化从来没真改 partner 代码"的一个根因。

### 改动

1. 新增 `_resolve_llm_endpoint()` —— 复用 `direct_api._resolve_api_json()` 解析
   endpoint（minimax 默认），返回 `{url, api_key, model, provider}`。
2. `_resolve_api_key()` 改为委托 `_resolve_llm_endpoint()["api_key"]`。
3. 两个 call site 的 URL / model / api_key 全部改用 endpoint dict；timeout 从 30s
   提升到 120s（minimax 长 prompt 需要）。

### 验证

| 测试 | 结果 |
|---|---|
| `_resolve_llm_endpoint()` 返回 provider=minimax, model=MiniMax-M3, url=api.minimax.chat | OK |
| `_resolve_api_key()` 返回 minimax key (sk-cp-...) | OK |
| 遗留 `api.deepseek.com` / `deepseek-chat` 硬编码 | 仅剩 docstring 注释，无实际 URL/model |
| 33 unit test | 全部 pass |
| 3 worker 重启 | PID 212711/12/13 alive |


---

## 追加：默认 provider 切到 deepseek（minimax 配额用尽）(2026-09-14 后续)

### 触发

minimax（MiniMax-M3）Token Plan 用尽，实测 4/4 请求返回 429「已达到 Token Plan
用量上限」。api.json 里的 deepseek key（sk-535a9241...）实测 4/4 返回 200 OK。
用户指示：切到 config 里的 deepseek。

> 重要纠正：之前 worker log 反复出现的 `[DirectAPI] ... HTTP 429 "Token Plan
> 用量上限"` 中文错误，**一直是 minimax 的限流错误**（Partner 默认走 minimax），
> 不是 deepseek 的。此前多轮排查误判为「deepseek 配额用尽」，实际是 minimax 用尽。

### 改动（切默认 provider 只需改 config，不动 env/代码）

1. **`config/api.json`** 顶层加 `"default_provider": "deepseek"`。
2. **`partner/adapters/direct_api.py` `_resolve_api_json()`** 读顶层
   `default_provider` 字段：
   ```python
   cfg_default = str(data.get("default_provider") or "").strip().lower()
   selected_name = requested if requested else (cfg_default or DEFAULT_PROVIDER)
   ```
   优先级：调用方显式 provider > config.default_provider > PARTNER_DEFAULT_PROVIDER env > 模块常量 "minimax"。
3. **`config/agent_api_config.json`** hermes block → deepseek：
   `provider=deepseek, model=deepseek-v4-pro, base_url=api.deepseek.com/v1, api_key=sk-535a9241...`

### 验证

| 测试 | 结果 |
|---|---|
| `_resolve_api_json()` 默认 → deepseek (base_url=api.deepseek.com, model=deepseek-v4-pro) | OK |
| `pattern_improver._resolve_llm_endpoint()` → deepseek | OK |
| `dispatcher._resolve_llm_env_var` OPENAI_API_KEY/BASE_URL → deepseek | OK |
| 33 unit test | 全部 pass |
| 3 worker 重启 | PID 213744/45/46 alive |

### 结论

至此 LLM provider 切换完全 config 驱动：改 `config/api.json` 的 `default_provider`
+ `config/agent_api_config.json` 的 `hermes.provider`，无需改 env 或代码。
三处消费点（direct_api.chat / dispatcher agent subprocess / pattern_improver
代码生成）全部从 config 读，切换后一致生效。
