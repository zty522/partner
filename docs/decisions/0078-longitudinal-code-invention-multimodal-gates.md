# ADR 0078：纵向改善、通用代码实验室与多模态状态机

**状态**：Accepted / Core implemented / Longitudinal evidence collecting  
**日期**：2026-09-08

## 背景

单轮业务成功、一个固定 recipe 被应用、浏览器打开页面，分别不能证明跨日期持续改善、通用代码发明和多模态自主操作。三项能力必须使用不同证据门，且依次开放权限。

## 决策

1. Sprint 24 以 `longitudinal_maturity_audit` 统一读取但分别报告 02 业务证据与 04 外部主动学习证据。重复 seed、重复来源、同一天高频运行不能制造样本量或日期窗口。
2. 02 的成熟门要求至少 12 个方法/seed、5 个 MaxMin holdout、3 个自然日期、指纹增益置信区间为正、QED 代价置信区间不低于 -0.05、3 次固定 pocket docking，以及至少一条明确标记的实验合成记录。计算 SA 不得冒充实验合成。
3. `molecular_docking_holdout` 使用本地 Meeko + AutoDock Vina、固定 PocketFlow 1BVR pocket、同一来源的 baseline/candidate arm。结果只表示计算对接分数，不表示药效。
4. 04 的成熟门要求 10 组唯一高质量源码/论文、3 个自然日期、3 个合法 proposed Candidate 和至少 1 个隔离验证 Candidate。下载、摘要和 PDF 报告数量不能替代这些门。
5. Sprint 25 的 `generic_code_candidate_shadow` 最多修改三个白名单 Python 文件。必须先由既有测试复现失败；LLM 看不到隐藏测试，也不能修改测试、Reward、晋升或成熟度代码。补丁只在临时副本执行，独立 critic 之后仍保持 `production_effective=false`。
6. 通用 Candidate 必须写入 `candidate/proposed → experiment/started → experiment/completed` Event 链。Shadow 通过不等于生产晋升；Sprint 24 未通过前禁止自动进入 production canary。
7. Sprint 26 使用 `multimodal_safe_navigation` 状态机保存 `OBSERVE → ACT → VERIFY → DONE/WAITING/REJECTED`。动作只允许打开 DOM 中同平台白名单链接；禁止凭据输入和互动写操作。
8. 已认证页面没有单次明确外部视觉授权时，截图只保存在本地，视觉和 LLM 请求均跳过，使用确定性 DOM 做隐私降级。不得为了“多模态成功”外传账号页面。

## 首批真实结果

- 02 已有 26 个不同 method/seed；MaxMin 指纹差均值约 +0.1355，95% 区间约 [+0.1279,+0.1430]；QED 差区间约 [-0.0436,-0.0366]。全部来自同一自然日，不能称跨日期改善。
- 首个 3v3 固定 pocket Vina holdout 中 Candidate 比 baseline 差约 +0.512 kcal/mol（越低越好），记录为负结果。
- 04 当时有 10 组唯一来源、4 组通过深度门、3 个 proposed Candidate、0 个隔离验证 Candidate。
- 通用代码 benchmark 的 baseline 真实失败；MiniMax 提出一行因果修复，reproducer 与隐藏测试均通过，独立 critic 为 pass/promote，但只记 `validated_shadow`，没有改生产源码。

## 追加验收与修正

- 2026-09-09 00:15 权威跨日审计为 02 共 24 个可复算去重 method/seed、两个真实日期、2 个不重复来源 docking；04 从持久 discovery 账本恢复为 72 个唯一来源组合、9 个高质量组合、6 个 proposed、0 个 validated，并覆盖两个高质量日期；总门仍为 false。同一来源按最强已验证证据聚合，弱重试不覆盖强证据。迁移前已被清理的 3 个方法样本和 1 个 docking 不凭日志倒填。
- 审计曾只扫描会被任务清理机制裁剪的 `instances/*/state/tasks`，导致数量随时间倒退。现有外部学习读取 append-only discovery index；新的分子方法与 docking 结果也双写项目指标 ledger；审计 Event 首次执行会把仍存在的旧分子产物幂等迁移。任务目录继续保存本轮可读产物，ledger 承担纵向统计真值。
- Docking 的 Reward 曾使策略连续选择同一来源。相同输入即使换随机 seed 也不再算新 holdout：Event 选择器排除已使用 `source_file`，无新输入时 planner 先生成新的方法 Candidate。
- 04 的一次失败发生在源码、论文、JSON、MD 和图已生成之后的 PDF 验收层。报告现在确定性补齐综合、采用边界和下一轮可证伪动作；报告失败不可重跑昂贵获取链。重启后新生产任务已一次生成 PDF 并获 QQ ACK。
- 通用实验中两个不可应用 diff 被如实拒绝，随后 Candidate `generic_code_candidate_20260908T234226_0800` 通过 baseline-fail、candidate-pass、hidden-pass、independent-critic-pass 和三事件账本链；仍不生产生效。
- 小红书登录态真实只读导航已达到 `DONE`，并证明登录态隐私降级的模型调用数确实为 0，而非日志文案。
- 20 类独立代码缺陷的隐藏测试 shadow 基准最终通过 18/20；首轮仅 3/20，暴露 diff surface/apply 失效。新增的应用回退只接受白名单目标中唯一精确 old hunk，禁止 fuzz；两条隐藏失败继续 rejected。Sprint 24 未通过，故没有生产晋升。
- 小红书状态机完成 20/20 个规范化后不同的页面，只读动作均为 DONE。一次真实 TargetClosed 只对幂等 open 重建 worker；写动作不自动重试。
- 20 题、日期溯源与多模态恢复纳入全仓回归后，最终为 `1019 passed, 2 warnings in 345.54s`，0 failed。

## 禁止回归

- 不得伪造未来日期或通过修改 mtime 制造跨日期证据。
- 不得把计算 docking、SA 或 retrosynthesis 预测称作实验合成成功。
- 不得让 LLM 看隐藏测试或修改测试以通过 Candidate。
- 不得把 shadow critic 的 promote 建议直接解释为生产授权。
- 不得在未授权时把已登录页面截图发送到外部模型。
