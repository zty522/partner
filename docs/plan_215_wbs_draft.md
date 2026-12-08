# #215 WBS：pdf_report 链并行 draft 提速（工作分解草案）

- **状态**：draft（规划交付物，实施排入后续批次，不动代码）
- **目标**：单轮 pdf_report 链从当前 ~12-18min 压降，把串行 LLM 节点改为"可并行/可复用确定性中间产物"结构，并消除结构性取数断链（#213 组名错位的链上根因之一）
- **纪律**：先补回归全绿→deploy→模块级 smoke→全链实机；闭源不 commit/push

## 三前置阻碍（已实锤核对 2026-11-01）

| # | 阻碍 | 证据 | 影响 |
|---|------|------|------|
| ① | pdf flow node_seq **无 execute 节点** | builtins.py PDF_REPORT：decide→sources→outline→visual_plan→visuals→draft→claims→render→quality→send→verify（11 节点全串行，无 execute） | execute 产物（grouped_metrics.json 等事实表）只能经 sources 间接进 PDF，无确定性数据根直连 → #213 组名错位结构性断链 |
| ② | visual_plan **输出无 sections** | presentation.py L1840 visual_plan；sections 仅 outline prompt（L1094）要求，visual_plan 自身 prompt/解析不消费/不产出 sections | visuals 无结构化画布规格，visual_generate（L2347）按 LLM 自由发挥 → 图与正文脱节、无法按 sections 并行 |
| ③ | call_model 仅事件级 deadline + max_tokens，**无跨调用全局 gate/token ledger 线程同步** | _llm.py L72-232：deadline=getattr(ctx,"event_deadline")、预算 max_tokens 每调用独立；无 Lock/共享 ledger | 并行多 LLM 调用时无总预算闸门与记账互斥 → 并发后可能整体超窗口/记账错乱 |

## WBS 分解（4 工作包，串行实施、包内可并行）

### W1 数据链：execute 产物直连 draft/render（消除①）
- 子项：W1.1 pdf flow 在 sources 前/并行挂 execute 节点（复用 action_execute，产出事实表落 event_runtime/work）；W1.2 report_draft 注入改为"execute 产物事实表 + sources 检索"双源（number_fact_table 已消费 execute 产物，扩展到 draft 数据根）；W1.3 render 前确定性校验（事实表数字 ↔ 报告数字一致，防组名/数字错位复发）
- 依赖：F2 单步前瞻账本（execute 预期-实际对照）可复用作数据根校验
- 验收：pdf flow 产出 PDF 数字与 grouped_metrics.json 精确一致；同文案三连发路由稳定（联动 #213-①）

### W2 视觉链：visual_plan 结构化 sections（消除②）
- 子项：W2.1 visual_plan prompt/解析强制输出 sections 规格（每 section：标题/要点/所需图类型/数据引用）；W2.2 visual_generate 按 sections 逐块生成，sections 缺失时显式报"待验证"而非自由发挥；W2.3 visuals 与 draft 的 section 对位校验
- 验收：visual_plan 输出恒含 sections 数组；图与正文按 section 对位

### W3 并行执行：call_model 线程安全化 + 并发节点（消除③）
- 子项：W3.1 call_model 加跨调用共享 token ledger（thread-safe，Lock 保护，按 job 记账）；W3.2 全局 deadline/gate：job 级总预算闸门（超预算熔断，复用现有 max_turns/max_cost 熔断语义）；W3.3 pdf flow 允许 visuals（多图）与 claims 与 quality 按依赖并行（worker slot 内并发，遵守资源自适应调度，不超 5 实例上限）
- 验收：并发 2+ LLM 调用时 ledger 记账无错乱、总预算闸门生效；deploy 后 readiness 10/10

### W4 验证收口
- 子项：W4.1 test_mechanism_gates 追加"机制门⑲"（数据根直连/visual_plan sections/call_model ledger 并发）；W4.2 全量回放全绿后 deploy；W4.3 全链实机（pdf_report 单轮 <15min、PDF 口径正确、消息/PDF 同源）
- 验收：回放全绿 + deploy readiness 10/10 + 单轮提速达标 + 口径实机一致

## 排期建议
- 下一批次顺序：**W1（数据链，联动 #213-①）→ W2（视觉链）→ W3（并行）→ W4（验证）**；W1 优先因其同时收敛 #213 结构性根因；W3 依赖 W1/W2 的结构稳定后再上并发，避免并发放大取数/结构问题
- 与 #213 残留批次的关系：W1 与 #213-①（路由稳定）同批联动；#213-②（execute finished 回执）在 W1 挂 execute 节点时顺带核验
