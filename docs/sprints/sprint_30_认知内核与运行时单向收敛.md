# Sprint 31：认知内核与运行时单向收敛

状态：Implemented / bounded production acceptance passed / long-term maturity not claimed  
日期：2026-09-10

## 为什么做这一轮

系统收敛审计发现，Partner 不是没有领域执行能力，而是成功语义、状态账本、继续执行者和学习触发彼此冲突。17:33–21:03 的真实窗口消耗 125 次 MiniMax、246,946 tokens，却把 35 个项目动作全部归约为失败。主要原因是后台按策略不通知 QQ，却仍被旧渠道 ACK 合同判成执行失败，随后错误触发 Partner 自进化。

本 Sprint 不以新增 Event 数、PDF 数或模型 token 作为完成标准，而以“一条真实工作能否被正确理解、执行、验证、归约、承接”为标准。

## 收敛结果

- [x] 四维完成契约：`execution / verification / notification / publication` 正交记录；`work_accepted` 是唯一终态判断。后台安静不等于失败，渠道成功也不等于生产生效。
- [x] 删除 `delivery_only_failure_accepted` 旁路。普通手动文件任务仍必须获得真实渠道 ACK；原生后台 Event 以真实非空归档作为本地观察。
- [x] Application Job、Task、Receipt 和 Event Fabric 通过 WorkItem/Job/Task 引用单向投影；前端展示 WorkItem、继续执行者和四维结果。
- [x] 唯一 continuation owner 固定为 `work_item_runtime_v1`；旧 continuation Events 默认关闭。显式未读工作可以唤醒 BLOCKED，但没有新工作时不得伪唤醒。
- [x] 生产入口硬封锁：supervisor 发现 legacy continuation 开关时直接拒绝启动；04 的旧环境变量 learn-trigger poller 退出生产入口；3 个历史 Campaign systemd 实例取消登录自启。
- [x] 修复 supervisor 在当前 Task 尚未归约时抢先播种下一轮的竞态；存在 pending Task 时禁止 autonomous reseed。
- [x] GUI/TUI/QQ Application 原生项目请求统一附带 `instance_native/project` 合同，并在 transport 清洗后恢复可信 `project_id`。
- [x] 桌面 inbox 改为 append-only 恢复日志：消息只有在 USER_MESSAGE 路由完成后才写 seen ACK；进程重启前仅进入内存队列的消息不再被静默删除。
- [x] 认知链固定为观察、反方阅读、综合选择三种独立 LLM 角色；某个中间角色返回坏 JSON 时保留为结构化未知并继续综合，不提前退化为机械选择。
- [x] 02/04/05 三条有界黄金链分别验收项目实验、外部主动学习和 Partner 自进化，不相互冒充。
- [x] 02 单实例真实 Application 生产验收通过；服务在验收后停止，未开启无界长跑。
- [x] Studio 默认项目时间线隐藏 `acceptance_run` 验收噪声但保留审计入口；领域结果使用中文业务结论，不展示本地绝对路径。离屏真实渲染已通过。

## 真实验收证据

### 有界黄金链

- `20260910_215711`：02、04 均 completed。02 产生 7 个分子实验产物；04 产生 4 个外部学习产物。每条均有至少三次独立 LLM 审议。
- `20260910_221116`：05 completed，产生 4 个自进化 Candidate/验证产物，生产未自动生效。
- `20260910_232209`：受限测试进程无法解析 MiniMax 域名，三条链均诚实失败；该失败不覆盖前两份通过证据，也不被本地回退冒充成功。联网重跑因外部数据发送审批未获准而没有绕过执行。

### 02 真实生产 Job

- Job：`job_8a3fa6ff6b6146b5`，最终 `completed`。
- Task：`a4639daa-a064-4e0d-b6b8-3346a5a93f41`，最终 `done`。
- Receipt：`receipt_108c3e4db55f`。
- Evidence bundle：`share/evidence/molecular_generation/manual/a4639daa-a064-4e0d-b6b8-3346a5a93f41/`。
- 结果：真实执行 MaxMin fingerprint 候选，产生 CSV、JSON、两张真实项目图、中文 MD/PDF 和持久数据；PDF 252,794 bytes。
- 业务结论：候选没有击败冻结基线，Reward `-0.1`，`candidate_improved=0`；多样性增加 `0.152964`，平均 QED 下降 `0.035802`，scaffold 无增量。它是有效负实验，不是系统失败，也不授予生产晋升。
- 四维终态：execution=succeeded、verification=accepted、notification=skipped_by_policy、publication=not_requested、work_accepted=true。

## 审计中发现并修复的真实故障链

1. BLOCKED 状态使显式新 Job 饥饿。
2. current Task 仍在运行时 supervisor 重复播种 autonomous 工作。
3. Application 请求没有稳定进入 native route。
4. transport 清洗丢失 `project_id`。
5. `HarnessStep.params` 实际字段名错误，应为 `parameters`。
6. 后台真实产物被旧 delivery ACK 规则判失败。
7. `record_iteration` 又独立重算一次相反的 delivery 规则。
8. legacy learning projection 在成功后仍写“任务失败并进入主动学习”。
9. desktop inbox 在只进入内存队列时就清空并记 seen，重启可丢 Job。

所有历史失败均保留；没有倒填或改写旧 Job/Task/trajectory。

## 当前边界

- 已证明的是三条有界黄金链和一个 02 真实生产 WorkItem，不是五项目长期成熟。
- 04 已证明外部证据获取与学习产物链；尚未证明每次学习都带来下游业务 uplift。
- 05 已证明受限 Candidate/验证链；尚未证明生产激活后的跨任务持续改善。
- 01/03 本 Sprint 未做新的同等级生产 canary；多模态与 MD 的既有证据仍按各自 ADR 解释。
- 旧 Campaign/Research Loop/cron 只被禁止拥有生产 continuation，代码尚未物理删除；删除需单独引用审计。
- `partner-instance-native.service` 当前为 `linked + inactive`：可由 `partner_control.py switch ...` 显式启动，但不会随用户登录自动长跑。
- GUI 的统一投影与真实离屏渲染已通过机器验收；最终视觉偏好仍属于用户主观验收，而非运行正确性证明。

## 最终工程验收

- Event Fabric 四本哈希链通过：events 637、summaries 313、selections 144、work_items 154（验收快照）。
- Partner Studio 最终渲染：`state/frontend_acceptance/sprint31_partner_studio_final.png`。默认页面可区分项目推进、调度判断、知识增量和系统改进，02 负实验明确显示候选未优于基线、不晋升。
- 最终全仓回归：`1095 passed, 2 warnings in 162.91s`；`git diff --check` 通过。

## 下一阶段进入条件

只有在不同 WorkItem 上连续看到“先前 LearningObservation 改变下一动作，并在同预算业务指标上优于基线”，才可称持续改善。扩大到五实例前，按 02 → 04 → 05 → 03 → 01 顺序逐一做真实生产 WorkItem；任何负实验都应转向或停止，而不是默认修改 Partner。
