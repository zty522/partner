"""Convert sanitized CUA screenshots into bounded OpenAI image_url content."""
from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any, Mapping

MAX_WIDTH = 1024
MAX_IMAGE_BYTES = 1_500_000
JPEG_QUALITY = 72


def screenshot_content(screenshot: Any, *, max_width: int = MAX_WIDTH,
                       max_bytes: int = MAX_IMAGE_BYTES) -> list[dict[str, Any]]:
    """Return model content blocks for a CUA screenshot, or [] when unavailable.

    The stored artifact is already redacted by the CUA service; this only
    downscales it and imposes size limits before embedding a data URL.
    """

    if not isinstance(screenshot, Mapping):
        return []
    raw_path = str(screenshot.get("path") or "").strip()
    if not raw_path:
        return []
    path = Path(raw_path).expanduser()
    if not path.is_file():
        return []
    data: bytes = b""
    try:
        from PIL import Image  # Pillow is a workspace dependency for CUA screenshots
        with Image.open(path) as image:
            image = image.convert("RGB")
            if image.width > max_width:
                height = max(1, int(image.height * max_width / image.width))
                image = image.resize((max_width, height))
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
            data = buffer.getvalue()
    except Exception:  # noqa: BLE001 - fall back to raw bytes only when small enough
        try:
            data = path.read_bytes()
        except OSError:
            return []
    if not data or len(data) > max_bytes:
        return []
    mime = "image/jpeg" if data[:3] == b"\xff\xd8\xff" else "image/png"
    url = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    return [
        {"type": "text", "text": "computer_use 返回的截图（已脱敏并降采样）："},
        {"type": "image_url", "image_url": {"url": url}},
    ]


__all__ = ["MAX_IMAGE_BYTES", "MAX_WIDTH", "screenshot_content"]
