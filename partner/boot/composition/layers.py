"""Ordered patch layers over the profile's plugin rows.

A layer is a JSON document ``{"patch": [...]}`` applied in order, mirroring
Cordis' ``cordis.patch.yml`` idea.  Supported operations:

* ``{"op": "replace", "id": ..., "set": {...row fields...}}`` — merge fields;
* ``{"op": "remove", "id": ...}``;
* ``{"op": "insert", "before"/"after": id, "plugin": {...}}``;
* ``{"op": "group", "name": ..., "ids": [...]}`` — declare a named group;
* ``{"op": "disable", "id": ...}`` / ``{"op": "enable", "id": ...}``.

Rows are rebuilt so the result is a plain list again.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List

from .rows import CompositionError, PluginRow


def _find(rows: List[PluginRow], row_id: str) -> int:
    for index, row in enumerate(rows):
        if row.id == row_id:
            return index
    raise CompositionError(f"layer references unknown row {row_id!r}")


def apply_layers(rows: List[PluginRow], layers: List[Dict[str, Any]]) -> tuple[List[PluginRow], List[Dict[str, Any]]]:
    """Apply patch layers in order; returns (rows, applied-step log)."""

    result = [PluginRow.from_dict(row.to_dict()) for row in rows]
    applied: List[Dict[str, Any]] = []
    for layer_index, layer in enumerate(layers):
        steps = layer.get("patch") if isinstance(layer, dict) else None
        if not isinstance(steps, list):
            raise CompositionError(f"layer {layer_index}: requires an object field 'patch' (list)")
        for step_index, step in enumerate(steps):
            if not isinstance(step, dict):
                raise CompositionError(f"layer {layer_index}.{step_index}: step must be an object")
            op = str(step.get("op") or "").strip()
            where = f"layer {layer_index}.{step_index} ({op})"
            if op in {"replace", "disable", "enable"}:
                row_id = str(step.get("id") or "")
                index = _find(result, row_id)
                if op == "replace":
                    merged = copy.deepcopy(result[index].to_dict())
                    payload = step.get("set") or {}
                    if not isinstance(payload, dict):
                        raise CompositionError(f"{where}: 'set' must be an object")
                    unknown = set(payload) - set(merged)
                    if unknown:
                        raise CompositionError(f"{where}: unknown row fields {sorted(unknown)}")
                    merged.update(copy.deepcopy(payload))
                    result[index] = PluginRow.from_dict(merged)
                else:
                    result[index].disabled = op == "disable"
                applied.append({"op": op, "id": row_id, "where": where})
            elif op == "remove":
                row_id = str(step.get("id") or "")
                index = _find(result, row_id)
                result.pop(index)
                applied.append({"op": op, "id": row_id, "where": where})
            elif op == "insert":
                row = PluginRow.from_dict(step.get("plugin"))
                if any(existing.id == row.id for existing in result):
                    raise CompositionError(f"{where}: duplicate row id {row.id!r}")
                anchor = str(step.get("before") or step.get("after") or "")
                if anchor:
                    position = _find(result, anchor) + (1 if step.get("after") else 0)
                    result.insert(position, row)
                else:
                    result.append(row)
                applied.append({"op": op, "id": row.id, "where": where})
            elif op == "group":
                applied.append({"op": op, "name": str(step.get("name") or ""),
                                "ids": [str(value) for value in (step.get("ids") or [])],
                                "where": where})
            else:
                raise CompositionError(f"{where}: unsupported op {op!r}")
    return result, applied
