# 两轮周期与自主自进化监督验收

## 目标与范围

仅02/03各一次有界周期：两轮真实项目工作，用户渠道消息/PDF，经验与候选成长/习惯更新，固定全方面自查，冻结预期与测试，真实baseline/candidate比较和有界修订。结束后停止项目续跑。保留Hermes既有未提交修改。

实现见ADR0103。本次监督试点已完成并停止；下面保留中途失败与恢复历史，最终验收见文末。此结果不证明无人值守稳定性。

## 初始检查

- 五个Channel Host和三个自适应共享worker在线；活动Job为0。
- 旧反思路径存在候选契约丢失、未建立可执行Job、反方未收到本轮观察等问题。新周期显式使用父/子Flow和真实Job执行权。
- 新聚焦验证26项通过，包括严格真实两臂、新冻结测试、子流失败恢复、实例收件人、交付隔离和请求预算。
- 完整回归正在运行。

## 实际提交与监督恢复（进行中）

- 02：`job_9ca31fa1242741de`；03：`job_b785a3a239384a21`。通过ApplicationService的QQ请求入口提交，使用实例已有收件人上下文，未打印标识；各自intake取得sent ACK。
- 首次提交在Job创建前发现validate_constraints漏导入，已修复并补入口测试。02另一次被意图模型的数组型route拒绝；保留拒绝记录，增加明确枚举契约及一次结构修复调用，模型调用数按实际累计。
- 02两轮真实动作均完成：第一轮composite重算、1000次权重扰动；第二轮读取第一轮后独立检验rank gap。产物保留在原flow工作目录。
- 03第一轮使用源码副本的并发实验，不能描述成真实import验收；第二轮副本对照产生baseline 1325次写失败、candidate 0次，但动作收尾超时。保留失败终态与部分真实产物，两者不互相覆盖。
- 初版assess直接截断嵌套Flow输出，丢掉第二轮、并将尚未到达的交付/自进化阶段误报缺失。03的首份文字已发出，PDF在visual_plan失败（混合记录的err字段被当数值分布）。监督者暂停两个Job，不新增业务动作，归档错误评估/失败报告/已写记忆，追加记忆纠正记录，使用原两轮证据恢复assess后的阶段。
- 恢复父Flow：02 `flow_8256595947494182`，03 `flow_f3aa88ec96b54520`；旧父Flow以cancelled终态保留。每个周期`supervisor_recovery.json`与`supervision_history/1/`记录来源与修正。原始Event终态不改写。
- 修正包括：有界业务快照；独立收集所属子Flow的部分产物；报告与审计读取真实脚本/数据而非递归召回历史；图表计划逐行检查数值字段并返回可操作错误。修正后聚焦35项通过。

## 回归边界

全量运行：763 passed, 14 failed, 3 skipped，1437.23秒。失败分布：旧project_iteration版本断言1项（已单独修正验证）；旧hermes_partner_explore名称相关dashboard2项；project_classifier上下文1项；shared_worker提交/意图测试4项；sprint36提交及后续流程6项。后两组在submit仍调用真实意图模型，旧FakeAgent仅设置在worker上，不能当作稳定离线回归。当前不宣称全量通过，不跳过这些失败来允许候选生产晋升。

第二次监督恢复：两个报告仍因模型猜错图表选择器失败；改为程序从完整实际文件生成并校验选项，LLM仅选择option_id与图注，避免猜数据路径/参数。02有17个真实可执行选项，03有16个。保留已发送文字与评估，只恢复report及其后续节点，未重做业务。02提前进入的collect/read_plan归档为中断尝试，未跑实验，不计完整自进化。新父Flow分别为`flow_895b076270c1484c`、`flow_bc7828b3ffe2492d`。两报告之后均真实生成并核验4张图，正在正文/事实审核。

监督独立验证：实际import生产`partner.runtime.action_execution.write_json`，仅/tmp独立状态，8线程×30次共240次，77次成功、163次FileNotFoundError，未修改生产；回执`state/acceptance/bounded_cycle_20260914/supervisor_live_writer_probe.json`。此为监督者证据，不冒充实例自身的实验。

## 交付完成后自进化阶段的修正（进行中）

两份最终PDF均为4页，并经独立页面查看；两个实例都取得`text_delivered=true`和`pdf_delivered=true`的渠道ACK。03报告路径为本Job工作根目录`项目进展报告.pdf`，02同理。正文仍可能有模型解释偏差，因此审计输入加入实际PDF正文与最终Markdown，不以先前模型accepted为事实保证。

- message_critic曾超时后从头重复事实审计；新增同Flow/node/输入指纹的检查点，重试复用已完成factcheck，修改稿仍须重审，不放宽400/180字与事实审核。
- 03单次audit prompt曾236257字符，API连续hard timeout。改为分栏有界视图：两个业务轮与报告各自保留终态、记忆状态/正文摘录、最终PDF全文、全部关联Event表、重点源码；原始sources/collect保持完整。实测audit输入约6万字符。保留原大prompt于`context_history/audit_before_budget.prompt.txt`，未伪称其成功。
- 02审查覆盖13方面，但counter提出补读visual_plan实现，design却仍在未读实现的条件下设计已存在的校验逻辑，并把说明文字/测试路径放入target_files。补充设计前机器按实际函数名读取完整函数及本地被调用函数，保存`target_source_probe.json`；target_files必须为精确可修改源码路径，一次结构纠正不改变证据要求。
- 两实例在freeze之前暂停，原设计归档`context_history/before_target_probe_design.json`，`source_revision.json`与Flow.recovery_history说明修改理由。仅重走design之后的段，不重做业务/交付/记忆，不修改已冻结基线（当时尚无freeze）。


### 冻结前继续发现的接口问题

- 新自进化图1.1增加三个有序Event：reconsider → sources_extra → design_confirm。仅当首设计没有可证实的改动/预期时再独立调查一次；不要求为了“每轮改代码”制造问题。旧1.0图留在历史版本表，已在途02继续旧图；03在暂停、无freeze的边界迁移，记录context_history/before_bounded_reconsideration/migration.json。
- 源码阅读计划可能返回仓库内绝对路径。原sources静默丢弃后错误称“已读取”。已改为resolve后验证仓库边界并归一为相对路径；有请求却无一可读时明确失败，不能以空源码进入设计。
- 02测试生成反复8192/16384 length截断。对已设计后的benchmark/candidate代码序列化禁用MiniMax-M3额外thinking，调查/反方/设计/独立审查仍用原推理。真实tests之后完整返回，但包含sys.modules伪Partner树与手写内部校验器，因此尚不能算可用复现。
- 审查输入补入真实目标函数，明确禁止内部机制副本；freeze禁止sys.modules替换，并要求所有expectation的test_name实际进入两臂选择，不能只声明而不执行。
- 131项聚焦回归通过；随后新增绝对路径/空读取拒绝/历史版本恢复测试，小组28项通过。全量旧失败不抹除，发布门未放宽。


## 最终验收：两个周期均停止

最终机器核验：`partner_workspace/state/acceptance/bounded_cycle_20260914/final_acceptance.json`。两Job均completed、suspended_flows为空；completion同时记录stopped=true、evolution_effective_attempt=true、delivery_verified=true。每Job恰有两个project_cycle_round，没有第三轮。全部活动Job为0。

| 项目 | 02 | 03 |
|---|---|---|
| Job | job_9ca31fa1242741de | job_b785a3a239384a21 |
| 最终自进化子Flow | flow_097a05243f254801 | flow_fd6cf12fb2014b50 |
| 项目轮次 | 两轮动作完成 | 第一轮完成；第二轮收尾超时，保留真实部分产物，未改写成功 |
| 交付 | 文字和4页PDF均实际ACK | 文字和4页PDF均实际ACK |
| 记忆 | lesson active；growth/habit candidate | lesson active；growth/habit candidate |
| 自查结论 | 修复旧visual_plan的冗长错误反馈与失败后的受约束选项路径 | 当前选项约束和有限重试已存在，验证后不重复改 |
| 正式验证 | baseline 50通过/4失败；候选54通过/0失败 | 冻结当前源码51通过/0失败，无虚构候选 |
| 预期效果 | 4项repair + 2项non_regression全部met | 3项真实行为预期全部验证 |
| 自动补丁应用 | 未应用：全量回归拒绝 | 未提出源码修改 |

02第二版候选的隔离实验为`experiment_35ec1f724aed407398ce3d7fed699d5a`。机器匹配相同测试/输入/回执，baseline有4个目标失败、0个环境错误，候选54项全部通过。baseline耗时14.30秒、候选9.46秒是本次总进程观测，不能当作统计显著性能收益。逐项预期在`evolution/compare_2.json`，补丁在`evolution/candidate_2.patch`，两臂日志与JUnit/回执在隔离实验目录。

候选发布前全量回归结果为766 passed、33 failed、3 skipped（368.77秒）；发布门返回rejected_full_regression。失败包括隔离快照未带入部分历史资料、仍依赖真实意图API的旧测试、旧项目名断言等，不能把33项都归因为候选，也不能说全量通过。未降低门槛；已核对生产presentation.py仍与冻结baseline相同，没有把shadow通过标作生产生效。

03的no_change设计由模型提出；最终测试真实读取临时JSON、真实调用visual_plan/_cycle_visual_plan/executable_choices/validate，仅mock外部LLM。验证零可执行选项时不调用LLM、5个非法选择后第二次合法选择成功、两个入口实际重试最多两次。没有用源码字符串计数证明行为。冻结验证连同两份相关回归共51项通过，compare_1=no_change_verified，real_experiment_executed=false、no_change_behavior_verified=true；无改动不伪装成候选改善。

### 必须保留的监督边界

这次并非全自动无干预成功。模型多次生成伪包/错误fixture，审查器也曾否定正确的Python绑定与预期baseline红灯，甚至建议降低token汇总要求。02两次自动测试修正仍未过审；监督者在freeze之前按原六项设计纠正来源ID、真实归一化路径和旧payload基准，保留原始否决后进行署名独立审查，未改任何冻结后的标准。03也由监督者把三项既定预期落实为真实文件/函数测试，再由实际冻结验证执行。所有监督修正都以supervisor_correction/reviewer标识，旧终态与原文件保存在context_history；没有冒充模型自己写对了测试。

最终源码新增了真实基线fixture预检、两次有界测试修正、所选函数依赖源码补读、由AST生成的mock绑定位置、测试哈希关联和原始模型输出留存，减少上述错误；138项聚焦验证通过，另对真实函数导入绑定进行了直接核验。后续普通周期仍可能被质量门拒绝，本试点不足以证明无人值守稳定。

交付后的自查及父Flow收尾不再额外生成“项目还在等待”的通知图，避免它占用同一worker并重复调用LLM。memory_update补齐content结构并从持久化检查点直接恢复；本次已封存的旧记忆不被回写。

### 已加载的入口与停止状态

`config/partner_config.json`中application.bounded_evolution_cycle现为instances=[02,03]、apply=true、action_seconds=600；仅对这些实例的新项目请求默认运行两轮后自进化，显式请求约束优先，配置自身不创建任务。本试点原请求仍是每轮300秒。02/03 Channel Host与共享worker已重载；01/04/05 Channel Host未重启。验收时无活动Job，不继续投递测试任务。

配置和重载回执位于验收目录的config_deployment.json、runtime_reload.json；人工恢复脚本保留在supervisor_scripts，仅供审计，不是每轮自动运行所需组件。
