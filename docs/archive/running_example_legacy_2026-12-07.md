# 如何给 Partner 发消息测试（Running Example）

创建时间：2026-10-06
来源：wm_eval_probe 全链路验证实战（job_c9896aac581a4144 等）
用途：记录通过消息触发 partner 实例运行测试的完整方法，供后续复用。

---

## 0. 环境速查

| 项 | 值 |
|---|---|
| partner 仓库 | ~/partner（Windows: ~/partner） |
| 运行状态目录 | ~/partner_workspace（Windows: ~/partner_workspace） |
| 提交入口 | ~/partner/scripts/messaging/partner_submit.py |
| 提交用 python | /home/os/miniconda3/bin/python（WSL 无 python 命令） |
| 实例 | 01-05；**实例 01 绑定 QQ bot，给 01 发消息会自动在 QQ 上传递** |
| QQ 配置 | app_id 1904072984、protocol napcat、port 8080；QQ 域 bot openid `676D0B2809EDED9F5EC34912E2E38FD1` |
| 日志 | state/run_logs/<job_id>/events.jsonl（事件全记录） |
| 周期目录 | state/cycles/<job_id>/（ack/audit/evolution 产物） |
| 运行工作目录 | state/event_runtime/work/<job_id>/（报告/PDF/图） |

---

## 1. 发消息触发测试（完整流程）

1. **写任务消息文件**（markdown，见 §2 模板）
2. **写约束 JSON 文件**（见 §3，必须全部命中白名单，未知字段直接 raise）
3. **预览提交**（不真正创建 job）：
   ```bash
   /home/os/miniconda3/bin/python ~/partner/scripts/messaging/partner_submit.py \
     --task /tmp/wm_task.md \
     --constraints /tmp/sel_probe_constraints.json \
     --instance 01 --preview
   ```
4. **正式提交**（去掉 --preview）：
   ```bash
   /home/os/miniconda3/bin/python ~/partner/scripts/messaging/partner_submit.py \
     --task /tmp/wm_task.md \
     --constraints /tmp/sel_probe_constraints.json \
     --instance 01 --submit
   ```
   返回 job_id（如 job_c9896aac581a4144）。
5. **观察运行**：
   ```bash
   cat ~/partner_workspace/state/application/jobs/<job_id>.json   # 状态/flow
   tail -n 20 ~/partner_workspace/state/run_logs/<job_id>/events.jsonl
   ls ~/partner_workspace/state/cycles/<job_id>/
   ```
6. **验收**（见 §6）。

### 传参注意（WSL 中转套路）
- PowerShell 直接 `wsl -e bash -c '...python -c "..."'` 中文/引号/$( ) 易断裂
- **可靠套路**：脚本写在 Windows 侧（如 <local-workspace>\AppData\Local\Temp\*.py）→ `wsl -e bash -c 'cp /mnt/c/... /tmp/x.py && /home/os/miniconda3/bin/python /tmp/x.py'` 执行
- 提交用的任务消息/约束/脚本也走 /tmp 中转

---

## 2. 任务消息模板（wm_task.md 结构）

```markdown
# 任务标题

## 目标
一句话说清要 partner 干什么（例：无监督评估协议的世界模型/主动学习/自进化能力验证）。

## 阶段
明确轮次/阶段（例：第 1 轮 baseline 协议定义；第 2 轮主动学习补知识缺口并消费冻结语料）。

## 约束
- 主动学习：允许，且必须真正检索外部来源（arXiv/GitHub/官方文档），不得只吃本地缓存
- 自进化：evolution_cycle + evolution_apply（写进约束 JSON，正文里说明意图即可）
- 停止：研究问题已解答或确认不可解 + 无新知识缺口 + 自进化候选已决（理想收敛点）
```

**注意**：
- **project-id 要中性**：`self_evolution_probe` 会被意图模型误判为 self_improvement flow（job_45bbf3c81d4c4406 教训），`wm_eval_probe` 正确路由到 project_cycle_round
- 主动学习策略写进消息正文第 4 条等（active_learning_policy 不在约束白名单）

---

## 3. 约束白名单（partner/runtime/request_budget.py validate_constraints）

字段全集：
```
run_until_epoch, run_duration_seconds(300..86400), continuation_mode,
finalization_reserve_seconds(60..3600), max_rounds(1..50),
proposal_only, read_only_paths, evolution_cycle(bool), evolution_apply(bool),
action_seconds(60..1800), local_learning_root, local_learning_files(≤12 绝对路径),
method_arm*, benchmark_* 系列, checkpoint_policy, delivery_channels,
max_evolution_attempts(1..8), notification_mode(standard/audit/debug),
observation_job_ids, max_observation_steps(1..10), max_opportunities(1..3),
learning_record_root
```
- continuation_mode ∈ {bounded_rounds, until_deadline}
- **未知约束直接 raise 且 submit 失败**（ValueError: unknown execution constraint）
- 实测模板（主动学习+自进化无时间限制）：
  ```json
  {"continuation_mode":"bounded_rounds","max_rounds":50,
   "evolution_cycle":true,"evolution_apply":true,
   "notification_mode":"standard"}
  ```

---

## 4. 主动学习 / 自进化测试要点

- **主动学习触发**：LLM 四类决策（complete/continue_project/active_learning/stop）——只有"缺少可由外部来源解决的知识"才 active_learning
- **主动学习闭环**：question_formulate → source_plan → source_retrieve → source_read → claim_crosscheck → synthesize → adoption_candidate → matched_verify → handoff_freeze → belief_update；下一轮 learning_effect 记录 consumed/improved
- **自进化门控**：partner_audit 发现 issue → evolution_gate（无 deadline 时正常 approved，不 defer）→ evolution_request → autoevolution 候选实验（apply_source→runtime_verify→rollback）→ production_effective 标记
- **停止理想点**：研究问题已解答或确认不可解 + 无新知识缺口 + 自进化候选已决；bounded_rounds 上限 max(1,min(20,requested)) 轮（max_rounds≤50 但受此兜底）
- **进化约束**：evolution_apply=true 表示允许应用候选到生产，但 autoevolution 的 apply 需实验证据（无证据时诚实 no_attempt + production_effective=false）

---

## 5. 投递机制（QQ 渠道）

- **send_text（QQ 渠道）只入队不真发**：输出 `{delivered:false, queued:true, receipt:{channel:"qq", path:".../outbound/01/<job>.notification.<hash>.json"}}`
- **真正发送者**：`relay_deliver_once.py` 处理 outbound 队列，发完写 `<path>.sent` 回执（`delivery_state=sent, text_delivered=true`）
- **PDF/文件投递**：`delivery.send_pdf` 落 PDF + sha256 + 入队；REST 直投可实例化 `shells.frontend.qq_bot.qq_official_bot.QQQfficialBot(app_id, app_secret)` → `bot.send_file(openid, bytes, file_type=4, ...)`（upload_file→send_message media，纯 REST），回执用 `get_last_api_post_receipt()`
- **收尾确认**：cycle.delivery_settle 节点等 `.sent` 回执写 `<node>_ack.json`（report_ack/text_ack/final_ack）；**report_ack 从 report.json 读，text_ack/final_ack 从 flow_outputs 读（问题 7：键缺失不生成，待修）**
- **超时**：ack_budget = min(900, max(300, 120+pending*5)) 秒；relay 发送是异步后台任务

---

## 6. 验收方法

1. **job 终态**：state/application/jobs/<job_id>.json status（completed/running/failed/cancelled）
2. **事件链**：events.jsonl 逐节点检查（iteration/active_learning/evolution/delivery 各链）
3. **产物**：state/event_runtime/work/<job_id>/（报告 md/PDF/claims/figures）
4. **投递证据**：cycles/<job_id>/report_ack.json（delivery_state=sent + http 200 + platform_message_id）、outbound/01/*.sent
5. **消费验证**：learning_effect_*.json（handoff 被消费 consumed=true）、partner_audit.json / evolution_gate.json（approved/deferred）
6. **PDF 质量**：项目进展报告.pdf 打开核对（页数/中文/证据索引 [E01]-[E63]）

---

## 7. 常见坑

| 坑 | 应对 |
|---|---|
| WSL 无 python 命令 | 用 /home/os/miniconda3/bin/python |
| PowerShell 读 /mnt/c WSL 文件常空/超时 | 用 `wsl -e bash -c 'cat ...'` 读 |
| 复杂引号/中文/$( ) 传参断裂 | 脚本写 Windows 侧 → cp /tmp → 执行 |
| **改 partner 代码后实例用旧 catalog** | **必须重启实例+shared_worker**（kill 旧 PID，watchdog 拉起；实例 02-05 常是旧进程） |
| watchdog 拉起不一致/双 worker 组冗余 | 手动拉起 worker，清理冗余组（保留 16:10 管理组） |
| Flow 定义是快照 | 新 job 用新 flow；project-id 用中性名避免误路由 |
| planner 幻觉 URL（GitHub 404） | 机制已工作，来源规划仍需真实 URL 校验 |
| 无 deadline 下 remaining=0 误判停止 | 已修（cycle.py _deadline_state） |
| 主动学习只吃本地 evidence | 已修（active_learning.py source_retrieve break + source_plan 强制外部 URL） |
| 收尾 text_ack/final_ack 缺失 → job 误标 failed | 待修（问题 7，见 temp.md） |
