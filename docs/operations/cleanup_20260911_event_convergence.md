# 2026-09-11 Event 收敛清理记录

## 已处理

- `~/partner_event_candidates` 已移入桌面环境回收站，可从 Trash 恢复。
- `partner` 与 `partner_workspace` 下的 `__pycache__`、`.pytest_cache`、`.mypy_cache`、`.ruff_cache` 已移入回收站；它们均为可再生缓存。
- 仓库根目录 5 份无引用的临时 PDF（`02_molgen_continuation_report.pdf`、`molgen_continuation_report.pdf`、`molgen_experiment_report.pdf`、`molecular_generation_report.pdf`、`harness_comparison.pdf`）和临时目录 `task_working_dir/` 已移入回收站。
- 移除理由：目录 README 已明确它是早期独立样本；正式增强实现已经位于 `partner/social_video`，本 Sprint 又为小红书和视频建立 canonical Event 与 Event Flow。继续保留会产生两个“哪个是正式入口”的答案。

## 明确保留

- `partner/social_video` 全部正式代码；
- `partner_workspace/state/social_video` 的登录态、浏览器 profile、任务状态和证据；
- `partner_workspace/external` 外部知识；
- 项目产物、PDF、QQ/GUI/TUI 回执、Episode、trajectory、Issue、Candidate、Event Fabric 等账本；
- 当前工作树中其他开发者/用户的全部修改。
- `loss_curve.png`、`analyze_supplied_evidence.md` 等已被 Git 跟踪或仍可能承担证据含义的文件；
- `state/social_video`、浏览器 profile、截图、视频和 Task 目录。它们占用较大，但分别承担登录复用、真实页面/音轨证据和可复算项目产物，不能仅凭体积判为垃圾；
- 历史 Campaign、Receipt、Issue 和已清理轮次目录。状态字段可能陈旧，但在迁移/修正账本前不得物理删除。

## 未执行

没有清理任何不能仅凭名称判定为可再生的文件，也没有碰运行证据和登录状态。缓存会被 pytest 和长驻实例按需重新创建；“重新出现缓存目录”不表示旧缓存未清理。

## 清理后验收

- Event Catalog/Flow 导入成功：68 个 canonical Event、8 条 Flow。
- Event/Application/运行时/资源调度/社交视频聚焦回归：`62 passed in 37.90s`。
- 01–05 由资源自适应 supervisor 启动并收到各自一条真实 QQ 上下文测试任务；验收过程中发现并修复动态容量错误抢占在途 Task，详见 ADR 0096。
