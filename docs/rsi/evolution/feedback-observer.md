---
id: rsi_evolution_feedback_observer
title: 运行时反馈观察进程（自动识别→docs 本地记录→变更提案）
tier: L2
authority: canonical
updated_at: 2026-12-11
owner: partner
tags: [rsi, evolution, observer, feedback, runtime]
schema_ref: ""
max_chars: 10000
---

# 运行时反馈观察进程

`partner/evolution/feedback_observer.py` 作为 web/executor 之外的独立后台进程运行：

- 周期读取 workspace 下已完成的会话消息（用户消息 + 前一条 assistant/work 结果）；
- 识别用户对结果的负反馈/正反馈、新需求、偏好（规则优先，可选用模型）；
- 把识别结果写入受治理信号层（`source=feedback_observer`，默认 consent=improve、
  privacy=private）；
- 自动追加本地观察文档 `docs-local/observations/observer-YYYY-MM.md`；
- 通过 change_router 生成 `ChangeProposal`（工件/风险/审批），进入后续 docs/flow/feature 流程；
- cursor 去重（message_id），重复 tick 不重复记录。

## 隐私与安全

- 观察进程只读取本机 workspace 会话；观察文档写 `docs-local/**`（本地、不发布）；
- 公共 docs / feature 仍需 docs/feature 门禁与审批，不会被观察进程直接修改；
- 默认 consent=improve 适用于单用户本地部署；观察到的“表达风格偏好”会以
  consent=both 记录，从而在后续回复中用于个人化表达（只影响表达，不影响事实/质量）；
  其他需求/缺口只授权产品改进。多用户部署应改为显式 consent 或关闭 observer。

## 进程管理

`partner_start.sh` 启动 observer，`partner_stop.sh` 停止，`partner_status.sh` 显示；
日志 `logs/feedback_observer.log`。观察周期默认 60s。

## 自动 docs 的边界

观察进程**自动写**的是本地观察文档，用来记录用户反馈和“可能该怎么改”；真正的公共
文档更新仍由 docs 提案闭环（build/link/privacy + 审批）执行，避免模型把单条反馈直接
写成公共契约。
