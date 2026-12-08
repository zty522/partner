# ADR 0084：Report v4 必须展示项目对象与真实操作证据

**状态**：Accepted / production canary passed / longitudinal observation pending  
**日期**：2026-09-09

## 决策

Partner 不再用一张通用指标柱状图充当所有项目的“可视化”。报告可视化必须由领域 Event 根据本轮机器证据生成，并回答项目本身的问题：

- 01 内容/网页：真实 Edge 截图、页面标题、URL、登录信号、DOM/视觉一致性、操作时间线与安全边界；
- 02 分子生成：真实 canonical SMILES 的二维结构、逐分子指标；对接时保存 Vina pose，以 pocket 与 pose 原子坐标绘制三维图；
- 03 分子动力学：逐步 trajectory、能量漂移与参数稳定性，不画脱离轨迹的汇总装饰图；
- 04 主动学习：外部源码/论文 → trajectory → typed adoption context → 后续动作检查；
- 05 自进化：Issue/Episode → 最小 Candidate → 隔离验证 → 业务 canary → critic → promotion/rollback。

PDF 公共层升级为 `report_v4_domain_evidence`：嵌入中文字体、领域配色、标题卡、结论卡、图题、表格、页眉页码。内容结构由领域 Event 决定，不由 PDF 层强制套同一模板。

代码提供可选的 evidence-bound LLM 编辑调用：模型只决定哪些真实结果值得解释以及如何讲清，机器 Event 仍独占指标、文件、终态和晋升真值。LLM 输出必须分开“观察、解释、反证、未知、下一实验”；无效 JSON 或网络失败回退确定性正文。生产默认关闭该报告用途，直到用户单独授权将不可逆脱敏项目结果用于报告叙事；项目推理、主动学习和 Candidate critic 的既有模型调用不受影响。

## 浏览器截图门

浏览器截图不是“文件存在即成功”。每张图必须通过尺寸、亮度方差和动态范围检查；黑屏/低信息截图最多重试三次，仍失败则终态为 `screenshot_quality_failed`，不得调用视觉模型、不得写入 PDF、不得宣告视觉观察完成。

已登录页面默认只在本地 PDF 嵌图，未经 `external_vision_authorized=true` 不把截图发送外部视觉模型。DOM 可作隐私降级证据，但报告必须明确写为 DOM-only，不能冒充视觉模型描述。

## 实证

- 真实 Windows Edge 小红书 canary：1280×800、401120 bytes、亮度均值 222.770、标准差 59.796、动态范围 255，首轮通过质量门；登录态由确定性信号判为 authenticated，截图未发送外部模型；生成 2 页、1 图、610046-byte PDF。
- 真实 02 Vina canary：同一输入与固定 1BVR pocket，各 2 个分子；保存 4 个 pose。PDF 嵌入二维分子结构、真实 pocket–pose 坐标图和分数图。Candidate-baseline 为 -0.9495 kcal/mol；只记单 pocket 计算证据，不记药效或合成成功。
- 黑屏 fixture 回归要求三次有界重试后拒绝，且视觉模型调用次数为 0。

## 非结论

Report v4 改善的是可读性、证据密度和可审计性，不证明长期项目改善、主动学习成熟或 Partner 自进化成熟。接下来可恢复实例连续运行，但 Sprint 27 仍须用 matched downstream uplift 与 post-activation uplift 关闭最后两道成熟门。

## 防回退

1. PDF 有图不等于图有用；图必须绑定本轮领域对象和机器 sidecar。
2. 02 docking 必须有保存的 pose；只有平均分柱状图不合格。
3. 浏览器黑屏或旧截图不得进入报告。
4. QQ 有 PDF 时只发送 PDF；PNG/JSON/MD 留本地核验。
5. LLM 负责叙事与假设，不负责篡改终态、Reward 或 production effectiveness。
