"""Small dependency-free JSON Schema subset validator for evidence_gate.

The component is intentionally independent of Partner host modules: its contract,
ledger-entry and verdict schemas are the public boundary and are validated here.
Only the keywords used by the three schemas are implemented.
"""
from __future__ import annotations

import re
from typing import Any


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
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches(value: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        return any(_matches(value, item) for item in expected)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _validate(value: Any, schema: Any, path: str, errors: list[str]) -> None:
    if not isinstance(schema, dict):
        return
    if "type" in schema and not _matches(value, schema["type"]):
        errors.append(f"{path or '$'}: expected {schema['type']}, got {_type_name(value)}")
        return
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path or '$'}: must equal {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path or '$'}: must be one of {schema['enum']!r}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            errors.append(f"{path or '$'}: shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            errors.append(f"{path or '$'}: longer than {schema['maxLength']}")
        if "pattern" in schema and not re.search(str(schema["pattern"]), value):
            errors.append(f"{path or '$'}: does not match pattern")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path or '$'}: below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path or '$'}: above maximum {schema['maximum']}")
    if isinstance(value, dict):
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{path or '$'}: missing required {key}")
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            if key in props:
                _validate(item, props[key], child, errors)
            elif additional is False:
                errors.append(f"{child}: additional property not allowed")
            elif isinstance(additional, dict):
                _validate(item, additional, child, errors)
    if isinstance(value, list):
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                _validate(item, item_schema, f"{path}[{index}]", errors)
        elif isinstance(item_schema, list):
            for index, (item, sub) in enumerate(zip(value, item_schema)):
                _validate(item, sub, f"{path}[{index}]", errors)


def validate(value: Any, schema: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    _validate(value, schema, "", errors)
    return errors
