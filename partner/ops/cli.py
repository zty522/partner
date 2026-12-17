"""Ops CLI: python -m partner.ops status|diagnostics|privacy|licenses|verify-release."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .diagnostics import collect_diagnostics, write_diagnostics
from .licenses import build_inventory, verify_manifest
from .recovery import recovery_status
from .privacy import privacy_status, update_privacy


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m partner.ops")
    parser.add_argument("--workspace", default="~/partner_workspace")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    sub.add_parser("diagnostics")
    p = sub.add_parser("privacy")
    p.add_argument("--telemetry", choices=["on", "off"])
    sub.add_parser("licenses")
    v = sub.add_parser("verify-release")
    v.add_argument("manifest")
    v.add_argument("--root", default="")
    v.add_argument("--source", default="")
    args = parser.parse_args(argv)
    ws = Path(args.workspace).expanduser()
    if args.command == "status":
        out = {"diagnostics": collect_diagnostics(ws), "recovery": recovery_status(ws),
               "privacy": privacy_status(ws)}
    elif args.command == "diagnostics":
        target = write_diagnostics(ws)
        out = {"written": str(target)}
    elif args.command == "privacy":
        out = update_privacy(ws, telemetry=(args.telemetry == "on")) if args.telemetry else privacy_status(ws)
    elif args.command == "licenses":
        out = build_inventory(Path(__file__).resolve().parents[2])
    else:
        out = verify_manifest(args.manifest, root=args.root or None,
                              allowed_sources=(args.source,) if args.source else None)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.command == "verify-release" and not out.get("ok"):
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
