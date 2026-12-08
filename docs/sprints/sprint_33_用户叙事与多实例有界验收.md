# Sprint 34：用户叙事与多实例有界验收

状态：核心验收通过（02、03、04 已通过；01、05 未在本轮做同等级在线验收）  
日期：2026-09-11

## 目标

把“后台实际做了什么”投影为用户能理解、且不改变机器真值的消息与领域报告；随后用不同实例的真实有界任务检验项目推进、外部主动学习和 Partner 自进化，不用 PDF 发送成功替代业务验收。

## 这一轮要解决的问题

1. Application Job 曾在 Receipt 和归档完成前发送泛化终态，真正的结果与 PDF 随后变得不可见。
2. 项目、外部主动学习和自进化共用泛化消息，用户无法判断本轮属于哪条链、得到什么结论。
3. 显式 baseline/candidate 请求可能被历史策略分数改写为廉价 smoke Event。
4. LLM 生成的 `project_hint` 可覆盖明确实例入口，导致 03 任务误投 05。
5. QQ 交付在 OpenID 无效时每 5 秒重试旧 PDF，形成重复噪声。
6. 04 能复用历史 adoption context，却可能在没有本轮源码深读、没有新 Candidate、没有 PDF 时宣告“项目完成”。

## 实施合同

- 消息以 Job 的完整 Event 旅程为输入，分别标记项目实验、外部主动学习、Partner 自进化、失败与等待。
- 领域消息必须包含：做了什么、关键数值/主张、业务或知识判断、证据边界、下一项具体动作。
- QQ 每个里程碑最多发送一份中文命名 PDF；只有渠道 ACK 后写入对话账本。
- Application 只有在最终治理 Receipt、四维终态以及 native owner 对同一 Task 的消费全部完成后才能通知。
- 显式用户 causal contract 优先于 UCB/LLM 动作选择；LLM 可丰富意图，不能改变明确项目或实例路由。
- 失败交付使用 30/120/600/1800/3600 秒退避；五次后保留 `.blocked` 等待显式重驱，不热循环。

## 真实验收

### 02 分子项目

- Job `job_b292a969df7b4e73`，Task `d7f7250d-b910-4113-b2c8-fe8fb424ade4`。
- 真实 RDKit、同输入双臂、各 2000 次 bootstrap。
- 点估计：骨架 `5→7`，指纹多样性 `+0.0370`，QED `-0.0290`，SA `+0.0581`；四项期望方向区间门 `0/4`，不晋升。
- QQ 发送一条自然中文纠正消息和一份中文 PDF，均有 ACK。

### 03 分子动力学数值项目

- 首轮暴露显式请求被降级为 `03_md_integrator_smoke`，该轮不计通过。
- 修正路由后 Job `job_eccfc411b4334a85`、Task `312cf8d4-6476-438d-a25d-0ef99302189a` 运行 8 次数值实验，在 4 个相同时间步比较 symplectic Euler baseline 与 velocity-Verlet candidate。
- candidate 平均减少绝对末态能量漂移 `0.0148437`，配对 bootstrap 95% 区间 `[0.0038352, 0.0310933]`。
- 只支持进入真实小分子体系 canary，`production_effective=false`；无量纲谐振子不等同于真实分子力场。
- QQ 自然语言终态和唯一中文 PDF 已取得 ACK。

### 04 外部主动学习

- 旧 Job `job_bd8300bafb564bb7` 只生成 adoption context，虽然消费了两条历史源码证据，但没有本轮深读、没有新 Candidate、没有 PDF；判为不通过。
- 新增 `04_harness_source_candidate` Event：同轮读取 Hermes `context_compressor.py` 与 `turn_context.py`，保存哈希与行号，再调用 LLM 区分源码事实、Partner 推断、反例和 shadow Candidate。
- 首轮修正版暴露三项真实故障：重启 orphan 覆盖更新的成功 Receipt、源码行号校验漏导入 `re`、外部语义调用的 60 秒超时不足；均未绕过，逐项修复并 redrive。
- 最终 Job `job_b616a8b8f09b4f8b`、Task `a3f6801d-56f7-4ff6-9bdd-79a29a3ae94f` 真实读取 2 个源码文件，形成 4 条“事实+行号+反例边界”，提出 `summary_reference_only_prefix` shadow Candidate。
- 报告启用 evidence-bound LLM 编辑，但机器字段优先；PDF 从重复的 5 页收敛为 3 页，专属图真实显示 `2→4→1→0`，最后的 0 明确表示 matched test 尚未执行。
- QQ 最终消息与唯一中文 PDF 均获 ACK；消息明确分为“学到什么、为何有用、没证明什么、下一步”。本轮 `production_effective=false`。

## 本轮新增机制修复

- Application terminal 不再按文件 mtime 选 Task，而按 Receipt iteration、验真终态和时间排序；redrive 后的成功不会被旧 orphan 覆盖。
- WAITING 或“有界 Job 已完成”的 BLOCKED owner 都可收敛终态，避免真实产物永远停在 `running`。
- QQ 投递轮询移除局部 `import time` 造成的作用域遮蔽；退避、阻塞与 ACK 账本已有聚焦回归。
- 只读分析、文件名和报告格式不再被 LLM 制造成“必须人工澄清”；澄清只保留给删除、支付、凭据、公开发布或生产写入等真实授权边界。
- 显式 04 源码 Event 和 05 Event 合同盘点请求跳过通用动作发明委员会，避免多次高成本 LLM 选择最终被确定性路由覆盖；Event 内语义审议和报告编辑仍真实调用 LLM。
- 源码学习 Candidate 拒绝 `snake_case`、`todo` 等占位 ID；每条 claim 必须绑定读入行号且含独立反例审议。

## 仍未证明

- 03 尚未在真实分子体系验证积分器结论。
- 04 即使形成 shadow Candidate，也要经下游 matched uplift 才能称为成熟主动学习。
- 05 尚未在本轮证明自动发明的生产代码 Candidate 带来激活后业务改善。
- 01 尚未在本轮复验后台 Edge 截图与内容项目承接。
- 本 Sprint 是多实例有界验收，不代表长期自动运行已经成熟。

## 退出条件

02/03/04 的消息、PDF、机器证据与 QQ ACK 已闭合。全仓回归通过后结束本 Sprint；01/05 保留为下一轮独立入口，不能用前三个实例的成功替代其验收。
