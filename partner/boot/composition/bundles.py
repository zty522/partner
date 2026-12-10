"""Reusable bundle row templates (base / web-app / desktop-shell / remote-client).

A bundle is a named list of plugin rows.  Profiles select bundles in order;
profile patch layers then insert/replace/disable rows by id.  Row ids are stable
so patches never break: ``<bundle>.<row>``.
"""
from __future__ import annotations

from typing import Any, Dict, List

MARKER_MODULE = "partner.boot.composition.markers"


def _marker(row_id: str, name: str, *, isolate: bool = True,
            provides: Dict[str, Dict[str, str]] | None = None,
            disabled: bool = False) -> Dict[str, Any]:
    return {
        "id": row_id,
        "name": name,
        "module": MARKER_MODULE,
        "factory": "build",
        "provides": provides or {},
        "inject": [],
        "isolate": isolate,
        "disabled": disabled,
        "config": {"name": row_id},
    }


BUNDLES: Dict[str, List[Dict[str, Any]]] = {
    "base": [
        _marker("base.events", "base: event catalog + ledger"),
        _marker("base.tools", "base: tool pipeline"),
        _marker("base.storage", "base: index/storage"),
    ],
    "web-app": [
        _marker("web.routes", "web: HTTP routes"),
        _marker("web.console", "web: console UI"),
    ],
    "desktop-shell": [
        _marker("desktop.shell", "desktop: shell/tray/updater"),
        _marker("desktop.approvals", "desktop: approval cards"),
    ],
    "remote-client": [
        _marker("remote.client", "remote: tunnel client"),
    ],
}


def bundle_rows(bundle_id: str) -> List[Dict[str, Any]]:
    if bundle_id not in BUNDLES:
        raise KeyError(f"unknown bundle: {bundle_id!r}")
    return [dict(row) for row in BUNDLES[bundle_id]]


__all__ = ["BUNDLES", "MARKER_MODULE", "bundle_rows"]
