# Sprint 41：v5 开放泛化与复现研究层

日期：2026-10-04

## 完成内容

1. 新增 `v5_open_generalization_study_v1` 与 19 节点 `v5_research_study` Flow。
2. 冻结 H1–H4、四项目真实产物、八臂消融、20 条来源、30 条历史失败、保持 checkpoint 与外部验证门。
3. 新增真实 LLM 无来源/有来源 matched 选择，模型不接触 sealed metric。
4. 新增分领域 raw effect、跨领域有界归一化 effect、bootstrap CI、负迁移率和包含模型延迟的成本效果前沿。
5. 新增人工双盲包、Cohen kappa 计算、跨机器/跨日期回执审计；缺证据时保持 pending。
6. 新增浅绿色研究型网页、PDF、机器结果、checksums 和一键复现包。
7. 修复 benchmark 父 Flow 的协议隔离边界，使 v5 Study 保留冻结契约，受试子流继续看不到隐藏评价器。

## 真实运行

- Job：`job_cbfe0d33c7834941`
- Study：`v5_cf8917481fef0ea8`
- 结果：19/19 Event 完成，32/32 arm 终态，机器硬门全部通过。
- Qwen：`qwen3.8-flash`，无来源与有来源各一次真实模型调用。
- 项目：年龄预测、OmpA 分子生成、医学图像分割、MOG 多组学。
- 结果：3/4 项目因来源消费改变选择并改善冻结指标；OmpA single-turn 已选中同一候选，因此增益为 0；负迁移为 0。
- 裁决：`machine_complete_external_validation_pending`。

## 未伪造的外部条件

两名真实人工标注、跨机器和跨日期回执尚未产生，论文级 `publication_claim_ready=false`。Jev 没有在本轮执行，world-model arm 为 direction-only shadow。
