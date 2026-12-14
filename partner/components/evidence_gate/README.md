# evidence_gate — 独立证据门组件

`evidence_gate` 是组件协议 v1 的 `policy` 组件。它只依赖 Python 标准库和本目录内的
三个 JSON Schema，不接受模型自评作为晋升依据；LLM 文本仅作为 `auxiliary` 记录。

## 契约

- `contract.schema.json`：评估输入。核心字段：
  - `subject`：`subject_id` / `candidate_id`；
  - `generator`：生成来源（`kind/provider/model/fingerprint`）；
  - `baseline` / `candidate`：各自必须 `executed=true`，且 `task_digest`、
    `budget_fingerprint`、`model_fingerprint` 完全一致；
  - `held_out`：至少一个未参与候选生成的场景，候选通过数不得低于基线；
  - `outcome_contract`：`metric / predicted / criterion / actual / artifact{path,sha256}`，
    actual 从 artifact 读取并校验哈希与数值判据；
  - `review`：异源 `reviewer_source` 与 `accepted`；与生成源同源会被拒绝；
  - `evidence`：`{path, sha256}` 列表，全部校验；
  - `ledger`：宿主账本路径、外部锚路径；链尾必须与最新锚一致；
  - `feature_acceptance`（可选）：行为检查 `baseline_failed=true` 且
    `candidate_passed=true`；
  - `llm_notes`：只作辅助记录。
- `verdict.schema.json`：确定性判定结果。`promoted` 要求全部检查 pass；
  任一 `fail` → `rejected`；仅有缺项 → `inconclusive`。
- `ledger-entry.schema.json`：本组件只追加账本条目，含 `previous_hash`/`entry_hash`；
  链尾写入 `anchor_dir`（默认 `/var/tmp/evidence_gate_anchors`，可用
  `PARTNER_EVIDENCE_GATE_ANCHOR_DIR` 覆盖）。

## 模式

- `record_only`（默认）：计算并记录 verdict，不阻断现有晋升；可带
  `existing_promotion` 记录 `divergence`。
- `enforce`：非 `promoted` 时 verdict 标记 `blocked=true`、`effect=blocked`，由调用方拦截。

模式来自组件 settings 的 `mode`、环境变量 `PARTNER_EVIDENCE_GATE_MODE` 或
`evaluate(..., mode=...)`；契约本身不能把 record-only 切成 enforce。

## 事件协议

组件对外发出两个规范化事件（也写入 `component.emitted` / 由 `ctx.emit` 传出）：

- `evidence.recorded`：评估证据记录摘要（含 contract sha256、checks digest、gate ledger）；
- `promotion.verdict`：完整 verdict。

`on_event({"event_name": ..., "payload": {"contract": ...}})` 是事件入口。
宿主真实事件读取、事件落盘、晋升拦截胶水全部在
`partner/events/evidence_gate.py` adapter；本组件不 import 任何 `partner.*` 模块。

## 审计 CLI

```bash
python -m partner.components.evidence_gate.audit <verdict.json|dir|ledger.jsonl> \
  --format markdown|text [--out audit.md]
```

## 测试与 fixtures

- `fixtures/valid/`：完整合格证据（含 artifact、宿主账本链与外部锚）；
- `fixtures/missing_evidence/`：缺少 outcome/证据；
- `fixtures/fingerprint_mismatch/`：baseline/candidate 模型指纹不一致。

运行测试：`pytest tests/test_evidence_gate*.py -q`。

## 边界与限制

- 账本锚仍在同一台机器、agent 可写；它不是第三方签名/不可写介质。
- 外部锚或 gate ledger 写失败会显式降级为 `inconclusive` 并在 verdict 中记录，
  不会静默通过；`record_only` 仍不阻断现有晋升。
- 组件只做确定性验证，不负责真实执行 baseline/candidate 或抓取外部证据；
  调用方/适配器必须提供真实的同题对照与证据。
