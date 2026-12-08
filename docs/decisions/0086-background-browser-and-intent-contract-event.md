# ADR 0086：后台浏览器宪法与用户意图契约 Event

**状态**：Accepted / implemented / full regression passed  
**日期**：2026-09-09  
**关联**：Sprint 28、ADR 0085、Event-first、GUI/TUI/QQ

## 决策

1. 所有网页操作只能在 Partner 专用后台浏览器中运行。任何 Event 或旧计划传入的 `visible=true`、`foreground=true`、`headless=false`、`bring_to_front=true` 都由运行时强制改成后台模式，并在结果中记录 `foreground_request_ignored`。
2. Windows Edge 仍使用 `browser_profiles/windows_edge/shared_partner` 的专用持久 profile，以便复用一次登录后的 Cookie；但以 headless 模式启动，不覆盖用户当前桌面。登录失效时只报告登录墙并停止，不自动弹窗、不读取或填写凭据。
3. 普通用户消息在 LLM 规划前先执行一等 Event `user_intent_enrichment`。旧 `understand_intent` 保留为兼容别名，但使用同一 v2 类型化实现。
4. 意图 Event 保存原始请求，分别记录明确约束与推断假设，并生成目标、用户可见结果、产物、授权边界、成功标准、证据要求、知识缺口、澄清门和候选 Event。候选 Event 必须来自注册表白名单。
5. 意图 Event 只丰富理解，不执行任务、不修改策略、不生产生效。模型不可用或 JSON 无效时，必须记录 `model_interpretation_ok=false` 并保守沿用用户原文，不能表面成功、实际静默退化。

## 根因证据

旧 `atomic_understand_intent` 使用 `_re.sub`，但 `_re` 只在 `_parse_round` 的局部作用域导入。解析因此触发 `NameError`，又被宽泛异常捕获，最终把原始文本复制到 `goal/effect`。这解释了为什么 Event 名义存在，却没有真正丰富简单指令。

浏览器侧的前台能力分散在普通 open、登录恢复、小红书发布编辑器和多模态阅读中；只改一个调用点无法形成长期约束。因此硬门放在 `_run_worker` 和 Worker 启动层，调用方提示同时清理。

## 数据与运行合同

- 本地证据：`instances/<id>/state/iterations/<task>/intent_contract.json` 与 `intent.md`。
- Task 账：`task_instance.metadata.intent_contract` 和 `intent_enrichment_event` 日志。
- Schema：`partner.intent_contract.v2`。
- 模型用途：`intent_enrichment`；模型调用计入任务 `llm_calls`。
- 网页结果：`background_only=true`；存在旧前台参数时 `foreground_request_ignored=true`。

## 非目标与边界

- 意图扩展不能替代用户授权，也不能凭推断执行发布、删除、支付、登录凭据或其他外部写操作。
- 后台浏览器复用的是 Partner 专用 profile，不接管用户日常 Edge profile。
- 如果站点禁止 headless、会话过期或必须人工验证码，任务应诚实进入受控等待/失败，而不是重新弹出窗口。
- 更丰富的提示不等于项目推进、主动学习或自进化成熟；仍以 Event、Receipt、trajectory 和业务测量验收。

## 回归保护

- 旧 `headless=false` 不能恢复前台窗口。
- 登录兼容 Event 返回 `visible=false/foreground=false/background_only=true`。
- 意图 JSON 能处理字符串内部花括号，模型失败产生显式保守降级，候选 Event 经过白名单过滤。
- 权威全仓回归：`1059 passed, 2 warnings in 182.06s`。
- 真实 MiniMax canary：`model_calls=1`、`model_interpretation_ok=true`；把“继续推进分子项目”扩展为保留集上的可证伪对照目标，并只选择注册的分子 benchmark/docking/read Event。
- 真实 Windows Edge canary 即使显式传入旧 `visible=true/foreground=true/headless=false`，仍返回 `background_only=true`、`foreground_request_ignored=true`，成功读取小红书标题且没有请求前台显示。
