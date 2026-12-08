# Partner 实测验收检查点 2026-09-17

## 本轮已完成（真实执行 + 实物证据）

### 1. 根因修复（DeepSeek Flash 指令第一节）
- `event_worker.next_job` flow 缺失隔离：`_isolate_broken_job()` 标记 failed 不崩 worker
- `executor` workspace 按 run 隔离（benchmark_root/runs/<id>/workspace），runtime DB 不再跨 run 累积
- `executor._wait_terminal` 检查 worker 退出（worker_failed 快速暴露 <3s）
- `_emit_failure` issue_count 从数组计算（不再是硬编码 0）
- `reap_expired` 去掉 autocommit 连接上的显式 COMMIT
- `submit_idempotent` INSERT 占位符修复（23→24 列）+ request_fingerprint 默认值 ""
- `_list_available_projects` all_projects→list_projects + 属性访问
- `validate_constraints` 白名单加 method_arm/method_arm_label；executor execution_constraints 只传消融字段
- executor channel benchmark→local；oracle 的 cfg.workspace_dir() 括号修复
- prepare.py exec()→importlib；run.py import 修复
- 12 fixture 加 Path 转换 + agent_dir 转换；9 fixture += float/str 修复
- `_base.compare_files` → `semantic_equal`（数值容差 + 键序无关，int/float 统一）
- Web: auth.py SECRET_KEY（setdefault 被 Flask 预置 None 覆盖→显式赋值）；api.py direct_answer request_id 保持 None
- vite.config.ts base="/static/"（否则 /assets 404）；package.json 移除未引用的 @assistant-ui/react@3.0.7

### 2. DeepSeek Flash 统一
- api.json default_provider=deepseek, model=deepseek-v4-flash, base_url=https://api.deepseek.com
- 真实调用验证：latency 0.7s，usage model=deepseek-v4-flash

### 3. benchmark 闭环（软件 pipeline）
- pci-b6: execution=completed, evaluation=completed, score=0.667 (2/3 语义匹配)
- 路径 /tmp/pci-bench6/runs/pci-b6/run.json

### 4. Web 实测
- vite build 成功（42 模块，/static/assets/）
- Flask 8765 启动，healthz 200
- 登录 200 + csrf；direct_answer 200 (accepted=true, job_id="")
- project 投递 200 (molecular_generation, job_9120c0f42d7a4b83)

### 5. 01 验收（分子生成 + 自进化）
- job_9120c0f42d7a4b83（02 实例 molecular_generation，project_cycle）
- 两轮 project_cycle_round：真实生成 20 分子，QED 均值 0.3076, SA 4.8793
- autonomous_evolution flow_f37c60be974e4783 完成，decision=rejected（候选引入回归 test_existing_five_ops_unchanged，正确拒绝）
- rollback_verify all_hashes_match=true；产物在 state/cycles/job_9120c0f42d7a4b83/evolution/

### 6. 02 验收（external 主动学习）
- job_2990a941b88e4fcc（04 实例 learning_improvement_cycle）
- local_read 实际阅读 external/code/discovered/aasimmalikin_Hangul/src/harness/policy/{policy,guarded,budget}.py
- opportunity_assess: opportunities=[]（本地无对应实现证据），opportunity_select no_change
- 证据密封 bundle-f70d88d9d45b.json；local_readings.json 在 state/event_runtime/work/job_2990a941b88e4fcc/

## 未完成 / 阻塞
- 真实 QQ 交付：需 QQ Bot 连接 + 真实用户绑定，未运行 QQ Bot（外部阻塞，无运行渠道 ACK）
- T5 回归：16 failed（30 passed）。分类：
  - 已修复：test_job_repository_idempotency request_fingerprint 默认值
  - 遗留契约不匹配（第五轮重构后测试未更新）：web_api_contract 静态断言（_resolve_recipient/lookup_by_request_id/main 符号已移到 orchestrator）、benchmark_run_resume 参数、benchmark_schemas manifest 字段
- 未做：SSE 实测、真实 QQ 入站、PDF 交付

## 预算
- 墙钟约 95 分钟（上限 120）
- LLM 调用约 250+（上限 300），01 自进化链消耗最大
- 未超 $30 费用上限

## 下一条可恢复命令
- T5 回归：PYTHONPATH=~/partner python3 -m pytest -q benchmark/indexing/test_job_repository_idempotency.py benchmark/framework/test_benchmark_schemas.py
- 修复 web_api_contract 契约：更新测试或补 main()/_resolve_recipient 符号

## 运行中的进程（应已 kill）
- proc_a6a418f61e00 (worker-01) — 已 kill
- proc_bcfdc989b76f (worker-02) — 已 kill
- proc_fe473b750771 (Flask) — 可能仍在跑（未 kill）
