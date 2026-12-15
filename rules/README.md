# rules/ — 交互协议规则（用户定义权）

- 每个 Markdown 文件是一等公民规则：YAML front matter（id/title/version/status/approved_by/approved_at/scope）+ 可 diff 正文。
- 只有用户可以修改/批准；agent 只能生成 patch 草案。`status: proposed` 不注入行为；用户批准后由 `rules/protocol.json` 记录版本与批准规则，`status: approved` 方生效。
- 加载器：`partner/protocol/rules.py`；每 turn 的 `protocol_version` 写入 intent_contract/message；规则目录在 `scripts/protected_files.json` 受保护。
- 当前基线：`protocol_version=0`，三条规则为 proposed 草案，尚未生效（等用户批准）。
