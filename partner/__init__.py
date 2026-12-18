"""Partner - an event-driven AI companion runtime."""

# Windows compatibility shims (fcntl / killpg / SIGKILL / fchmod ...); no-op on POSIX.
# Importing it first guarantees the shims exist before any submodule imports them.
from . import _compat as _compat  # noqa: F401

__version__ = "1.3.98"  # keep in sync with pyproject.toml
__author__ = "Partner Team"
