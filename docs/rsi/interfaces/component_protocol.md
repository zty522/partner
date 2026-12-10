---
id: rsi_interface_components
title: 组件协议（manifest）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, components, manifest, interfaces]
schema_ref: ""
max_chars: 40000
---

# 组件协议

组件是自进化可读取、可替换的最小单元：`manifest.json` + `component.py` + `README.md`。
schema 权威文件：`partner/spec/schemas/component.schema.json`（kind/entrypoint/provides/requires/
inputs/outputs/emits/docs/tags/owner/enabled）。

约定：

- 组件只通过 `ComponentContext` 接触外部（workspace/settings/log/emit/services）；
- 能力组件只读描述契约，不偷偷改调度语义；
- 组件清单可由 `GET /api/arch` 枚举，自进化可据此选择目标。
