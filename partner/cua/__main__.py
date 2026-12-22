"""CLI entry point for ``python -m partner.cua``."""
from .mcp_server import main

if __name__ == "__main__":
    raise SystemExit(main())
