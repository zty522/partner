# Expected Run v4

本版以 `docs/testing/five_instance_three_hour_expected_effect_v4_20261004.md`
为冻结效果合同。它在 v3 的结构检查之外，增加任务路由、纵向证据、认知预算、
主动学习消费、自进化源码定位、消息信息量和研究报告质量验收。

运行完成后使用：

```bash
python scripts/benchmark/evaluate_three_hour_effect_v4.py \
  --manifest /path/to/run_manifest.json \
  --output /path/to/effect_v4.json
```

机器门不替代人工审查。最终对照必须填写消息、PDF 和 Web 的 1–5 分评分，并逐项
查找事实矛盾。任何伪造结果、空 benchmark 通过、无来源学习或无复现自进化均直接失败。
