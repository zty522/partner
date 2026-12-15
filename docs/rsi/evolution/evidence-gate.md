---
id: rsi_evolution_evidence_gate
title: Evidence Gate 独立组件与审计
tier: L2
authority: canonical
updated_at: 2026-12-15
owner: partner
tags: [rsi, evolution, evidence, gate, promotion, audit]
schema_ref: ""
max_chars: 20000
---

# Evidence Gate 独立组件

`partner/components/evidence_gate/` 是组件协议 v1 的 `policy` 组件，用确定性规则把
一次晋升所需的证据变成可对账的 verdict。它与宿主实现解耦：组件目录只依赖 Python
标准库和自身 schema；读取宿主事件、写事件日志与拦截晋升的胶水全部在
`partner/events/evidence_gate.py` adapter。

## 稳定文件

| 路径 | 作用 |
|---|---|
| `manifest.json` | 组件清单（`kind=policy`，`emits=[evidence.recorded, promotion.verdict]`） |
| `contract.schema.json` | 评估输入契约 |
| `verdict.schema.json` | 判定输出 |
| `ledger-entry.schema.json` | 只追加账本条目（`previous_hash`/`entry_hash`） |
| `component.py` | 确定性判定与 gate 账本写入 |
| `audit.py` | 审计 CLI（Markdown/文本） |
| `fixtures/valid` | 合格证据（含 artifact、宿主账本链与外部锚） |
| `fixtures/missing_evidence` | 缺证据（inconclusive） |
| `fixtures/fingerprint_mismatch` | baseline/candidate 模型指纹不一致（rejected） |
| `fixtures/same_source_review` | 同源 reviewer（rejected） |

## 契约与判定

- **契约完整性**：按 `contract.schema.json` 校验；缺项为 `missing`（inconclusive）。
- **同一实验条件**：baseline/candidate 都必须 `executed=true`，且 `task_digest`、
  `budget_fingerprint`、`model_fingerprint` 相同；任一不同 → `fail`（rejected）。
- **held-out**：至少一个冻结 held-out 场景，两端总数一致，candidate 通过数不得低于
  baseline；未跑 → missing，退化 → fail。
- **结构化 outcome**：`metric/predicted/criterion/actual/artifact{path,sha256}`；
  actual 从声明的 artifact 读取，校验 sha256、声明值、阈值/区间/方向；缺项 → missing，
  哈希/数值不符 → fail。
- **异源 reviewer**：记录 `reviewer_source`；与 `generator` 同 provider+model（同源）
  或 reviewer 拒绝 → fail；缺 review → missing。LLM 说明只进 `auxiliary`。
- **证据 sha256**：`evidence` 列表逐文件校验；缺失 → missing，哈希不符 → fail。
- **账本链与外部锚**：校验契约指向的宿主账本 hash 链及外部锚；支持
  `prev_hash/event_hash` 与 `previous_hash/entry_hash` 两种记录；整链重算仍会被
  外部锚发现。缺失 → missing，篡改/锚不符 → fail。
- **行为验收（可选）**：`feature_acceptance.checks` 每项必须 `baseline_failed=true` 且
  `candidate_passed=true`。
- 判定：任一 `fail` → `rejected`；仅有 `missing` → `inconclusive`；全部 pass → `promoted`。

## 模式

- `record_only`（默认）：只计算/记录 verdict 与 `divergence`，不改变现有晋升。
- `enforce`：非 `promoted` 时 `blocked=true`、`effect=blocked`；调用方必须拦截。
- 模式来自组件 settings、环境变量 `PARTNER_EVIDENCE_GATE_MODE` 或 `evaluate(..., mode=)`；
  契约不能把 record-only 切成 enforce。

## 事件协议

组件发出：

- `evidence.recorded`：证据记录摘要（contract sha256、checks digest、gate ledger）；
- `promotion.verdict`：完整 verdict。

`adapter` 订阅真实事件与回放文件：

- `state/event_fabric/events.jsonl`、`share/mind/governance/evolution_events*.jsonl` 中
  携带 `contract` 的事件（如 `promotion.requested`、`evidence.requested`）；
- `state/evolution/replays/*.json` 的真实回放记录，映射为 `evolution.replay` 事件；
- 真实治理实验完成事件 `experiment/completed`：adapter 只读取真实
  `experiments/<id>.json` 与 `promotion_decisions.jsonl` 生成契约；缺失的 baseline/
  candidate/held-out/outcome/review/ledger 字段保持缺失，由门禁给出 `inconclusive`，
  不编造证据；默认只处理近 48 小时（`experiment_lookback_hours` 可配）；
- 读取光标持久化在 `state/evidence_gate/cursor.json`，不会重复评估同一事件；
- 发出的事件写入主 `state/evidence_gate/events.jsonl`，并可通过回调转发。

adapter 在组合根注册（`partner/boot/composer.py` 绑定 `evidence_gate` provider）。
Web 应用启动时调用 `maybe_start_main(workspace)`：按 `<workspace>/config/evidence_gate.json`
启动主账本轮询；默认 `enabled=true`、`mode=record_only`，可配置 `mode=enforce` 或
`enabled=false`。`PARTNER_EVIDENCE_GATE_MODE` 可覆盖模式；旧的
`PARTNER_EVIDENCE_GATE_SUBSCRIBE=1` 仍可用于显式测试订阅。轮询读取与 executor 共享的
真实事件/回放文件，因此无需把 Job 执行迁入 web 进程。

## 主账本

- `state/evidence_gate/events.jsonl`：`evidence.recorded` 与 `promotion.verdict`；
- `state/evidence_gate/ledger.jsonl`：门禁自有只追加账本（`previous_hash`/`entry_hash`）；
- 外部锚：`anchor_dir`（默认 `/var/tmp/evidence_gate_anchors`）中的链尾存根；
- 真实回放（`replay_code_copy`）在 record_only 下产生 `promoted` 且 divergence 一致；
- 真实治理实验（缺 baseline/candidate/held-out/outcome 等证据）产生 `inconclusive`；
  record_only 只记录 divergence，不改现有晋升；enforce 会返回 `blocked=true`。

## 审计

```bash
python -m partner.components.evidence_gate.audit <verdict.json|dir|ledger.jsonl> \
  --format markdown|text [--out audit.md]
```

输出包括 verdict/mode/effect/blocked、逐项 check 与原因、reviewer、gate ledger 链/锚状态、
divergence、辅助 LLM 说明与证据引用。

## 受保护文件

`scripts/protected_files.json` 列出证据门代码/schema、评估脚本、CUA 审计/审批代码与密钥类
路径。`scripts/check_protected_files.py` 在 CI 中检查变更范围：

- 需要提交信息包含 `Protected-Review: <reviewer> — <reason>`；
- 或 `docs-local/protected_reviews/*.json` 中存在完整 `reviewer/reason/approved_at`
  （可选 `files` glob）记录；
- 无审核标记的受保护改动会被 CI 拒绝；`--working-tree` 可在提交前自查。

## 限制

- 外部锚仍是本机目录（默认 `/var/tmp/evidence_gate_anchors`），不是第三方签名或不可写介质；
  agent 若同时可写账本与锚，仍可绕过。需要更强保证时接外部签名/审批存根。
- 组件只做确定性验收，不执行 baseline/candidate，也不抓取外部证据；真实证据必须由
  调用方/回放提供。在线自进化晋升路径的 enforce 拦截仍由调用方/后续接线决定；
  当前主账本自动记录来自真实事件/回放，record_only 不改现有晋升行为。
- gate 账本/锚写失败会显式降级为 `inconclusive` 并记录原因，不静默通过。
