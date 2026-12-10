"""``python -m partner.boot.dump_config``: print the assembled composition tree.

The output is deterministic (no timestamps, sorted rows) so it can be golden
tested and diffed between profiles / patch overlays.  This is the diagnostic
surface for "what would boot install".
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from .profiles import PROFILES, load_profile, profile_names

SCHEMA_VERSION = 1


def dump_config(profile: str = "web", patches: List[Path] | None = None) -> Dict[str, Any]:
    layers: List[Dict[str, Any]] = []
    for path in patches or []:
        try:
            layers.append(json.loads(Path(path).read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"cannot read patch layer {path}: {exc}")
    rows, applied, bundles = load_profile(profile, extra_layers=layers)
    return {
        "schema_version": SCHEMA_VERSION,
        "profile": profile,
        "bundles": bundles,
        "rows": [
            {"id": row.id, "name": row.name, "module": row.module,
             "factory": row.factory, "inject": list(row.inject),
             "isolate": row.isolate, "disabled": row.disabled,
             "provides": {port: sorted(entries) for port, entries in row.provides.items()},
             "config": dict(row.config)}
            for row in rows
        ],
        "applied_layers": applied,
        "warnings": [] if profile in PROFILES else [f"unknown profile {profile!r}"],
    }


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="web", choices=profile_names())
    parser.add_argument("--patch", action="append", default=[], type=Path,
                        help="ordered patch-layer JSON (repeatable)")
    parser.add_argument("--output", type=Path, default=None,
                        help="write JSON to a file instead of stdout")
    args = parser.parse_args(argv)
    data = dump_config(args.profile, args.patch)
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {args.output}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
