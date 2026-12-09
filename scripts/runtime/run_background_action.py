"""Entry point for one durable action subprocess.

The action runs in its own python process, so the composition root must be
installed here: without it the kernel port "adapters" is unbound and every
durable action dies with "background process exited without terminal receipt"
(2026-12-09 regression).  ``partner/runtime/`` must not import ``partner/boot/``
itself (architecture guard: runtime -> boot is an upward edge), which is why
this lives in ``scripts/``.
"""
from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    # A script run by path puts scripts/runtime on sys.path, so put the
    # repository root (two levels up) in front before importing partner.*.
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from partner.boot import composer

    composer.install()
    from partner.runtime.background_actions import run

    run(sys.argv[1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
