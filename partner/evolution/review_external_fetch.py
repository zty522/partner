"""Constrained, user-triggered external fetcher for P4 outward learning.

Only whitelisted HTTPS URLs (checked by ``review_curiosity.is_trusted_url``)
are fetched; timeout and byte limits are bounded; the returned text is treated
as untrusted DATA by ``review_curiosity`` (injection stripped, wrapped, never
executed).  No background fetching: called only from a user-triggered API/flow.
"""
from __future__ import annotations

import urllib.request
from typing import Any
from urllib.parse import urlparse

MAX_BYTES = 200_000
TIMEOUT_SECONDS = 12.0
ALLOWED_CONTENT_TYPES = ("text/", "application/json", "application/xml", "application/xhtml")


def fetch_text(url: str, *, workspace: str | None = None, timeout: float = TIMEOUT_SECONDS,
               max_bytes: int = MAX_BYTES) -> dict[str, Any]:
    """Fetch one whitelisted URL as text; raises ValueError on policy/size/type failure."""
    from partner.evolution import review_curiosity

    if not review_curiosity.is_trusted_url(url, workspace=workspace):
        raise ValueError(f"untrusted external URL (not in whitelist): {url}")
    request = urllib.request.Request(url, headers={
        "User-Agent": "Partner-Review/2.0 (+protocol-evolve-v2; user-triggered)",
        "Accept": "text/plain, text/html, application/json;q=0.8, */*;q=0.1",
    })
    with urllib.request.urlopen(request, timeout=float(timeout)) as response:  # noqa: S310 - whitelisted HTTPS only
        final_url = str(response.geturl() or url)
        if not review_curiosity.is_trusted_url(final_url, workspace=workspace):
            raise ValueError(f"redirected to untrusted URL: {final_url}")
        content_type = str(response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if content_type and not any(content_type.startswith(t) for t in ALLOWED_CONTENT_TYPES):
            raise ValueError(f"unsupported content-type: {content_type}")
        raw = response.read(int(max_bytes) + 1)
        if len(raw) > int(max_bytes):
            raw = raw[:int(max_bytes)]
        text = raw.decode("utf-8", errors="replace")
        title = ""
        if "<title" in text.lower():
            import re

            match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
            if match:
                title = re.sub(r"\s+", " ", match.group(1)).strip()[:120]
        return {"text": text, "final_url": final_url, "title": title,
                "content_type": content_type, "bytes": len(raw),
                "host": urlparse(final_url).hostname or ""}


__all__ = ["fetch_text", "MAX_BYTES", "TIMEOUT_SECONDS"]
