#!/usr/bin/env python3
"""Worker process entry point: installs the composition root, then runs the worker.

The kernel layer never imports the assembly layer (``partner/boot``); process
entry points install the bindings explicitly.  This wrapper is what the
supervisor spawns instead of ``python -m partner.runtime.shared_worker``.
"""
from __future__ import annotations

import sys


def main() -> int:
    from partner.boot.composer import ensure_installed

    ensure_installed()
    from partner.runtime.shared_worker import main as worker_main

    return worker_main()


if __name__ == "__main__":
    sys.exit(main())
