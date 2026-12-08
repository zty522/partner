# Sprint 22：统一交互入口与双项目纵向验证

**状态**：已完成基础入口；证据质量与生产自进化转入 Sprint 23  
**日期**：2026-09-08

## 为什么先做这一阶段

Partner 的任务能力只有在真实用户能稳定进入、看懂过程、确认交付时才有产品意义。GUI、TUI、QQ 不是三套心智，而是同一 Event-first 运行时的三个表面。本 Sprint 先稳定入口，再用 02 和 04 两个真实项目检验“项目推进—外部主动学习—Partner 内部自进化”。Sprint 21 的多模态浏览器继续保留，但 Windows Edge 与持久登录态放在本 Sprint 最后。

## 工作流 A：GUI / TUI / QQ 统一入口

- [x] 新增 `partner.interfaces.messaging`，三个表面共用一份 inbox schema、message id 和响应匹配规则。
- [x] TUI 不再同时写 inbox 和 QQ history；历史只由真实运行时/通道写入。默认等待从 120 秒改为 900 秒，超时不再暗示后台任务失败；补齐 `/history`、`--timeout`、`--instance`。
- [x] GUI 使用用户选定的 workspace，不再悄悄回落到全局目录；“测试消息”走真实 Event 链，删除伪造机器人回复；首屏历史限定 80 条。
- [x] GUI 改为更平面、轻量的视觉层级，保留左侧导航、中部对话、右侧 Event 活动流的三区分工。
- [x] QQ 对长文做语义边界分段；只有平台 ACK 后才写 assistant history 和发送统计；`/帮助`与 `/status` 为即时指令。
- [x] 删除 QQ 对“推进/继续”的隐藏 `_force_run` 旁路；这类消息与 GUI/TUI 一样进 Event-first inbox。
- [x] `partner desktop` 成为真实 CLI 命令；wheel 纳入 `shells*` 与 `partner/state/*.py`，避免“源码仓库能用，安装包不能用”。

## 工作流 B：02 分子生成项目

验收不看“轮数”，而看完整依赖链与数值改善：候选生成 → 有效性/唯一性/性质分布 → 合成性基线 → 目标优化 → 误差/失败分析 → 新的可证伪方法 Candidate。每轮须有真实计算产物和 Receipt，不得以 PDF 本身代替科学进展。

本轮已观察到原生完成信号立即连续投递，并完成候选生成、多样性、合成性对照、目标优化和新的方法 Candidate 对照。首个 Candidate 因报告正文不足 700 字被诚实拒绝；补齐复算、否证和决策章节后真实生成并通过 PDF 门。

- [x] 新增 `molecular_method_candidate_benchmark`：LLM 形成主假设、反方假设和否证条件；机器在同一冻结数据、同一选择预算上执行 baseline/candidate。
- [x] 修复真实科学实验被通用审计误判 `missing_external_action`；被否证的方法仍是有效负证据，不再错误进入 Partner 自身故障学习。
- [x] 修复两个 Candidate arm 使用同一 action id、LLM 无视 preferred variant 导致重复跑同一方法：每个方法使用独立 strategy id，方法身份由运行时指定，LLM 只能解释和挑战。
- [x] 长期复验不再原样重跑同一输入；每轮保存确定性 `replicate_seed`，baseline/candidate 共享相同 80% 子样本，用于稳健性观察。
- [x] 修复“槽位列表没变，但实例已 `YIELD_SLOT`”时不再授权的死等；再入场按状态而非列表 diff 复位学习预算，并立即投递下一个项目 Event。
- [ ] 尚不能宣称自主发明任意分子生成生产代码；当前是受限方法 grammar 内的假设—执行—否证链，后续需以外部方法证据扩展 grammar 后再做隔离代码 Candidate。

## 工作流 C：04 GitHub + 论文主动学习

- [x] 动作池从“一个外部学习 + 三个固定报告模板”收紧为四个互补的 `external_knowledge_scout` 方向，固定报告不再占用生产轮次。
- [x] GitHub 改为按 updated 搜索并随持久历史翻页；论文后端使用真实 LLM query、时间排序和持久 offset，不再反复一个结果页。
- [x] 生产连续成功三轮：每轮新增真实 GitHub 仓库、论文/PDF、本地 insight 和三次 LLM 关键判断；QQ 均只发送最终 PDF。
- [x] Receipt 从 Event typed result 提取仓库名、论文标题、真实读取文件数/PDF 页数和证据路径，修复两轮不同知识被同一模板句误判 `repeated_findings`。
- [x] LLM 选题首答无终端 JSON 时只做一次有界 reduction；不再静默回退到固定查询。论文深 offset 耗尽时回到第一页扩大查询，同时继续使用 seen URL 去重。
- [x] `papers=0` 诚实进入 Partner 失败诊断；后续修复为新代码与已知论文的显式记忆巩固也可完成交叉验证，但 `novel_source_pairs=0` 且 `reinforced_source_pairs=1`，不冒充全新证据。
- [ ] 外部知识转为生产代码仍需单独的 adoption Candidate 匹配实验；“读过、总结过”不等于“已经改进 Partner”。

## 工作流 D：终态文案与可观察性

原生项目任务虽然会在终态后立即续跑，但旧文案仍显示“未自动启动下一轮”。已改为显示原生运行器的实际 transition；手动任务仍明确停止等待用户，两者不再混用。

## 工作流 E：Windows Edge（最后执行）

- [x] 可见浏览器优先启动本地 Windows Microsoft Edge，而非 WSL Google Chromium。
- [x] 使用 `partner_workspace/browser_profiles/windows_edge/shared_partner` 这一 Partner 专用共享持久 profile，让实例复用一次登录；不触碰用户日常 Edge profile，不读取、复制或上传凭据。
- [x] WSL 与 Windows 通过 workspace 内原子文件队列交换 Event，不依赖本机 CDP 端口、WSL 回环转发或防火墙例外。Windows broker 位于正式 `partner.v2` 包内。
- [x] 跨两个独立 Python 进程验证同一页不重置：小红书 URL/标题保持，DOM 文本 1834 字符，可见截图非空白页。
- [x] 修复受限探针无法连接 user systemd 时误删活 socket；只有确认旧 unit 已停止才可替换 worker。

用户已在该专用 Edge 窗口完成首次登录；Sprint 23 本地 DOM 证据确认登录信号。远程视觉截图仍需单独隐私授权，未在本轮暗中执行。

## 回归基线

- 定向：最新相关集合 97 passed。
- 全仓：993 passed, 2 warnings, 0 failed（3.13 生产 Conda Python）。
- wheel 清单验证已确认 GUI/TUI/QQ 与 `partner.state` 源文件入包；当前未在离线环境重装 wheel。
