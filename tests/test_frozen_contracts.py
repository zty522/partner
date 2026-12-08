# -*- coding: utf-8 -*-
"""Frozen behavioural contracts (Phase 0 guardrails).

Any change to the flow graphs, event catalog, cycle route vocabulary, delivery
channels, JobRecord schema, or the single-entry shape must be intentional and
visible: update `scripts/frozen_contracts.json` via
`python tools/freeze_contracts.py --write` in the same change.

These tests are the layer-0 safety net that lets the component refactor proceed
without silently changing product behaviour.
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FROZEN = ROOT / "scripts" / "frozen_contracts.json"


def _frozen():
    assert FROZEN.is_file(), "missing scripts/frozen_contracts.json (run tools/freeze_contracts.py --write)"
    return json.loads(FROZEN.read_text(encoding="utf-8"))


def _current():
    from partner.event_flows.registry import build_flow_registry
    from partner.event_fabric.catalog import build_catalog
    from partner.events import decision, delivery
    from partner.events import core_v1
    from partner.application import models

    flows = build_flow_registry("")
    catalog = build_catalog()
    canonical = getattr(core_v1, "_CANONICAL_ROUTE", None)
    return {
        "flow_registry_version": flows.version,
        "flow_names": sorted(flows.names()),
        "event_catalog_version": catalog.version,
        "event_names": sorted(catalog.names()),
        "allowed_routes": sorted(decision.ALLOWED_ROUTES),
        "canonical_route_map": (
            {str(k): str(v) for k, v in sorted(canonical.items())} if isinstance(canonical, dict) else None
        ),
        "web_delivery_channels": sorted(delivery._WEB_DELIVERY_CHANNELS),
        "job_record_fields": sorted(models.JobRecord.__dataclass_fields__),
    }


def test_flow_registry_is_frozen():
    frozen = _frozen()
    cur = _current()
    assert cur["flow_registry_version"] == frozen["flow_registry_version"], (
        "flow graph changed; if intentional run tools/freeze_contracts.py --write"
    )
    assert cur["flow_names"] == frozen["flow_names"]


def test_event_catalog_is_frozen():
    frozen = _frozen()
    cur = _current()
    assert cur["event_catalog_version"] == frozen["event_catalog_version"], (
        "event catalog changed; if intentional run tools/freeze_contracts.py --write"
    )
    assert cur["event_names"] == frozen["event_names"]


def test_cycle_route_vocabulary_is_two_values():
    cur = _current()
    frozen = _frozen()
    assert cur["allowed_routes"] == ["complete", "continue"]
    assert cur["allowed_routes"] == frozen["allowed_routes"]
    # legacy route names may only appear in the canonical mapping, never as the
    # active vocabulary.
    assert cur["canonical_route_map"] == frozen["canonical_route_map"]


def test_delivery_is_web_only():
    cur = _current()
    channels = set(cur["web_delivery_channels"])
    assert "qq" not in channels
    assert "web" in channels
    assert cur["web_delivery_channels"] == _frozen()["web_delivery_channels"]


def test_job_record_schema_is_frozen():
    cur = _current()
    frozen = _frozen()
    assert cur["job_record_fields"] == frozen["job_record_fields"]
    # lease/fencing fields are what make workers restart-safe; keep them.
    fields = set(cur["job_record_fields"])
    for required in ("job_id", "status", "route", "request_id", "lease_owner", "lease_expiry", "fencing_token"):
        assert required in fields, f"JobRecord lost required field {required}"


def test_chat_path_never_creates_jobs():
    """Direct chat is the conversation path: it must not submit work jobs."""
    from partner.web import chat_loop

    src = inspect.getsource(chat_loop)
    assert "orchestrate_submit" not in src, "chat_loop must not create jobs; work goes through /api/turn"
    assert "start_work" not in src


def test_turn_routes_work_through_project_iteration():
    from partner.web import turn

    src = inspect.getsource(turn)
    assert "project_iteration" in src, "the work path must submit project_iteration jobs"


def test_single_web_entry():
    """The product has exactly one user entry page (chat); no /work page file."""
    pages = ROOT / "partner" / "web" / "frontend_src" / "src" / "pages"
    if pages.is_dir():
        names = sorted(p.name for p in pages.glob("*.tsx"))
        assert names == ["Chat.tsx"], f"single-entry contract broken: {names}"
