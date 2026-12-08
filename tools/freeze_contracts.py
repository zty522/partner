#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Write / verify the frozen behavioural contracts (Phase 0 guardrails).

`python tools/freeze_contracts.py`         # print current contracts (no write)
`python tools/freeze_contracts.py --write` # rewrite scripts/frozen_contracts.json

The test in tests/test_frozen_contracts.py compares the running code against
the committed JSON and fails on any drift, so changing route values, flow
graphs, event catalog, delivery channels or the JobRecord schema requires an
explicit snapshot update (visible in review).
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

OUT = os.path.join(ROOT, "scripts", "frozen_contracts.json")


def snapshot() -> dict:
    from partner.event_flows.registry import build_flow_registry
    from partner.event_fabric.catalog import build_catalog
    from partner.events import decision, delivery
    from partner.events import core_v1
    from partner.application import models

    flows = build_flow_registry("")
    catalog = build_catalog()
    routes = getattr(decision, "ALLOWED_ROUTES", None)
    canonical = getattr(core_v1, "_CANONICAL_ROUTE", None)
    data = {
        "schema_version": 1,
        "flow_registry_version": flows.version,
        "flow_names": sorted(flows.names()),
        "event_catalog_version": catalog.version,
        "event_names": sorted(catalog.names()),
        "allowed_routes": sorted(routes) if routes is not None else None,
        "canonical_route_map": (
            {str(k): str(v) for k, v in sorted(canonical.items())} if isinstance(canonical, dict) else None
        ),
        "web_delivery_channels": sorted(delivery._WEB_DELIVERY_CHANNELS),
        "job_record_fields": sorted(models.JobRecord.__dataclass_fields__),
    }
    return data


def main(argv: list[str]) -> int:
    data = snapshot()
    if "--write" in argv:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
        print("wrote", OUT)
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)[:4000])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
