# ADR 0076：统一交互表面与双项目纵向验证

**状态**：Accepted / Implemented，02/04 生产纵向与 Windows Edge 会话路径通过  
**日期**：2026-09-08

## 决策

1. GUI、TUI、QQ 仅负责输入、显示与通道交付，不拥有第二套项目运行器。任务语言统一写入 `desktop_inbox.jsonl`，由 Event-first 核心处理。
2. 输入接收与输出交付分开记录。不允许表面伪造 assistant 结果；QQ 只在 API ACK 后记为已发。
3. 长任务的 UI 等待超时不等于任务终态。运行结果以 Task/Receipt/Delivery 为准。
4. 当前生产只聚焦 02 分子生成与 04 外部研究，以降低同时变量；这是验证范围，不是把调度器重新设为永久固定双槽。
5. 04 的外部主动学习必须使用 LLM 选知识缺口、选源、做证据综合；程序负责搜索、翻页、下载、hash、去重与范围记录。两者均不能单独声明“学会”。
6. Sprint 21 的多模态 Event 不回退；可见模式使用本地 Windows Edge 与 Partner 专用共享持久 profile，以复用一次人工登录。WSL/Windows 间使用原子文件队列，避免 CDP 端口、防火墙和回环地址差异。
7. 新颖性与记忆巩固分账：04 可以用新代码重读已知论文做交叉验证，但必须写 `reinforced_source_pairs`，不得计入 `novel_source_pairs`。

## 参考与独立性

交互层参考 Open WebUI 的紧凑对话密度、LibreChat 的活动阶段/可恢复任务、Codex TUI 的快捷键与任务状态可观察性、OpenClaw 的多通道思路。本轮未复制其源码；Partner 保留 Event、Receipt、三账本和真实交付硬门作为根基。

## 禁止回归

- 不得恢复 QQ `_force_run` 或任何不写 Event/Task/Receipt 的“继续”捷径。
- 不得将“投递 inbox”、“UI 显示”、“生成 PDF”当作业务成功。
- 不得在没有平台 ACK 时写“QQ 发送成功”。
- 不得因为 UI 超时而终止仍在后台运行的真实 Task。
- 不得让 04 在固定的热门首页耗尽后把 `0/0` 误解为外部无知识可学。
- 不得把不同 Event 的 typed result 压成同一句模板 Finding；Receipt 必须保留可比较的业务事实。
- 不得让 LLM 改写机器已经选择的 Candidate arm；LLM 提假设，运行时保持匹配实验身份。
- 不得仅在 scheduler `active_slots` 列表变化时复位 `YIELD_SLOT`；同一列表的再入场也必须投递新的有界动作。

## 证据

- 定向回归：最新相关集合 97 passed。
- 全仓回归：993 passed, 2 warnings, 0 failed。
- 02 生产历史显示 Receipt 终态后立即出现下一条 `source=instance_native` 输入，旧的“未自动启动”只是错误文案。
- 04 生产历史显示 `04_adapter_contract` 重复生成和 `external_knowledge_scout: novel repos=0, papers=0`，为本轮动作池与检索修改的直接负证据。
- 04 Task `1d39f4f4-04fd-4abf-9b17-995f9bb7561c` 真实获取 `bradeGithub/DSH-Plugins-Marketplace` 和论文 *First Things First*，读取 2 个仓库文件和 PDF 前 8 页；Receipt `receipt_a6a8bab45744` 保留上述 typed facts，未再触发模板重复误判。
- 02 Task `520766a4-19d7-4bc7-9211-d3dd3dc4fec4` 与后续轮真实执行同数据方法对照并完成 QQ PDF ACK；负方法结果保留为 falsified 证据，不再被误归类为缺少真实动作。
- Windows Edge 实验返回 `browser_backend=windows_edge_playwright`、HTTP 200 和小红书真实标题；第二个独立进程仍读到相同 URL 与 1834 字符 DOM，截图证明非 `about:blank`。
- 02 曾停在 `YIELD_SLOT` 但调度列表仍为 `[04,02]`；修复后重启立即投递 `native_02_d72bf7def4db48c0`，真实完成新的 goal-optimization 产物和 QQ PDF ACK，然后继续后续项目/学习转移。
