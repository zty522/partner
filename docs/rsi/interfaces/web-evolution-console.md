---
id: rsi_interface_web_evolution_console
title: 自进化控制台（用户可读记录）
tier: L2
authority: canonical
updated_at: 2026-12-13
owner: partner
tags: [rsi, web, evolution, records, readability]
schema_ref: ""
max_chars: 7000
---

# 自进化控制台（用户可读记录）

## 目标

用户只关心：系统现在是否在自进化、上一次做了什么、结果如何、我说过什么。
不展示 cycle 计数、每日预算、daemon owner/lease、原始时间线、候选池 JSON、
外部知识候选或内部英文事件名。

## 信息结构

1. **现在**：当前空闲/正在自进化；当前阶段（自然语言）或上一次结果；
2. **动作**：开始一次自进化；用自然语言写下要求并提交；
3. **记录**：最近几次自进化的时间、结果（已完成/未完成/已取消）和可读总结；
4. **我说过的话**：最近要求及其状态（尚未开始/正在自进化/已完成/未完成）。

## 数据来源

`evolution_snapshot()["self_evolution"]` 从真实的 self_improvement/autonomous_evolution
Job 与 Flow 投影：

- 运行中：当前节点映射成“正在收集问题/设计候选/隔离验证/比较结果”等自然语言；
- 已完成但子实验失败或 `production_effective=false`：记为“未完成”，不把 Job
  completed 当成成功；
- 总结优先取 flow 的 narrative/send_message 文本，清理内部编号/路径/英文术语。

## 前端候选边界

自进化的自动补丁不再只允许 `partner/**/*.py`：受控允许
`partner/web/frontend_src/src/**/*.{tsx,ts,css}`。隔离 freeze 保留前端源码并链接
受控 node_modules；tests 阶段对前端目标生成 Python pytest，通过 subprocess 运行
`npm run build` / `npm test`，失败不晋升。后端发布后执行相同前端构建验证。

## 指令触发

“提交要求”不再只写 instructions.jsonl：它会提交真实的
`self_improvement_cycle` Job；`开始自进化` 会提交最近一条未处理要求。
提交通道使用 web，避免 unsupported delivery channel。
