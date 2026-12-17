"""``python -m partner.desktop`` -> launcher CLI."""
from __future__ import annotations

from .launcher import main

if __name__ == "__main__":
    raise SystemExit(main())
