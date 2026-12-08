# Sprint 39：三链实质进展与 Expected Run v3

## 已落地代码要求

1. Qwen 由统一 `api.json` 选择；HTTP Session 禁用环境代理并复用直连连接池。
2. LLM Event 输出公开的模型调用回执，Event 日志可直接确认 provider/model。
3. `evolution_cycle=false` 时强制 `evolution_apply=false`。
4. 分子 canary 使用追加式候选方法索引，默认依次探索未试方法，不扫描历史 Job JSON。
5. 主动学习使用来源哈希账本；存在未读来源时拒绝重复来源。

## 后续真实运行验收

依次用 01、02、03 各执行一次。运行前冻结输入与成功阈值；运行后由 `acceptance_checklist.json` 对照全部检查点。只有 01 的新候选实验、02 的 downstream matched comparison、03 的生产重放均产生真实终态，才可声明三链通过。
