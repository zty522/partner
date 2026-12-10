"""Compatibility entry: ``python -m partner.boot.dump_config``."""
from __future__ import annotations

from .composition.dump_config import dump_config, main

__all__ = ["dump_config", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
