# 自进化、世界模型与 Agent 研究趋势（Nature 系列 + arXiv 预印本，2025—2026）

> 日期：2026-09-18
> 数据来源：Crossref + Semantic Scholar + OpenAlex（Nature 系列 26 篇）+ arXiv API（预印本 30 篇），全部真实检索
> 文献位置：`external/literature/discovered/`
>   - Nature 系列：DOI 下划线命名（`10.1038_s41586-026-10652-y.md`）
>   - arXiv 预印本：arXiv ID 命名（`2609.16697.md`）

## 总览

把 Nature 系列期刊和 arXiv 预印本放在一起看，最清晰的结论是：**预印本领先正刊约 6—12 个月，且三个主题正在收敛成一个**——"agentic 科学发现"（agent 自主接管科学工作流）是 Nature 的落点，而支撑它的"世界模型 + 递归自我改进（RSI）+ 主动学习"是 arXiv 正在爆发的前沿。

三个主题的现状：
- **自进化**：Nature 上已有实证机制（DeepMind 自主发现 RL 算法、LM feedback 自我优化、可塑性损失），arXiv 上"递归自我改进（RSI）"已成独立子领域（有综述、有基准 PAST-Bench、有安全研究）。
- **世界模型**：Nature 上几乎空白（只有"数字孪生→agentic"的雏形），arXiv 上 2026 年 8—9 月密集爆发，且正从"生成视频"走向"可行动、可规划"。
- **主动学习**：Nature 上体现在 agent 的"自主发现"能力，arXiv 上从传统"标注样本选择"走向"LLM-in-the-loop 自主知识获取"。

## 趋势一：自进化 → 递归自我改进（RSI）成为独立子领域

arXiv 综述 "Recursive Self-Improvement in AI: From Bounded Self-Refinement to Autonomous Research Loops"（`2607.07663`）给出了清晰图景：AI 系统越来越多参与自身改进——修订输出、部署中适配 harness、用自生成数据训练、乃至自己进行 AI 研究。词汇已经统一（self-refine / self-reward / self-evolve）。

但关键转折是**从"声称自我改进"转向"验证是否真的改进"**：

- "The Last AI Built by Humans"（`2609.11873`）用 Headroom-Closed Index (HCI) 揭示：很多所谓"自我改进"只是表面变化，没有真正的能力提升。
- PAST-Bench（`2608.04003`）专门 benchmark "递归自我改进的基础"。
- 安全与可恢复性成为配套：EvoUndo（`2608.28363`，可恢复性约束的自进化）、"Auditing Harness Tampering in Self-Improving Agents"（`2609.00069`）。

**这与 Partner 方案 H1/H4 完全同构**：H1（结构化干预 vs 普通反思）对应 RSI 的"有反馈、有对照、可验证"，H4（防错误晋升）对应 HCI 揭示的"假改进"问题。

Nature 侧的实证锚点（上一轮已写入）：
- Discovering SOTA RL algorithms（`s41586-025-09761-x`，DeepMind 自主发现算法）
- Optimizing generative AI by backpropagating LM feedback（`s41586-025-08661-4`）
- Loss of plasticity in deep continual learning（`s41586-024-07711-7`）

## 趋势二：世界模型——从"生成"走向"可行动"，并与自进化融合

这是本轮最重要的新发现。arXiv 上世界模型在 2026 年 8—9 月密集出现（仅精选就 80+ 篇），且方向明确：

1. **从"合理（plausible）"到"可行动（actionable）"**：综述 "World Models for Embodied Intelligence: From Plausible to Controllable to Actionable"（`2609.16697`）定义世界模型的四个作用——维护隐藏状态、预测后果、比较干预、适应执行偏差。

2. **世界模型开始服务于 LLM agent**（这是对 Partner 最直接的一簇）：
   - "Towards a Belief-Based World Model for LLM Agents"（`2609.00455`）：解决 LLM 长时程 + 部分可观测的难题
   - WM-R1（`2608.27508`）：训练 GUI agent 用世界模型推理
   - Discriminative World Models for Web Agents（`2609.02885`）
   - WorldAgen（`2609.08162`）：测试时世界模型的统一状态-动作预测

3. **世界模型与自进化正在融合**（交叉点 = 前沿）：
   - ProPlay（`2606.12780`）：Procedural World Models for Self-Evolving LLM Agents
   - Dream-RSI（`2609.14858`）：Recursive Self-Improvement through Evolving World Models
   - Motus2（`2608.30237`）：A Self-Evolving General World Model

4. **程序化/可验证世界模型**：Recursive Code World Models（`2609.11499`）、Programmable World Model（`2609.10540`）——用代码/程序表达世界模型，可验证、可递归构建。

**对 Partner 的启示**：世界模型不再是"视频生成"的附带品，而是 agent 长期规划的核心组件。Partner 方案把世界模型"只预留接口"可能低估了它的优先级——arXiv 显示世界模型 + 自进化的交叉（ProPlay/Dream-RSI）正是 Partner "自进化 + 世界模型" 两个方向的最佳参照。

## 趋势三：agentic 科学发现（Nature 的主线）

Nature 正刊 2026 年的 Robin（`s41586-026-10652-y`）把科学发现拆成"观察→假设→实验→分析"闭环，多 agent 系统自动化全部阶段。配套：CellVoyager（`s41592-026-03029-6`）、GeneAgent（`s41592-025-02748-6`）、autonomous biological discovery（`s41592-026-03018-9`）。

arXiv 侧的对应物更激进：
- ScienceBuddy（`2609.17523`）：Recursive-in-Recursive Self-Improvement for Science
- ADMET-EvO（`2609.10121`）：self-evolving scientific agent
- ATLAS（`2606.12386`）：Active Theory Learning for Automated Science

## 趋势四：主动学习——从"标注样本选择"到"自主知识获取"

Nature 上 agent 的"自主发现"能力，在 arXiv 上是主动学习的演化：

- 传统 active learning（选标注样本）→ **LLM-in-the-loop active learning**（`2509.23515`，从人工标注到自动化）
- **Self-Aware Active Learning**（`2608.29772`）：agent 主动选择学习目标，实现持续改进（自主驾驶场景）
- **KA2L**（`2603.17566`）：Knowledge-Aware Active Learning for LLMs
- **ActiveUltraFeedback**（`2603.09692`）：主动生成偏好数据
- "Do We Still Need Humans in the Loop?"（`2604.13899`）：人工 vs LLM 标注的边界

**注意区分**：Partner 方案里的"主动学习"是"自主获取外部知识"（区别于传统 active learning 的"选标注样本"），但两者正在收敛——Self-Aware Active Learning 和 KA2L 都是"agent 自主决定学什么、向谁学"。

## 趋势五：信任、治理、安全（横切）

- Nature：Multi-agent transparency（`s42256-026-01183-2`）、Agentic profiles for governance（`s41586-026-10805-z`）、jailbreak 风险（`s41467-026-69010-1`）
- arXiv：EvoUndo（可恢复性）、Auditing Harness Tampering（防篡改）、TrojanWorld（世界模型后门）、"LLM-as-a-Judge Is Not an Oracle"（`2609.02246`，自我改进的裁判偏差）

## 与 Partner 的对齐结论

1. **自进化要对齐 RSI 的"可验证"标准**：Nature 的 HCI 和 PAST-Bench 反复强调"区分真实改进与表面变化"——这正是 Partner H4 的验证对象。Partner 的自进化不能停留在"改配置"，要有"前后指标 + 对照 + 可恢复"。
2. **世界模型应从"预留接口"提升优先级**：arXiv 显示世界模型 + 自进化的交叉（ProPlay/Dream-RSI/Motus2）是最活跃的前沿，而 Partner 方案目前把世界模型"只预留接口"。建议至少对齐"Belief-Based World Model for LLM Agents"（`2609.00455`）这一条最贴 Partner 的路径。
3. **主动学习要区分两种语义并吸收 LLM-in-the-loop**：Partner 的"主动学习 = 自主获取外部知识"对应 arXiv 的 Self-Aware Active Learning / KA2L，而不是传统标注选择。
4. **预印本是前沿信号，Nature 是成熟验证**：做趋势判断时，arXiv（领先 6-12 个月）决定"该做什么"，Nature（正刊）决定"什么已被承认"。Partner 处于两者之间——它的 H1-H4 假设正是 arXiv 上 RSI/世界模型正在验证的东西，而 Nature 上只有初步的实证锚点。

---

### 本轮新增文献清单

**Nature 系列（26 篇，上轮写入）**：见上一版趋势总结的表格（正刊 6 + NMI 6 + NM 4 + NC 9 + NCS 1）。

**arXiv 预印本（30 篇，本轮写入）**：

| 主题 | 代表文献 | arXiv ID |
|---|---|---|
| 世界模型综述 | World Models for Embodied Intelligence | 2609.16697 |
| 世界模型+LLM | Belief-Based World Model for LLM Agents | 2609.00455 |
| 世界模型+Web | Discriminative World Models for Web Agents | 2609.02885 |
| 程序化世界模型 | Recursive Code World Models / Programmable World Model | 2609.11499 / 2609.10540 |
| 世界模型+GUI | WM-R1 | 2608.27508 |
| 世界模型+自进化 | ProPlay | 2606.12780 |
| RSI 综述 | Recursive Self-Improvement in AI | 2607.07663 |
| RSI 基准 | PAST-Bench | 2608.04003 |
| RSI 前沿 | The Last AI Built by Humans / Mendel Gödel Machine | 2609.11873 / 2608.07645 |
| RSI 模块化 | ModularRSI | 2609.14857 |
| 自进化算法 | AlgoEvo | 2609.15820 |
| 自进化科学 agent | ADMET-EvO / ScienceBuddy | 2609.10121 / 2609.17523 |
| 自进化安全 | EvoUndo / Auditing Harness Tampering | 2608.28363 / 2609.00069 |
| 主动学习 | Self-Aware Active Learning / KA2L / ATLAS | 2608.29772 / 2603.17566 / 2606.12386 |

（完整 30 篇见 `external/literature/discovered/` 下对应 arXiv ID 的 .md 文件）
