---
id: rsi_interface_api_config
title: Web API 设置（API 输入口）
tier: L2
authority: canonical
updated_at: 2026-12-17
owner: partner
tags: [rsi, web, api-config, security, config]
schema_ref: ""
max_chars: 8000
---

# Web API 设置（API 输入口）

聊天页 composer-bar 提供「API 设置」入口（模型选择器旁的按钮），在模态框里
填写/修改 LLM provider 配置。保存结果是工作区唯一配置源
`<workspace>/config/api.json`；密钥是**只写**的：任何响应、错误、日志都不会
回显或记录 `api_key`，界面只能看到 `api_key_configured` 布尔。

## 路由

| 方法 | 路由 | 说明 |
| --- | --- | --- |
| GET | `/api/config/api` | 读取 provider 注册表（不含密钥）；返回 `default_provider` 与 `providers` 列表 |
| POST | `/api/config/api` | 校验并原子保存 `config/api.json`；返回与 GET 相同形状 |

实现：`partner/web/config_api.py`（`register_config_api_routes`，在
`partner/web/app.py` 中注册）；前端 `src/components/ApiSettings.tsx`。

## GET /api/config/api

响应：

```json
{
  "default_provider": "qwen",
  "providers": [
    {"name": "qwen", "base_url": "https://qwen.example/v1", "model": "qwen-max", "api_key_configured": true},
    {"name": "openai", "base_url": "https://openai.example/v1", "model": "", "api_key_configured": false}
  ]
}
```

- `api_key_configured` 仅在 `api_key` 非空且不是占位符（复用
  `partner/desktop/first_run.py::_is_placeholder`）时为 `true`；文件不存在时
  `providers` 为空列表、`default_provider` 为 `""`。
- 文件中的 `default_provider` 大小写不敏感匹配 provider 名；匹配不到时返回 `""`。
- 绝不返回 `api_key`，也不返回文件路径。

## POST /api/config/api

请求体（必须同时提供 `default_provider` 与 `apis`）：

```json
{
  "default_provider": "qwen",
  "apis": {
    "qwen": {"base_url": "https://qwen.example/v1", "model": "qwen-max", "api_key": "sk-..."},
    "openai": {"base_url": "https://openai.example/v1", "model": "gpt-4o", "api_key": ""}
  }
}
```

语义：

- `api_key` 省略、`null` 或空串 → **保留**文件里已有值（轮换/修改其它字段时不必重输）；
  非空 → 替换，且拒绝空白/控制字符/超长（>4096）以及占位符值。
- 只提交部分 provider 时，未列出的已有 provider 原样保留；可新增 provider
  （名称匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`），已有名称大小写不敏感匹配
  （`Qwen` 命中 `qwen`）。
- 保留文件里其它字段：顶层 `llm_backend`、`ollama`、说明/更新时间字段，以及
  provider 级扩展字段（如 `cognitive_model`、`enable_thinking`、`long_gen_model`、备注）。
- `default_provider` 合并后必须存在且可用：`base_url` 为 `http(s)`、`model` 非空、
  `api_key` 非占位符；否则 400。`model` 允许为空（便于先保存半成品 provider），
  但该 provider 不会出现在 `/api/models` 可选列表中。
- 校验失败返回 `400 {"ok": false, "error": "<中文原因>"}`；已有 `api.json` 非法
  JSON/非对象返回 500 且不覆盖；写盘失败返回 500 通用中文原因（不回显 payload/key）。
- 成功返回与 GET 相同的 JSON。

## 认证与 CSRF

- 需要浏览器 session；无 session 返回
  `401 {"ok": false, "error": "web session required", "auth": "session"}`。
- POST 走全局 `X-CSRF` 校验（`partner/web/auth.py`），未带/错误 CSRF 返回 403；
  未新增豁免路径。
- 工作区路径只来自 `PARTNER_WORKSPACE` / session，**不接受**请求体覆盖。

## 落盘与生效

- 原子写：同目录临时文件 → `fsync` → `os.replace`，权限 `0o600`，UTF-8 无 BOM，
  `ensure_ascii=False` 保留中文；失败时清理临时文件，原文件不变。
- `GET /api/models`（`partner/web/turn.py::model_catalog`）、`POST /api/turn`
  （`path_for_model`）以及 `partner/adapters/` 的 api.json 读取都在每次请求时重读
  文件，没有进程内缓存：保存后**下一次请求即生效**，无需重启服务。
- 前端保存成功后会调用 `useModelCatalog().reload()` 刷新模型选择器，并清空密钥
  输入框、显示「已保存，新的 API 配置已生效」提示。

## 安全

- 密钥只写入 `<workspace>/config/api.json`；不进入响应、错误消息、日志或前端
  状态持久化（保存成功后清空 key 输入；输入框 `type=password`、placeholder
  「已配置，留空保持不变」）。
- `.gitignore` 忽略 `config/`；仓库不跟踪 `api.json`/`api.json.example`
  （`api.json.example` 由 `partner/desktop/first_run.py::init_first_run` 在运行时
  写入工作区，不包含真实密钥）。
- 测试：`tests/test_config_api.py`（响应/错误/日志均不含密钥、空白 key 保留、
  其它字段保留、权限 600、400 校验、仓库不跟踪 api.json）；前端
  `src/test/ApiSettings.test.tsx` 与 `src/test/ChatApiSettings.test.tsx`。
