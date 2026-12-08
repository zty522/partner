"""Zero-dependency JSON Schema subset validator (component protocol v1).

This module intentionally implements only the subset of JSON Schema that the
Partner component manifests use.  It does **not** import ``jsonschema`` or any
other third-party package: the repository must be able to validate components
in a bare Python environment.

Supported keywords
------------------
``type`` (string or list of strings; ``integer``/``number``/``boolean``/
``string``/``array``/``object``/``null``), ``properties``, ``required``,
``additionalProperties`` (``false`` or sub-schema), ``items`` (schema or list),
``enum``, ``const``, ``pattern`` (JSON Schema ``re.search`` semantics),
``minLength``, ``maxLength``, ``minimum``, ``maximum``.

Ignored keywords: ``default``, ``description``, ``title``, ``$schema``,
``$id``, ``examples`` and anything unknown (forward compatible).

Error shape
-----------
``validate()`` returns a list of JSON-serializable dicts::

    [{"path": "name", "message": "pattern"},
     {"path": "provides.tool", "message": "type"}]

``path`` is the *instance* path (root is ``""``), ``message`` is the failing
keyword.  :func:`format_error` renders the protocol's ``name: pattern`` form.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# Keywords the validator understands; anything else is ignored on purpose.
SUPPORTED_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "const",
        "pattern",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
    }
)


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "integer":
        # bool is an int subclass in Python but not an integer in JSON.
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "null":
        return value is None
    # Unknown type names are not enforced (forward compatible).
    return True


def _child(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _error(errors: List[Dict[str, str]], path: str, message: str) -> None:
    errors.append({"path": path, "message": message})


def validate(instance: Any, schema: Any, path: str = "") -> List[Dict[str, str]]:
    """Validate ``instance`` against the JSON Schema subset ``schema``.

    Returns a (possibly empty) list of structured errors; never raises for
    invalid *instances* (invalid schema constructs are ignored defensively).
    """

    errors: List[Dict[str, str]] = []
    _validate(instance, schema, path, errors)
    return errors


def is_valid(instance: Any, schema: Any) -> bool:
    """Convenience shorthand: ``not validate(instance, schema)``."""

    return not validate(instance, schema)


def _validate(instance: Any, schema: Any, path: str, errors: List[Dict[str, str]]) -> None:
    if not isinstance(schema, dict):
        return

    # ── type ────────────────────────────────────────────────────────────
    if "type" in schema:
        expected = schema["type"]
        expected_types = expected if isinstance(expected, list) else [expected]
        if not any(_matches_type(instance, t) for t in expected_types if isinstance(t, str)):
            _error(errors, path, "type")
            # No point checking string/number/object keywords after a type
            # mismatch: the instance is simply not the declared shape.
            return

    # ── const / enum ────────────────────────────────────────────────────
    if "const" in schema and instance != schema["const"]:
        _error(errors, path, "const")

    if "enum" in schema:
        enum = schema["enum"]
        if isinstance(enum, list) and not any(instance == candidate for candidate in enum):
            _error(errors, path, "enum")

    # ── string keywords ─────────────────────────────────────────────────
    if isinstance(instance, str):
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            try:
                if re.search(pattern, instance) is None:
                    _error(errors, path, "pattern")
            except re.error:
                # A broken schema pattern must not crash validation.
                pass
        min_length = schema.get("minLength")
        if isinstance(min_length, int) and len(instance) < min_length:
            _error(errors, path, "minLength")
        max_length = schema.get("maxLength")
        if isinstance(max_length, int) and len(instance) > max_length:
            _error(errors, path, "maxLength")

    # ── numeric keywords ────────────────────────────────────────────────
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        minimum = schema.get("minimum")
        if isinstance(minimum, (int, float)) and instance < minimum:
            _error(errors, path, "minimum")
        maximum = schema.get("maximum")
        if isinstance(maximum, (int, float)) and instance > maximum:
            _error(errors, path, "maximum")

    # ── array keywords ──────────────────────────────────────────────────
    if isinstance(instance, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(instance):
                _validate(item, items, f"{path}[{index}]", errors)
        elif isinstance(items, list):
            for index, (item, item_schema) in enumerate(zip(instance, items)):
                _validate(item, item_schema, f"{path}[{index}]", errors)

    # ── object keywords ─────────────────────────────────────────────────
    if isinstance(instance, dict):
        properties = schema.get("properties")
        properties = properties if isinstance(properties, dict) else {}

        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in instance:
                    _error(errors, _child(path, key), "required")

        for key, sub_schema in properties.items():
            if key in instance:
                _validate(instance[key], sub_schema, _child(path, key), errors)

        if "additionalProperties" in schema:
            additional = schema["additionalProperties"]
            extras = [key for key in instance if key not in properties]
            if additional is False:
                for key in extras:
                    _error(errors, _child(path, key), "additionalProperties")
            elif isinstance(additional, dict):
                for key in extras:
                    _validate(instance[key], additional, _child(path, key), errors)


def format_error(error: Dict[str, str]) -> str:
    """Render one validator error as the protocol's ``path: message`` form."""

    path = error.get("path") or "manifest"
    return f"{path}: {error.get('message')}"


def format_errors(errors: List[Dict[str, str]]) -> str:
    """Render several validator errors into one compact string."""

    return "; ".join(format_error(err) for err in errors)


def validate_manifest(manifest: Any) -> List[Dict[str, str]]:
    """Validate a manifest dict against the component JSON Schema.

    The schema is loaded lazily from :mod:`partner.spec.loader` so this module
    stays usable stand-alone (copy/paste into another project, unit tests).
    """

    from partner.spec.loader import load_schema  # local import avoids a cycle

    return validate(manifest, load_schema("component"))
