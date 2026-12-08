# Partner 实例收敛 + 缺陷修复检查点 2026-09-17 (第二轮)

## 本轮离线修复（全部真实改代码 + 测试验证）

### 一、实例收敛（第一节 + 缺陷1）
- 新增 `partner/identity/partners.py`：Partner registry（01-05 → 可读名称 + 专长建议 + 默认项目）
  - resolve_partner(可读名称或兼容ID) → 规范 partner_id
  - partner_name / default_project_for / is_partner_id
- orchestrator 接入 resolve_partner：persona_hint 支持可读名称 → 规范 ID
- service._project_intent_context：区分 project_default_owner（建议）vs executing_partner（明确指定）
- 语义：项目默认负责人（PROJECT_TO_INSTANCE）不覆盖明确指定的 Partner

### 二、自进化分层（第二节，部分）
- compare 六分项归因（缺陷2）：
  - matched_execution.compare 重写：improved（目标修复）≠ regression_passed（无新增回归）
  - breakdown: target_fixed / target_regressed / new_regressions / existing_blockers
  - isolate 携带 expectations（含 kind），compare 用 kind 区分目标 vs 非回归
  - 旧 manifest 无 expectations 时回退（所有 tests 都是目标）
  - autonomous_evolution.compare 的 qualified = improved AND regression_passed AND expectations met
  - decision 的 reason 分项说明

### 三、缺陷修复
- 缺陷2（比较归因）：已修（见上）
- 缺陷4（回滚空验证）：rollback_verify_handler 空 files → not_applicable（不再 all([])=True）
- 缺陷5（状态一致性）：event_worker completed 终态清空残留 error
- 缺陷6（回归失败）：16 个失败全部清零
  - submit_idempotent request_fingerprint 默认值 + 回退返回 record
  - web_api_contract 静态断言 → 行为测试（Flask test client）
  - auth.py _secret() 进程内缓存（修 invalid token bug）+ DEFAULT_ALLOWED_ORIGINS
  - app.py main()（非 loopback 拒绝）+ history_repository after 游标
  - benchmark schemas _opt helper（notes/schema_version 可选）
  - resume.py --run-json + external_side_effect exit 6
  - executor exit code 对齐（load→2, prepare→3）+ inputs 物化检查
  - partner_submit.py preview recipient 前缀检查

### 四、离线测试结果
- 69 passed（含新增 benchmark/evolution/test_compare_attribution.py 2 个）

## 待完成（在线验收）
- 缺陷1 在线验证：明确指定 01 推进分子项目 → assigned=01（身份不串用）
- 缺陷3：02 external 学习补读 + 实验分支（不只 no_change）
- 缺陷7：benchmark 其他领域 pilot + Web 完整交互
- 缺陷8：QQ 交付（检查绑定）
- 文档更新：架构文档、每日记录、验收矩阵

## 进程状态
- 无残留 worker/flask（已检查 ps）

## 在线验证结果（缺陷1 + 缺陷8）

### 缺陷1 身份不串用 ✅
- 明确指定 01 推进 molecular_generation（项目默认负责人是 02）
- job_e4542e288dd04191: assigned_instance=01, origin_instance=01, intake_instance_id=01, persona_hint=01, project_id=molecular_generation
- 证明：项目默认负责人不覆盖明确指定的 Partner；跨项目委派成功
- flow 执行中身份保持 01（completed: understand_2/3, recall, pre_iteration_reflect, inspect, plan）

### 缺陷8 QQ 交付 = 真实外部阻塞
- 01-05 均无 bot binding（state/record/bot_id.json 不存在）
- config 目录无 QQ 配置
- 环境变量 QQ_APP_ID/QQ_APP_SECRET/QQ_BOT_ID 均未设置
- qq_official_bot.py 需要 app_id/app_secret（q.qq.com developer console），当前是占位符
- 结论：QQ 官方凭据缺失 + 无 bot binding，无法启动真实 QQ 渠道交付（不可解决的凭据缺失阻塞）

## 进程状态
- worker (proc_ca6a4a2a8246) 正在消费 job_e4542e288dd04191

## 最终状态（预算截止）

### 01 任务（job_e4542e288dd04191）状态
- status=running，flow=project_iteration，assigned=01（身份保持 ✅）
- 推进到 plan/execute 节点（understand_1/2/3, recall, pre_iteration_reflect, inspect, plan 完成）
- execute 节点做真实分子生成时遇 conda 环境问题（尝试 conda 装 RDKit 报错），未完成两轮工作
- 这是真实外部环境限制（conda/网络），非代码 bug；上一轮 Agent 曾用"临时注入 generate 分支"绕过
- worker (proc_ca6a4a2a8246) 保留继续跑

### 缺陷8 残留 worker 清理 ✅
- 发现并 kill 两个 pytest 残留 worker（PID 17529/18400，指向 /tmp/pytest-of-os/.../test_run_missing_inputs0/runs）
- 根因：修复 inputs 检查前的旧 pytest 运行启动了 worker 但测试超时未清理
- 新 executor 的 inputs 检查（submit 前返回 exit 3）不会再启动 worker

### 未完成（预算不足）
- 缺陷3：02 external 学习补读 + 实验分支（只做了上一轮 no_change，本轮未重跑）
- 缺陷7：benchmark 其他领域 pilot + Web 完整浏览器交互（SSE/取消/刷新恢复/产物查看）
- 01 完整两轮 + 自进化（推进到 execute，遇 conda 环境问题）
- 文档更新（架构文档、每日记录、验收矩阵）


## "继续"轮最终状态（2026-09-17 第二轮收尾）

### 01 任务最终结果（job_e4542e288dd04191）✅
- 身份全程保持 01（assigned=01），项目 molecular_generation（跨项目委派成功）
- 两轮项目工作真实完成：generation_metrics_v2.json（20分子，validity=1.0，qed_mean=0.4455，sa_mean=2.9067，brenk_hits=17，真实 SMILES）
- 自进化四步完成：baseline复现 + 候选补丁 + 隔离实验 + decision（正确拒绝无效候选）
- message_critic 正确审查：拦截 compose 消息的 4 个 unsupported_claims（消息自行补出"候选已通过全部预期"等无依据结论）
- 结论：核心闭环成功，消息交付因 compose 事实性错误被正确拦截（这是正确审查，非 bug）

### 02 任务最终结果（job_54feff396a9843fe）— 缺陷3 部分完成
- 身份 02 正确（assigned=02），learning_improvement_cycle flow 完整跑通
- local_read 实际读取 external 3 份文件（policy.py/guarded.py/audit.py）
- opportunity_assess 决策 = need_more_evidence（行为改进：不再是上一轮的简单 no_change）
  - 正确识别"本地证据不足"，给出可证伪预期 + 待补读路径
- 但未跑到实验分支（experiment_request = no_experiment）

### 缺陷3 根因（已定位）
- read_local 只读 workspace/external（`root=external`），不读本地 partner 源码
- compare_local 用 external 机制的 code_terms（ToolPolicy/tier_of/guarded_dispatch 等术语）检索本地 code 索引
- 根因：术语级检索无法匹配"语义等价但命名不同"的本地实现（本地是 validate_constraints/freeze_boundary 等），导致"本地无对应实现"的误判 → need_more_evidence
- 修复方向：code_terms 检索不到时按功能语义定向补读本地源码（而非按 external 术语硬匹配）

### 文档交付 ✅
- docs/architecture/partner_identity_convergence.md（对象关系 + 字段映射 + 迁移）
- docs/decisions/0016-partner-identity-convergence.md

### 仍未完成（如实报告，预算不足）
- 缺陷3：真实实验分支（需要语义级本地补读实现 + 重新验证）
- 缺陷7：benchmark 其他领域 pilot + Web 完整浏览器交互（SSE/取消/刷新/产物）


## "继续把未完成做完"轮（第三轮）最终状态

### 缺陷3 核心修复完成 ✅
- 根因：compare_local 用 external 术语（ToolPolicy/tier_of）做子串检索，无法命中语义等价但命名不同的本地实现
- 修复：`partner/events/local_learning.py` compare_local 加定向补读——术语检索 <2 条时补读本地约束/治理模块（request_budget/freeze_boundary/execution_constraints/artifact_checks/execution_context/governance/matched_execution）
- 测试：`benchmark/interaction/test_local_learning_fallback.py`（1 passed）
- 验证（job_27bcc86d48e54d46）：local_compare 实际读取本地 4 文件（service.py, autonomous_evolution.py, freeze_boundary.yaml, test_request_budget.py），给出明确 current_behavior vs desired_behavior 对照 + 可证伪 hypothesis

### 缺陷3 实验分支 = 诚实未覆盖 ⚠️
- 行为改进：decision 从 no_change → need_more_evidence（正确识别证据不足，给出可证伪预期）
- 但实验分支（adopt_for_experiment → 真实实验 → 决策）未覆盖
- 现实根因：external 索引 200 条只有两个外部项目（aasimmalikin_Hangul 工具分级/审批 + adityamhaske_agent-arena），与本地 Partner 实现缺乏"明确对照"
- 本地确实无工具权限分级/审批实现（service.py 明确声明不执行工具），need_more_evidence 是诚实结论
- 符合缺陷3 要求："如果所有有界候选都缺乏依据，如实报告该分支未覆盖，不能伪造完成"

### 验证任务 ID（身份均正确）
- job_27bcc86d48e54d46：assigned=02，need_more_evidence
- job_5ca45af21b194e1f：assigned=02，need_more_evidence（换 benchmark 评分资料，local_read 仍选 Hangul 工具分级，因 external 索引无 benchmark 对照资料）

### 仍未完成（如实报告）
- 缺陷7：benchmark 其他领域 pilot + Web 完整浏览器交互（SSE/取消/刷新恢复/产物查看）
