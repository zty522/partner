---
id: rsi_interface_composition
title: 声明式组合（profile / bundle / patch / dump-config）
tier: L2
authority: canonical
updated_at: 2026-12-10
owner: partner
tags: [rsi, composition, profile, bundle, patch, dump-config, interfaces]
schema_ref: ""
max_chars: 16000
---

# 声明式组合（G6 完整化）

组合根用数据装配，而不是改 `composer.py`：**profile → bundle → patch 层 → 插件行**。
运行时组件在 `partner/boot/composition/`。

## 四层

| 层 | 内容 | 文件 |
|---|---|---|
| profile | 命名装配（web/desktop/remote/headless），只决定“装什么” | `profiles.py` |
| bundle | 可复用行组：`base`、`web-app`、`desktop-shell`、`remote-client` | `bundles.py` |
| patch | 按稳定 id `insert/replace/remove/disable/enable/group`，支持外部 overlay | `layers.py` |
| 插件行 | id/name/module/factory/provides/inject/isolate/disabled/config | `rows.py` |

行启动顺序按 `inject` 拓扑；`isolate=true` 的行失败只标 failed，**不阻断其余行与 boot**；
provides 解析后合并进 kernel ports（组合根仍是唯一知道两侧的地方）。

## 诊断（dump-config）

```bash
python -m partner.boot.dump_config --profile web
python -m partner.boot.dump_config --profile desktop --patch my.patch.json --output /tmp/tree.json
```

输出是**确定性 JSON**（无时间戳、行/字段排序）：profile、bundles、最终行、applied_layers、warnings。
`tests/fixtures/composition_web_dump.json` 是 web profile 的 golden；改动 profile/bundle 必须一起更新。

## 激活

默认**不启用**（`config/composition.json` 不存在且无环境变量 = no-op）：

- `PARTNER_PROFILE=web|desktop|remote|headless`：从内置 profile 装配；
- `PARTNER_COMPOSITION=/path/profile.json`：加载手写 profile；
- `PARTNER_COMPOSITION_PATCH=/a.patch.json:/b.patch.json`：按序叠加 patch overlay；
- patch/行只改组合，不改 workspace 运行参数（并发/凭据仍在 workspace config）。

## 当前 bundle 内容

G6 的 bundle 行使用 `markers.py`（无 I/O 的 start/stop/health/describe），先把
profile/patch/dump/isolate/生命周期跑通；桌面壳、远程隧道、web 路由的真实插件在
G10/G15 接入同一行协议，不改变 profile 格式。

## 验收

`tests/test_composition_profiles.py`：profile/bundle 行 id、golden dump 一致、patch overlay
insert/disable/group、isolate 失败不阻断其他行、CLI 输出与函数一致、composer 可按
`PARTNER_PROFILE` 启动；`tests/test_declarative_composition.py` 覆盖 HMR/isolate 细节。
