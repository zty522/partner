---
id: rsi_interface_kernel
title: Kernel Port 契约（生成视图）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, kernel, ports, interfaces]
schema_ref: ""
max_chars: 40000
---

# Kernel Port 契约

kernel 通过 port 依赖能力，composition root 绑定实现；kernel 不向上 import。
本页是**语义视图**；权威清单由 `partner/kernel/ports.py` 的 `_port(...)` 调用生成
（G1 之后接入 `tools/build_interface_catalog.py`）。

约定：

- 每个 port 有稳定的名字、输入/输出语义、失败模式；
- 绑定发生在 boot；测试可 `ports.bind(name, fake)` 替换；
- 新增能力优先新增 port + provider，而不是在 flow 里加分支；
- 端口绑定用声明式组合（profile/patch）可替换，见 `partner/boot/composition/`。

当前 26 个 port 覆盖：eval、benchmark、flow registry、storage、agent team、workflow runner、
graph run recorder、node step executor、code patch helper 等。
