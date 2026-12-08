"""Tool descriptor v1: the machine-readable contract a model can call.

A tool body only executes.  All policy (approval, sandbox, timeout, audit)
lives in ``ToolPipeline``; the descriptor is what the pipeline and the LLM
see.  Contract: ``partner/spec/schemas/tool.schema.json``.

Only the JSON-Schema subset named by the spec is supported for ``inputs``:
``type=object`` + ``properties`` / ``required`` / ``additionalProperties`` /
``items`` / ``enum`` / ``const`` / ``description`` (and a few optional
constraints the fallback validator understands).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

#: ``^[a-z][a-z0-9_]{1,63}$`` -- matches tool.schema.json.
TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

#: Allowed ``side_effects`` values, ordered from pure to most dangerous.
SIDE_EFFECTS = ("none", "read", "write", "network", "execute")

DESCRIPTION_MIN_LENGTH = 8
DESCRIPTION_MAX_LENGTH = 400
DEFAULT_TIMEOUT_SECONDS = 60.0
TIMEOUT_MIN_SECONDS = 1.0
TIMEOUT_MAX_SECONDS = 600.0


@dataclass(frozen=True)
class ToolDescriptor:
    """Immutable description of one tool.

    Mirrors ``tool.schema.json``.  ``inputs`` is a JSON Schema object that
    describes the *arguments* of the call, not the descriptor itself.
    """

    name: str
    description: str
    inputs: dict[str, Any]
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    side_effects: str = "none"
    requires_approval: bool = False
    tags: tuple[str, ...] = ()


class Tool(Protocol):
    """The body a pipeline executes.

    ``execute`` may be a coroutine function; the pipeline awaits it when
    needed, so sync implementations wrapped in ``async def`` are fine too.
    """

    descriptor: ToolDescriptor

    async def execute(self, call: Any, ctx: dict[str, Any]) -> Any:  # pragma: no cover - protocol
        ...


def validate_descriptor(descriptor: ToolDescriptor) -> list[str]:
    """Return a list of human-readable schema violations (empty == valid).

    Mirrors the constraints in ``tool.schema.json``.  This is a *descriptor*
    check only; it does not validate the tool body.
    """
    errors: list[str] = []
    if not isinstance(descriptor, ToolDescriptor):
        return ["descriptor: must be a ToolDescriptor instance"]

    name = descriptor.name
    if not isinstance(name, str) or not TOOL_NAME_RE.match(name):
        errors.append("name: must match ^[a-z][a-z0-9_]{1,63}$")

    description = descriptor.description
    if not isinstance(description, str):
        errors.append("description: must be a string")
    elif not (DESCRIPTION_MIN_LENGTH <= len(description) <= DESCRIPTION_MAX_LENGTH):
        errors.append(
            "description: length must be between "
            f"{DESCRIPTION_MIN_LENGTH} and {DESCRIPTION_MAX_LENGTH} characters"
        )

    inputs = descriptor.inputs
    if not isinstance(inputs, dict):
        errors.append("inputs: must be a JSON Schema object (dict)")
    elif inputs.get("type") != "object":
        errors.append("inputs: must declare type=object")
    elif "properties" in inputs and not isinstance(inputs["properties"], dict):
        errors.append("inputs.properties: must be an object")

    if not isinstance(descriptor.timeout_seconds, (int, float)) or isinstance(
        descriptor.timeout_seconds, bool
    ):
        errors.append("timeout_seconds: must be a number")
    elif not (TIMEOUT_MIN_SECONDS <= descriptor.timeout_seconds <= TIMEOUT_MAX_SECONDS):
        errors.append("timeout_seconds: must be between 1 and 600")

    if descriptor.side_effects not in SIDE_EFFECTS:
        errors.append(f"side_effects: must be one of {', '.join(SIDE_EFFECTS)}")

    if not isinstance(descriptor.requires_approval, bool):
        errors.append("requires_approval: must be a boolean")

    tags = descriptor.tags
    if not isinstance(tags, (tuple, list)) or not all(isinstance(tag, str) for tag in tags):
        errors.append("tags: must be a sequence of strings")

    return errors


def as_llm_tool(descriptor: ToolDescriptor) -> dict[str, Any]:
    """Render a descriptor for a model's tools array: name/description/schema."""
    return {
        "name": descriptor.name,
        "description": descriptor.description,
        "input_schema": descriptor.inputs,
    }


def coerce_descriptor(value: Any) -> ToolDescriptor:
    """Best-effort conversion used by the registry (tools may carry attrs)."""
    if isinstance(value, ToolDescriptor):
        return value
    descriptor = getattr(value, "descriptor", None)
    if isinstance(descriptor, ToolDescriptor):
        return descriptor
    raise TypeError("object does not expose a ToolDescriptor as .descriptor")


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "DESCRIPTION_MAX_LENGTH",
    "DESCRIPTION_MIN_LENGTH",
    "SIDE_EFFECTS",
    "TIMEOUT_MAX_SECONDS",
    "TIMEOUT_MIN_SECONDS",
    "TOOL_NAME_RE",
    "Tool",
    "ToolDescriptor",
    "as_llm_tool",
    "coerce_descriptor",
    "validate_descriptor",
]
