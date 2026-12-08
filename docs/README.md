# Partner 文档入口（2026-12-07 基线）

> 本目录是本地知识库，被 `.gitignore` 排除，不随 Git 提交；规则见仓库根 `AGENTS.md`。
> 2026-10-09 之前的文档已整体降级为历史证据：新的真相从下面 1–3 篇开始。

## 1. 第一次读（只读这三篇）

1. [当前状态](current_status.md)：现在真正成立的能力、已知问题、下一步。
2. [运维手册](operations/runbook_current.md)：CPU-3 上如何启停、检查、提交任务、改模型配置。
3. `AGENTS.md`（仓库根）：工作契约（闭源规则、唯一入口边界、完成标准）。

## 2. 需要理解实现时

| 主题 | 文档 |
| --- | --- |
| 系统全貌（入口 → Job → Event Flow → Runtime → Delivery） | 仓库根 `README.md` |
| Event Runtime 与 Flow | `architecture/event_flow_runtime.md`、`architecture/event_flow_placement.md` |
| Core v1（候选/Commitment/Settlement） | `architecture/core_v1.md`（注意：Jev/世界模型已删除，文中相关段落是历史） |
| 决策记录 | `decisions/`（ADR 按编号；最新的口径以 `current_status.md` 为准） |
| 目录索引 | `catalog.yaml` |

## 3. 历史材料（不是当前真相）

- `archive/`：2026-10 及之前的 `current_status`、`change_log`、`evolution_journal`、
  `fix_progress`、`running_example`、根 `temp.md` 等长流水账。
- `audits/`：每次基线的审计与迁移记录，包括
  `partner_audit_2026-12-07.md`（A 阶段只读审计）、
  `baseline_wip_2026-12-07.md`（11-05 WIP 基线保存）、
  `migration_cpu3_2026-12-07.md`（CPU-2 → CPU-3 迁移）。
- `sprints/`、`testing/`、`operations/*`（除 `runbook_current.md`）：历史 Sprint 与实验记录，
  作为证据保留，不作为当前判断依据。
- `projects/`、`knowledge/`、`research/`、`playbooks/`：研究内容，不描述系统状态。

## 4. 规则

1. 文档与测试同样是产品代码：改行为要同步改状态页与这里的入口。
2. 历史文档只增不改；需要推翻旧结论时，写新文档并在旧文档顶部加 `> 已废弃` 指针。
3. 不要把密钥、token、QQ/微信标识写进任何文档。
4. 本目录不提交 Git；如果要给外部或未来的人看“当前基线”，看 `current_status.md`。
