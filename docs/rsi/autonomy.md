---
id: rsi_autonomy
title: 后台自主进化：触发、静默、预算与恢复
tier: L1
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, autonomy, daemon, quiescence, budget]
schema_ref: ""
max_chars: 40000
---

# 后台自主进化

## 目标

自进化不依赖人工传 lab 参数：后台 daemon 定时/按信号回顾用户使用，生成候选并走门禁；
**不占用前台 executor 并发**，**不干扰正在运行的会话**。

## 触发

- **定时**：默认每 30–60 分钟检查一次（可配）。
- **信号阈值**：纠正率、重复提问、失败/放弃/超时、审批拒绝、延迟投诉超过阈值。
- **用户触发**：进化控制台“立即进化”，或对话中的显式指令。

## 静默门槛（quiescence）

daemon 开始一个周期前必须满足：

1. 没有 running/dispatched 的用户 Job；
2. 没有活跃的前台对话（最近 quiet_window，默认 5 分钟无用户活动）；
3. 没有其他进化周期在跑（单主租约）。

周期运行中出现新的用户活动时，在**安全 checkpoint**（候选生成/隔离之间，绝不在 `git apply` 中途）
暂停；用户活动结束后恢复。任何会改生产文件的步骤只在静默期执行。

## 状态机与恢复

`idle → observing → triaging → candidate → isolated → gated → applied|rejected → learned → idle`

每个 step 写 `evolution/run_started|step|run_finished` 事件；进程重启后按事件恢复：
可继续的继续，不能安全继续的标记为 abandoned 并记录原因。单周期有模型调用/时间/成本/文件变更上限。

## 可见性

每次周期结束生成用户可见摘要（改了什么、证据、回滚方式、下一步），在进化控制台展示；
有候选待审批时显示未读徽标。后台不是“黑盒”。
