# Partner 01–05 三小时持续运行结果审查

日期：2026-10-04  
运行清单：`partner_workspace/state/acceptance/five_instance_three_hour_20261004/run_manifest.json`

## 总体判定

本轮证明了 deadline 驱动的 Event/Flow 可以持续调度并在最终进入报告、自进化和消息链，但没有证明 Partner 能长期有效推进项目。五个 Job 共运行 80 个项目轮；多数 `project.action_execute` 没有执行成功，主动学习子 Flow 为 0，唯一嵌入 benchmark 无效，自进化没有生产晋升。01 的父 Job 标为 completed；02–05 因最终交付 ACK 没有被父 Flow 及时确认而标为 failed，尽管其最终 QQ 文件后来均取得 HTTP 200 平台回执。

## 汇总

| 实例 | Job | 墙钟时长 | 项目轮 | execute 成功/失败 | 有效项目产物 | 主动学习子 Flow | 终态 |
|---|---|---:|---:|---:|---:|---:|---|
| 01 | `job_ee289030656941ac` | 196.5 min | 21 | 3 / 18 | 0 | 0 | completed |
| 02 | `job_a192d33e710c4e82` | 177.3 min | 17 | 5 / 11，另 1 轮前置失败 | 0；仅 benchmark 边界元数据 | 0 | failed |
| 03 | `job_9bdef69331f147c0` | 203.2 min | 14 | 3 / 11 | 轨迹格式诊断；无科学分析表或图 | 0 | failed |
| 04 | `job_969e5de2a2024163` | 207.0 min | 12 | 3 / 9 | 0 | 0 | failed |
| 05 | `job_be5260ad99a64c23` | 222.8 min | 16 | 0 / 16 | 0 | 0 | failed |

`execute 成功` 是运行时原始标记。进一步审查发现，多数所谓成功轮只把 `execution_contract.json` 当作业务产物，因此表中的“有效项目产物”按研究任务重新裁决后更低。

## 根因

### 1. 当前 Job 被误判为跨 Job

`action_execution.execute` 从提示词中读取当前 Job ID 时使用了过宽正则，实际取到 `job_xxx。需要记录…`；命令路径中的 Job ID 是正确的 `job_xxx`，两者不相等。安全守卫因此将本 Event 自己的工作目录反复列入 `forbidden_foreign`，拒绝命令执行。

05 首轮 checkpoint 明确记录了十余次同类拒绝，目标路径均属于 `job_be5260ad99a64c23` 自身。这个缺陷直接解释了高频的：

- `action produced no executable commands after bounded feedback`；
- `action model-turn budget exhausted`；
- `action model returned no executable response`。

### 2. 失败后仍按 deadline 不断创建新轮

期限模式成功取消了固定轮数上限，但当前守卫把“继续运行”实现成失败后不断换措辞重试。它没有在同一机制失败达到阈值后切换执行策略或进入结构化诊断 Event。80 轮中只有少量真实命令回执，大量轮次的信息增益只是“再次定位到运行时失败”。

### 3. 业务增量判定污染

`project.action_execute` 会把运行审计文件 `execution_contract.json` 纳入 artifact checks。于是没有领域结果的轮次也可能得到 `business_delta=true` 和 `verified=true`。这会误导 Settlement、报告和后续记忆。

### 4. 主动学习没有被真正触发

五个 Job 的 `learning_after_*.json` 数量均为 0。04 虽然专门要求主动学习，仍只运行普通项目轮；不存在 source-bound handoff，也不存在 downstream matched comparison。04 最终 QQ 消息所称“主动学习与下游消费已完成”与报告中“12 轮均为 not_applicable”矛盾。

### 5. Benchmark 未执行出指标

02 的 `pk_target_feature_v1` 被确定性 Settlement 判为 `invalid`：

- baseline/candidate 都缺 CP4、CP5、CP6；
- baseline/candidate metric 均为 `null`；
- paired sample count 为 0；
- bootstrap 为 0；
-硬 guardrail 未通过。

这次 benchmark 做到了 fail-closed，没有伪造 RMSE 改善，但没有完成真实实验。

### 6. 自进化发现问题但没有形成有效改进

五个实例都优先选中了同一个问题：`events.jsonl` 重复嵌套上下文导致日志膨胀。对应日志分别约 12.7–26.4 MiB。01–04 的实验没有形成有效 matched cases；05 运行两次候选，第二次回归通过但目标缺陷未修复，最终正确拒绝。所有运行均为 `production_effective=false`。

### 7. 最终交付 ACK 状态有竞态

02–05 的最终 QQ `.sent` 文件真实存在并带 HTTP 200 平台消息 ID，但父 Flow 没有生成 `final_ack.json`，最终以 `required project/report/final delivery chain was not verified` 失败。这是 ACK 观察/文件名或轮询时序缺陷，不是 QQ 平台未发送。

### 8. 收尾时间不可控

01、03、04、05 分别超过 deadline 16.5、23.2、26.9、42.7 分钟；只有 02 在 deadline 前约 2.8 分钟结束。预留 600 秒不足以覆盖报告、自进化实验和 ACK 等待，且父 Flow 没有对收尾阶段实施硬截止或降级策略。

## 各实例结果

### 01

没有生成要求的结构化评分表。21 轮中 18 轮执行失败。PDF 如实写明产物为 0 和 fabrication 标记，但标题错误地引入“RMSE 对比”，图表只是 checkpoint 的 `elapsed_seconds` 分布，对内容研究没有解释价值。

### 02

第一轮建立了 benchmark 输入边界；后续未完成真实 OmpA 项目推进。冻结 benchmark 正确判为 invalid。PDF 清楚列出 CP4–CP6 缺失和 RMSE 为 null，是四份报告中事实边界最清楚的一份。

### 03

实际新增信息是定位 `.nc` 文件并确认其签名/格式不可读；系统没有转向已有 PDB/PRMTOP 建立静态替代基线，后续 10 轮左右主要空转。PDF 没有研究型数值表或相互作用图。

### 04

主动学习主目标完全没有发生。不存在 handoff、来源消费或 matched comparison。PDF 自己承认所有 learning effect 均为 not applicable；最终消息却声称完成，说明最终事实聚合仍可跨组件矛盾。

### 05

16 个项目 execute 全部失败，没有项目阶段代码修改。后置自进化 Flow 的确冻结并测试了日志压缩候选，最终因目标测试未修复而拒绝，没有污染生产代码；这是正确的安全行为。报告 visual plan 因无 source-bound 图选项失败，因此没有 PDF。

## 报告与消息

- 01–04 PDF 均成功通过 QQ 发送，05 无 PDF。
- PDF 排版可读，但内容仍偏运行故障；图表多为命令耗时/索引分布，而非领域结果。
- 生命周期消息数量充足，容易形成“系统一直在工作”的观感，却不能代表有效推进。
- Web API 可以读取五个 Job、Flow 和 Event 详情。

## 下一轮进入条件

不应立即再跑三小时。至少先修复并针对性验收：

1. 当前 Job 路径误判；
2. 审计文件不得形成业务增量；
3. 连续同机制失败后的停止/切换策略；
4. 显式主动学习任务必须路由到 active-learning child Flow，并以 downstream evidence 结算；
5. benchmark arm 的 CP4–CP6 执行与回收；
6. 已存在 `.sent` 的 final ACK 重认领；
7. deadline 收尾预算与硬截止；
8. 报告图表必须来自领域指标，禁止用命令耗时填充“真实结果图”。

修完后先跑 20–30 分钟的 02、04、05 三项定向验收。只有三项都出现真实业务产物、04 有 active-learning child、02 benchmark 有非空配对指标、05 有有效 baseline/candidate，才值得再次做五实例三小时测试。
