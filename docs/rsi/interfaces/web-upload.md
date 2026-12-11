---
id: rsi_interface_web_upload
title: Web 对话附件上传
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, web, upload, attachments]
schema_ref: ""
max_chars: 8000
---

# Web 对话附件上传

单入口聊天页支持在消息中附带文件。浏览器把文件与消息作为一个
`multipart/form-data` 请求提交到 `POST /api/turn`；后端把文件保存到工作区并把附件路径交给
同一个 Job/Event Flow。

## 请求

字段：

- `message`：文本（可空；只有附件时后端补“请查看我上传的文件。”）；
- `conversation_id`：可选；
- `model`：可选；
- `files`：0..5 个文件，单文件 ≤25MB、总 ≤60MB。

响应额外返回：

```json
{"attachments":[{"path":"<workspace>/state/uploads/<conv>/<id>_<name>",
                 "name":"...","size":123,"content_type":"..."}]}
```

## 保存与使用

- 文件保存在 `state/uploads/<conversation_id>/`，文件名经过路径/字符清洗；
- 附件作为 `attachments` 传给 `orchestrate_submit`，进入 Job、intent synthesis 与 Event Flow；
- 工作气泡的“计划”步骤会显示附件数量；
- 聊天页 `附件` 按钮选择/移除文件，发送按钮在有附件时也可用。

## 安全

- 只接受浏览器 multipart 上传，不允许客户端传任意服务器路径；
- 单文件/总大小限制；文件名 `..`、路径分隔符会被清洗；
- 附件属于本工作区，不会自动进入公共 docs 或遥感数据。

## 限制

- 前端只支持选择文件（不支持粘贴图片/拖拽）；
- 附件本身不做格式校验（由后续 Event Flow/业务处理决定）。
