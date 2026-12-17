"""Partner desktop core: local-first launcher, first-run checks, remote extension.

Public surface (all additive; the existing web/executor runtime is reused):

* :mod:`partner.desktop.paths`      — desktop home / workspace / confinement helpers
* :mod:`partner.desktop.first_run`  — non-destructive first-run checks + init
* :mod:`partner.desktop.launcher`   — local core launch plan/runner + PartnerApp protocol
* :mod:`partner.desktop.remote`     — explicit remote extension via ``PartnerHostClient``

Run the launcher with ``python -m partner.desktop.launcher`` (or
``python -m partner.desktop``).
"""
from __future__ import annotations

DESKTOP_PROTOCOL_VERSION = 1
__version__ = "1.0.0"

__all__ = ["DESKTOP_PROTOCOL_VERSION", "__version__"]
