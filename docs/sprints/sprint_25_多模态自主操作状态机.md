# Sprint 26：多模态自主操作状态机

**状态**：Read-only longitudinal acceptance passed / Authenticated vision locked  
**开始日期**：2026-09-08

## 目标

把“打开了网页”提升为可审计的观察、单步动作、再观察和终态验证，同时保持账号隐私和外部写操作边界。

## 已实现

- [x] `multimodal_safe_navigation` Event。
- [x] `OBSERVE → ACT → VERIFY → DONE/WAITING/REJECTED` 持久状态。
- [x] 只从真实 DOM 选择同平台链接；URL 导航前后双白名单。
- [x] CAPTCHA、登录墙和站外跳转 fail-closed。
- [x] 已认证页面默认不向外部视觉/推理模型发送截图或 DOM，使用确定性 DOM 隐私降级。
- [x] 原图、hash、DOM 与状态迁移均保存在本地。

## 仍锁定

- 登录账号页面的外部视觉分析需要单次明确授权。
- 点赞、评论、关注、上传和发布不属于只读状态机，仍需逐项授权。
- 滚动、搜索、多标签页及任何互动写动作尚未开放；它们需要分别定义动作合同和独立验收，不能由只读导航通过而自动解锁。

## 首次登录态真实验收

`codex_sprint26_xhs_safe_nav` 已在 Windows Edge 的 Partner 专用共享 profile 中确认小红书登录信号，随后只从同平台 DOM 选择并打开一条内容链接，复核页面后进入 `DONE`。两次观察均保存原图、SHA-256 和 DOM；因没有外部视觉授权，`external_screenshot_sent=false`、vision=0、reasoning=0。该结果证明只读状态机和会话复用，不证明视觉理解、选题质量或写操作授权。

## 纵向只读验收（2026-09-09）

- `browser_navigation_history.jsonl` 已形成 20 条 `DONE`，规范化 URL identity 为 20 个不同页面；查询串、fragment 和临时会话参数不参与“新页面”计数。
- 第 4 轮曾真实出现 Playwright `TargetClosedError`。浏览器适配层只对幂等 `open` 重建 worker 并重试一次；`click/type` 等潜在写动作不会自动重放。修复后批次从历史进度续跑到 20/20。
- 新增 `scripts/run_multimodal_longitudinal_acceptance.py`：按持久历史续跑、每轮落证据、失败即停，并以 `PASS/INCOMPLETE` 完成信号结束，不再依赖一条可能超时的长命令。
- 权威报告：`partner_workspace/state/multimodal_acceptance_xiaohongshu.json`，结果 `done_count=20`、`unique_page_count=20`、`passed=true`。
- 由于页面已登录且没有外部视觉授权，这 20 轮均为本地确定性 DOM 隐私模式，模型调用为 0。它验证安全导航稳定性，不冒充多模态语义理解。
