"""Text/parameter redaction and screenshot artifact sanitisation for CUA."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from pathlib import Path
from typing import Any, Mapping

from .errors import CuaError

SENSITIVE_KEY_RE = re.compile(
    r"(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|authorization|private[-_]?key)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
_KEY_VALUE_RE = re.compile(
    r"(?i)\b(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|authorization)"
    r"\s*([:=])\s*([^\s,;\"']+)"
)
_MAX_TEXT = 4000


def redact_text(value: Any, *, limit: int = _MAX_TEXT) -> str:
    text = str(value if value is not None else "")
    text = _BEARER_RE.sub("Bearer ***", text)
    text = _KEY_VALUE_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    text = _EMAIL_RE.sub("[redacted-email]", text)
    if len(text) > limit:
        text = text[:limit] + f"…(clipped, {len(text)} chars)"
    return text


def _redact_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "…"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if SENSITIVE_KEY_RE.search(str(key)):
                out[str(key)] = "***"
            else:
                out[str(key)] = _redact_value(item, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, depth=depth + 1) for item in list(value)[:50]]
    if isinstance(value, str):
        clipped = value if len(value) <= 240 else value[:240] + f"…(clipped, {len(value)} chars)"
        return redact_text(clipped, limit=400)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(repr(value)[:200], limit=240)


def summarise_params(params: Any) -> dict[str, Any]:
    return _redact_value(params if isinstance(params, Mapping) else {})


def params_digest(params: Any) -> str:
    raw = json.dumps(params if isinstance(params, Mapping) else {}, ensure_ascii=False,
                     sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _regions(raw: Any) -> list[dict[str, int]]:
    out: list[dict[str, int]] = []
    seen: set[tuple[int, int, int, int]] = set()
    if not isinstance(raw, list):
        return out
    for item in raw[:20]:
        if not isinstance(item, Mapping):
            continue
        try:
            x, y, w, h = int(item.get("x")), int(item.get("y")), int(item.get("w")), int(item.get("h"))
        except (TypeError, ValueError):
            continue
        key = (max(0, x), max(0, y), w, h)
        if w > 0 and h > 0 and key not in seen:
            seen.add(key)
            out.append({"x": key[0], "y": key[1], "w": w, "h": h})
    return out


def sanitize_screenshot(data: bytes, *, target: Path, redact_regions: Any = None,
                        max_bytes: int = 5 * 1024 * 1024) -> dict[str, Any]:
    """Strip metadata, apply black redaction rectangles, write a PNG artifact."""

    if not data:
        raise CuaError("invalid_screenshot", "screenshot is empty", 400)
    if len(data) > max_bytes:
        raise CuaError("screenshot_too_large", f"screenshot exceeds {max_bytes} bytes", 400)
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - Pillow is part of the env
        raise CuaError("screenshot_unavailable", "Pillow is required to sanitize screenshots", 500) from exc
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        image = image.convert("RGB")
    except Exception as exc:  # noqa: BLE001 - invalid image is a client error
        raise CuaError("invalid_screenshot", f"invalid image: {type(exc).__name__}", 400) from exc
    masks: list[dict[str, int]] = []
    for region in _regions(redact_regions):
        x, y, w, h = region["x"], region["y"], region["w"], region["h"]
        if x >= image.width or y >= image.height:
            continue
        box = (x, y, min(image.width, x + w), min(image.height, y + h))
        image.paste((0, 0, 0), box)
        masks.append(region)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    image.save(tmp, format="PNG", compress_level=3)
    tmp.replace(target)
    raw = target.read_bytes()
    return {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "path": str(target),
        "bytes": len(raw),
        "width": image.width,
        "height": image.height,
        "redacted_regions": masks,
    }


def decode_screenshot_base64(raw: Any, *, max_bytes: int) -> bytes:
    text = str(raw or "").strip()
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    try:
        data = base64.b64decode(text, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise CuaError("invalid_screenshot", "screenshot_base64 is not valid base64", 400) from exc
    if len(data) > max_bytes:
        raise CuaError("screenshot_too_large", f"screenshot exceeds {max_bytes} bytes", 400)
    return data


__all__ = ["SENSITIVE_KEY_RE", "redact_text", "summarise_params", "params_digest",
           "sanitize_screenshot", "decode_screenshot_base64"]
