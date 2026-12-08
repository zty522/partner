# 设计基线变更记录

## v1.1.0 · 2026-09-27

- standard 消息样例从 12 条扩展为 15 条，明确展示 Project Round 1、主动学习、Round 2 设计、Round 2 执行、Benchmark、自进化 Attempt 1 失败分析和 Attempt 2 结算。
- 网页报告改为浅绿色/白色阅读主题，并增加完整 Event/Flow 图和 Iteration Ledger。
- PDF 从原八页稀疏版本重做为七页报告：六页 A4 纵向内容加一页 A4 横向完整 Event/Flow 图；结论、迭代、学习、Benchmark、自进化、消息、交付和验收分别成章。
- 新增可复现 Event/Flow 图源码、PNG 和 SVG。AI schematic provider 返回 403 后使用确定性矢量生成方式完成，没有把失败产物当最终图。
