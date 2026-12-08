# Partner 01/02 真实配置样例 (2026-09-17)

**适用对象：** Hermes / Codex / operator 在验证轮中执行 ``scripts/messaging/partner_submit.py --submit`` 时的参考命令。

## 1. 02 实例本地学习（learning_improvement mode）

02 负责 ``molecular_generation`` 项目。当前的真实项目 ID 来自 ``partner_config.json::instances/02/project_id``，但 PROJECTS 表权威映射是 ``{"02": ("molecular_generation", ...)}``。identity binding 通过 ``instances/02/state/record/bot_id.json`` 解析。

```bash
PYTHONPATH=~/partner python scripts/messaging/partner_submit.py \
    --instance 02 \
    --mode learning_improvement \
    --scope partner \
    --message-file /path/to/prompt.md \
    --workspace ~/partner_workspace \
    --reply-to web \
    --request-id "02-$(date +%s)-001" \
    --recipient-ref inst02_local_user \
    --constraints-file /path/to/constraints.json \
    --preview
```

**身份绑定的真实路径**：

* ``load_bot_binding`` 读取 ``~/partner_workspace/instances/02/state/record/bot_id.json``
* 若文件不存在，回退到 ``partner_config.json::instances/02/bot_aliases[0]``
* 若仍不存在 → 抛 ``MissingBindingError``，CLI exit 3

## 2. 02 分子项目两轮推进（project_cycle mode）

```bash
PYTHONPATH=~/partner python scripts/messaging/partner_submit.py \
    --instance 02 \
    --project-id molecular_generation \
    --message-file /path/to/round_prompt.md \
    --workspace ~/partner_workspace \
    --reply-to web \
    --request-id "02-molgen-$(date +%s)-001" \
    --recipient-ref inst02_researcher \
    --constraints-file constraints.json \
    --submit
```

**项目两轮约束**（``constraints.json`` 示例）：

```json
{
  "evolution_cycle": true,
  "max_rounds": 2,
  "deadline_seconds": 7200,
  "budget": {"wallclock_seconds": 7200, "llm_calls": 800}
}
```

## 3. 验证步骤（operator 在验证轮执行）

```bash
# A. Preview 路径（零副作用）
PYTHONPATH=. python scripts/messaging/partner_submit.py \
    --instance 02 --mode learning_improvement --scope partner \
    --message "smoke" --request-id smoke-001 \
    --recipient-ref inst02_user --preview

# B. 真实 submit 路径
PYTHONPATH=. python scripts/messaging/partner_submit.py \
    --instance 02 --project-id molecular_generation \
    --message-file prompt.md --request-id real-001 \
    --recipient-ref inst02_user --submit

# C. 验证幂等（同 request_id 第二次调用必须返回同一 job_id）
PYTHONPATH=. python scripts/messaging/partner_submit.py \
    --instance 02 --project-id molecular_generation \
    --message-file prompt.md --request-id real-001 \
    --recipient-ref inst02_user --submit

# D. 验证冲突（同 request_id 不同 message 必须拒绝）
PYTHONPATH=. python scripts/messaging/partner_submit.py \
    --instance 02 --project-id molecular_generation \
    --message-file different.md --request-id real-001 \
    --recipient-ref inst02_user --submit
# 预期: exit code 1, error 提到 idempotency_conflict

# E. 验证 jobs.db 状态
sqlite3 /home/os/.local/share/partner/runtime/83d524ab71b932a6/jobs.db \
    "SELECT job_id, request_id, request_fingerprint, status FROM jobs WHERE request_id='real-001'"
```

## 4. 真实约束示例（`constraints.json`）

```json
{
  "evolution_cycle": true,
  "max_rounds": 2,
  "deadline_seconds": 7200,
  "budget": {
    "wallclock_seconds": 7200,
    "llm_calls": 800,
    "candidate_attempts": 4,
    "cost_usd_ceiling": 5.0
  },
  "outputs": {
    "format": "markdown+csv",
    "deliver_to": ["user@example.com"]
  }
}
```

fingerprint 哈希会规范化 ``budget`` 字段，所以**任何字段变化（包括数值）**都会让第二次提交被拒。

## 5. 真实身份绑定示例

```bash
# 02 实例的 QQ Bot 绑定
cat ~/partner_workspace/instances/02/state/record/bot_id.json
{
  "bot_id": "1904082527.partner02",
  "bot_name": "partner02",
  "sender_openid": "DEADBEEF...",
  "allowed_user_openids": ["user_openid_1", "user_openid_2"]
}
```

CLI 接收 ``--recipient-ref inst02_<user_ref>`` 时：
1. 解析前缀 → 实例 02
2. 加载 bot 绑定
3. 检查 ``user_ref`` 在 ``allowed_user_openids``（若非空）
4. 用 ``bot_id`` 作为 ``sender_id`` 提交（QQ 路径）
