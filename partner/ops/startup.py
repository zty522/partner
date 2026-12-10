"""Startup failure attribution: turn a low-level error into cause + next action."""

from __future__ import annotations

import errno
from typing import Any, Dict


def explain(exc: BaseException, *, stage: str = "") -> Dict[str, Any]:
    text = f"{type(exc).__name__}: {exc}"
    cause = "unknown"
    action = "查看日志定位；不要盲目重试"
    retryable = False
    if isinstance(exc, ModuleNotFoundError):
        cause = "missing_dependency"
        action = "安装缺失依赖或检查 PYTHONPATH，然后重启"
        retryable = True
    elif isinstance(exc, PermissionError):
        cause = "permission"
        action = "修正 workspace/config/token 文件权限（最小 0600）后重启"
    elif isinstance(exc, OSError) and getattr(exc, "errno", None) == errno.EADDRINUSE:
        cause = "port_in_use"
        action = "停止占用端口的旧进程或修改 PARTNER_WEB_PORT"
        retryable = True
    elif isinstance(exc, (ValueError, KeyError)) and stage in {"config", "composition", "auth"}:
        cause = "invalid_config"
        action = "运行 dump-config/doctor 校验配置与 composition"
    elif "token" in str(exc).lower() or stage == "auth":
        cause = "auth"
        action = "检查 PARTNER_HOST_TOKEN / state/host/token 是否存在且可读"
    return {"stage": stage, "error": text[:800], "cause": cause,
            "next_action": action, "retryable": retryable}


__all__ = ["explain"]
