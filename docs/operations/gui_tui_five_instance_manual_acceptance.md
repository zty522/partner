# GUI、TUI 与五实例手动验收

**适用版本**：Sprint 28 / ADR 0085–0086  
**工作区**：`~/partner_workspace`

## 打开 GUI

在 WSL 终端执行：

```bash
cd ~/partner
python -m partner desktop --workspace ~/partner_workspace
```

GUI 只是统一 Event-first inbox 的图形入口，不会另起一套执行器。关闭 GUI 不会停止五个后台实例。若 GUI 已打开，再执行一次可能触发单实例保护；先切回已有 Partner 窗口即可。

## 运行 TUI

每个终端连接一个实例，例如 04：

```bash
cd ~/partner
python -m partner tui --instance 04 --timeout 900
```

把 `04` 换成 `01`、`02`、`03` 或 `05`。常用命令：`/status`、`/reports`、`/history`、`/pause`、`/resume`、`/quit`。`/quit` 只退出 TUI，不终止后台任务。

## 五条手动验收消息

这些消息刻意保持简短，用于同时验收 `user_intent_enrichment` 是否能从项目历史中形成具体、可证伪、不过度授权的下一步。

### 01 小红书只读项目

```text
继续推进小红书项目：从最近进度里选一个还没回答的内容问题，后台阅读一个真实页面，截图并让视觉模型说明它看到了什么，再形成有来源、有结论、有下一步的项目推进报告。只读，不发布、不点赞、不评论，浏览器不得弹到前台。
```

通过重点：后台 Edge 没有覆盖桌面；截图非黑屏；DOM、视觉描述和来源一致；报告是“项目推进”，不是主动学习或自进化报告。

### 02 分子生成方法项目

```text
继续推进分子生成项目：根据最近实验找一个尚未回答、可以被结果否证的问题，提出一个新方法 Candidate，与 baseline 在同一数据、同一预算下真实比较，画分子结构和关键指标图，说明支持还是否证，并给出下一实验。
```

通过重点：有新问题、方法/seed、同口径指标、正或负结论；不能把 PDF 或重复跑当业务改善。

### 03 分子动力学项目

```text
继续推进分子动力学项目：承接上一轮结果，选择一个新的稳定性问题，真实运行同初始条件、同计算预算的对照实验，画轨迹或能量图，解释误差和下一步，不要只总结旧报告。
```

通过重点：参数与最近轮次不同且有因果理由；真实数值产物、稳定性指标和图相互一致。

### 04 外部主动学习项目

```text
继续主动学习：先从当前项目进度提出一个真正的知识缺口，再选择一个固定版本的高质量 GitHub 仓库和一篇论文原文深入阅读，让 LLM 分别完成选题、证据综合和反驳，保存来源与笔记，并提出一个能被后续项目动作验证的采用建议。
```

通过重点：来源可定位到版本/hash/论文页；不把下载当阅读；采用建议进入后续动作前只能称主动学习，不能声称业务已经改善。

### 05 Partner 自进化项目

```text
继续改进 Partner 自己：从最近真实失败 Episode 或 Issue 中选择一个仍未解决的机制问题，让 LLM 提出最小、可回滚、会改变可观察行为的代码 Candidate；在隔离环境做 baseline/candidate、隐藏测试和独立 Critic，对不通过的诚实回滚，通过全部门后才允许生产生效。
```

通过重点：Issue、机制、真实 diff、隔离证据和 PromotionDecision 一一对应；报告名属于“自进化”；必须明确 `production_effective` 真值。

## 意图 Event 的人工检查点

每条普通指令应在对应 Task 下产生：

- `state/iterations/<task>/intent_contract.json`
- `state/iterations/<task>/intent.md`
- `task_instance.json` 中的 `metadata.intent_contract`
- Task 日志中的 `intent_enrichment_event`

契约必须保留用户原文，且将“明确约束”和“推断假设”分开。简单指令可以被丰富，但不能因此扩展为发布、删除、支付、填写凭据或其他未经授权的动作。

