# 自进化审查、测试有效性与租约修复

- 时间：2026-09-16T22:57:20.719493+08:00
- 执行者：Codex；用户直接授权修改并接手。
- 有效配置解析：minimax / MiniMax-M3；05 的实例覆盖保持不变。

## 修改

1. counter 必须提供独立 supported 判定才能选择问题，反证/不足证据阻止设计；后续 reconsider 不能绕过审查。
2. 修复 benchmark/test_review 对 v2 修复与审查产物的读取；冻结绑定最新 plan SHA256，禁止 advisory 绕过。
3. preflight 统一使用带进程组超时清理的执行器，保存 JUnit；移除对未安装 pytest-timeout 参数的依赖。mock/fixture 错误和 non_regression 基线失败不能视为修复证据；通过机器检查后仍需 LLM 语义审查。
4. worker 独立线程每 10 秒续租；失去租约拒绝保存并停止调度。运行中租约超时不会自动被新 worker 抢走，需要恢复处理，避免未停止线程/外部操作被重复执行。
5. checkpoint 在 SQLite 事务内校验 owner/token/expiry，持久化 outbox 后投影 JSON，数据库失败不再吞掉；正常返回时释放数据库租约。

## 验证与边界

56 passed：test_codex_evolution_guards、test_job_chain_20260916、test_self_evolution_infra_20260916、test_evolution_design_contract、test_improvement_infra_20260916、test_matched_execution_truth。未执行完整 01/02 正向改善验收。
测试故障分类采用保守策略：无法证明目标断言的异常暂不接纳为有效复现；并非通用异常因果推断器。证据不足当前停止修改，不自动宣称问题解决。历史索引及全面消费者迁移仍未完成。
取消协程不保证底层外部动作停止，丢失租约时保留领取记录供恢复审查，不能直接重试副作用。
