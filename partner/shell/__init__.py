"""Shell capability seam."""

from .seam import (
    ERR_SHELL_DENIED,
    ERR_SHELL_IO,
    ERR_SHELL_NOT_FOUND,
    NullShell,
    Shell,
    ShellError,
    ShellResult,
    SubprocessShell,
    describe_shell,
)

__all__ = [
    "ERR_SHELL_DENIED",
    "ERR_SHELL_IO",
    "ERR_SHELL_NOT_FOUND",
    "NullShell",
    "Shell",
    "ShellError",
    "ShellResult",
    "SubprocessShell",
    "describe_shell",
]
