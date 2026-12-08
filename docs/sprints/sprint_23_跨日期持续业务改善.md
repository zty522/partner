# Sprint 24：跨日期持续业务改善

**状态**：Non-date operator scope passed / Strict date scope retained  
**开始日期**：2026-09-08

## 目标

证明上一轮证据会改变下一轮动作，并在冻结口径下形成跨日期真实改善；不以运行次数、token 或 PDF 数量代替业务结果。

## 已实现

- [x] 新增 `longitudinal_maturity_audit` Event 和纯机器 assessor。
- [x] 方法/seed 去重、自然日期去重、95% 均值区间。
- [x] 02 接入固定 1BVR pocket 的 Meeko/Vina matched docking Event。
- [x] 04 按唯一来源组合、源码/全文质量、合法 Candidate 和隔离验证计数。
- [x] 审计不足返回成功执行的负向终态，不触发重试、不获得成熟声明。
- [x] `synthesis_success` 计算字段与真实实验 provenance 分离；proxy 永不通过湿实验门。
- [x] 实验记录 Event 重开原始文献并校验 SHA-256、quote、citation、modality 与测量结果。
- [x] 显式支持 `ignore_calendar_days=true` 的操作员验收口径；默认严格口径不变。

## 当前真实数据（2026-09-09 11:13 审计快照）

- 02：72 个不同方法/seed，已有 2026-09-08、2026-09-09 两个真实日期；指纹与 QED 两个统计门通过。
- 02：仍缺第三个自然日期；实验合成记录为 0。
- 02：69 个不重复输入固定 pocket docking；正负结果都保留。方法 CSV 已持久化，复制路径与换 seed 由内容 hash 去重。
- 04：108 次真实获取尝试中，23 组来源通过源码/全文深度门；17 个 proposed，2 个隔离验证 shadow Candidate；高质量证据覆盖两个自然日期。
- 04：报告层失败不再让 GitHub/论文获取与综合整链重跑；重启后已有一次新 scout 单次成功并交付 PDF。
- 临时 Task 清理不能再擦掉纵向统计或输入：指标进入 append-only ledger，关键逐行 CSV 进入项目 datasets，阶段完成由成功 trajectory 判断。
- 审计发现一批迁移前 method/docking 指标没有 `created_at`；临时 Task 被清理后日期曾从两天退成一天。现在从 append-only trajectory 的 `work_item_id/created_at` 恢复原始观察日，禁止拿迁移日期或 ledger mtime 冒充业务日期；聚焦回归覆盖该情形。

## 完成门

默认完成门要求所有机器门同时通过，且数据来自真实自然日期。实验合成只能由带 provenance 的外部/实验记录满足；Partner 不生成假记录。

## 2026-09-09 本轮非日期验收

- 用户明确要求暂不等待第三自然日期，因此只在本轮调用中令 `ignore_calendar_days=true`；历史日期没有生成或改写。
- 02 当前 90 个去重 method/seed、88 个内容去重固定 pocket docking；指纹/QED/样本量门通过。
- 04 的唯一高质量来源、合法 Candidate 与隔离验证门通过。
- 原逻辑会让任意 `synthesis_success=.05` 通过，已修复。现在旧字段只显示
  `legacy_synthesis_proxy_trials`，不参与实验门。
- 公开原始报告 `2609.04564v1.md` 通过路径、SHA-256、逐字引用、citation、flow-chemistry 与测量值复核：
  23 次物理实验，公开产率 30%→59%；记录为 `external_published_wet_lab`。
- 在操作员非日期口径下 Sprint 24 `ok=true`。更强的
  `partner_candidate_wet_lab_validation=false` 单独保留：目前没有任何 Partner Candidate 分子被实验室合成，
  公开实验不能冒充这个结论。
