#!/usr/bin/env python3
"""问题53：批量清理 partner 启动脚本中的硬编码 27b env，统一改为 source llm_env.sh。

被改脚本：/home/os/partner_scripts/restart01.sh、~/partner/scripts/{restart01,
restart_and_submit,restart_ollama,restart_worker0,restart_workers,resubmit_e2e,
supervisor_loop}.sh
规则：删除行内包含 PARTNER_OLLAMA 的 export 行；在脚本头部插入
  source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true
（文件不存在时静默跳过，靠 partner/runtime/llm_config.py 兜底）。
"""
import re
from pathlib import Path

ENV_SOURCE = (
    "# (2026-10-23, 问题53) 统一模型配置来源：deploy.sh 生成 llm_env.sh，"
    "消灭各处硬编码 env。\n"
    "source ~/partner_workspace/state/deploy/llm_env.sh 2>/dev/null || true\n"
)

TARGETS = [
    Path("/home/os/partner_scripts/restart01.sh"),
    Path("~/partner/scripts/restart01.sh"),
    Path("~/partner/scripts/restart_and_submit.sh"),
    Path("~/partner/scripts/restart_ollama.sh"),
    Path("~/partner/scripts/restart_worker0.sh"),
    Path("~/partner/scripts/restart_workers.sh"),
    Path("~/partner/scripts/resubmit_e2e.sh"),
    Path("~/partner/scripts/supervisor_loop.sh"),
]

export_re = re.compile(r"^export\s+PARTNER_OLLAMA_\w+=.*$\n?", re.M)

for p in TARGETS:
    if not p.exists():
        print(f"SKIP (missing): {p}")
        continue
    text = p.read_text(encoding="utf-8")
    orig = text
    # 删除硬编码 export 行
    text = export_re.sub("", text)
    # 去残留空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    # 在 #!/bin/bash 后插入 source（若尚未插入）
    if "llm_env.sh" not in text:
        if text.startswith("#!/bin/bash"):
            text = text.replace("#!/bin/bash", "#!/bin/bash\n" + ENV_SOURCE, 1)
        else:
            text = ENV_SOURCE + text
    if text != orig:
        p.write_text(text, encoding="utf-8")
        print(f"FIXED: {p}")
    else:
        print(f"NOCHANGE: {p}")
print("DONE")
