# 连续运行操作手册

## 启动前

```bash
cd ~/partner
python -m pytest -q
python scripts/runtime/partner_control.py status
```

确认没有真实发布、付费、凭证输入等未授权动作，且当前工作区改动已知。

## 创建并后台运行八小时 Campaign

```bash
python scripts/campaigns/partner_campaign.py start \
  --goal "持续推进五实例项目并验证 Partner 自进化" \
  --duration 8h \
  --instances 01,02,03,04,05 \
  --max-active 2 \
  --report-interval 60m \
  --max-work-items 40 \
  --max-failures 8 \
  --max-retries 2 \
  --max-model-calls 200 \
  --max-cost-units 80 \
  --detach
```

`--detach` 使用已启用的 user systemd template instance；外部 Agent 退出或 user manager
重启后会恢复 runner。电脑/WSL 完全关闭期间不能执行，恢复后 Controller 会按持久账本和
原 deadline 收口，不能把关机时间冒充运行时间。未加 `--detach` 时只创建 Campaign，不自动运行。

## 查看与控制

```bash
python scripts/campaigns/partner_campaign.py status
python scripts/campaigns/partner_campaign.py pause --reason "人工检查"
python scripts/campaigns/partner_campaign.py resume
python scripts/campaigns/partner_campaign.py stop --reason "用户终止"
```

Sprint 18 的主动课程必须使用专用 controller，而不是通用 Campaign runner：

```bash
systemctl --user link ~/partner/deploy/partner-sprint18@.service
systemctl --user enable --now partner-sprint18@<campaign_id>.service
systemctl --user status partner-sprint18@<campaign_id>.service --no-pager
```

该服务保持控制器存活，Task 终态到达即重新观测和投递；没有高信息新证据时保持
`WAITING_EVIDENCE`，不会重复旧任务消耗模型额度。Campaign 自身的 deadline、WorkItem、失败数、模型调用和
成本预算仍是硬停止条件；“持久服务”不等于无预算无限运行。

## 验真

- service active 不是任务完成。
- Campaign `status=running` 也不证明 runner 存活；必须同时核对对应
  `partner-campaign@<campaign_id>.service`。临时 unit 消失而状态仍 running 时，应按恢复手册处理。
- 查看 WorkItem 的 task_id、状态、产物和 evidence。
- 项目轮必须出现新 IterationReceipt。
- QQ 汇报必须有该任务 step result 的 delivered=true。
- 结束时必须有最终日报；交付失败会明确写入 stop_reason。
