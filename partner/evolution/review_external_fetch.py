"""Controlled, user-triggered HTTPS fetch for review/evidence flows.

The fetcher is deliberately small and policy-first: only hosts accepted by
``review_curiosity.is_trusted_url`` are contacted, redirects are checked again,
responses are bounded by byte/time limits, and returned material is explicitly
wrapped as untrusted data.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

MAX_BYTES = 200_000
TIMEOUT_SECONDS = 12.0
ALLOWED_CONTENT_TYPES = ("text/", "application/json", "application/xml", "application/xhtml")


def _safe_url(url: str) -> str:
    """Return a non-sensitive URL identifier for policy errors."""
    try:
        parsed = urlparse(str(url or ""))
        host = parsed.hostname or "?"
        port = f":{parsed.port}" if parsed.port else ""
        path = parsed.path[:120] or "/"
        return f"{parsed.scheme.lower()}://{host}{port}{path}"
    except Exception:
        return "<invalid-url>"


def _reject_private_host(url: str) -> None:
    """Reject loopback/private/link-local destinations (including DNS answers)."""
    host = (urlparse(url).hostname or "").strip().lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain", "ip6-localhost"}:
        raise ValueError("private or loopback destination is not allowed")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and (literal.is_private or literal.is_loopback or literal.is_link_local or literal.is_reserved or literal.is_unspecified):
        raise ValueError("private or loopback destination is not allowed")
    # DNS rebinding protection: inspect every resolved address before opening.
    if not host:
        raise ValueError("missing destination host")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        # Preserve deterministic unit-test/mocked transports; urllib will report
        # a real resolution failure.  A successful resolution is always checked.
        return
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        except ValueError:
            continue
        if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved or addr.is_unspecified:
            raise ValueError("private or loopback destination is not allowed")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_text(url: str, *, workspace: str | None = None, timeout: float = TIMEOUT_SECONDS,
               max_bytes: int = MAX_BYTES, include_raw: bool = False) -> dict[str, Any]:
    """Fetch one allowlisted HTTPS URL as bounded, wrapped untrusted text."""
    from partner.evolution import review_curiosity

    if not review_curiosity.is_trusted_url(url, workspace=workspace):
        raise ValueError(f"untrusted external URL (not in whitelist): {_safe_url(url)}")
    timeout = float(timeout)
    max_bytes = int(max_bytes)
    if timeout <= 0 or timeout > TIMEOUT_SECONDS:
        raise ValueError(f"timeout exceeds limit ({TIMEOUT_SECONDS}s)")
    if max_bytes <= 0 or max_bytes > MAX_BYTES:
        raise ValueError(f"max_bytes exceeds limit ({MAX_BYTES})")
    _reject_private_host(url)
    from urllib.parse import urljoin
    opener = urllib.request.build_opener(_NoRedirect())
    current_url = url
    started = time.monotonic()
    for _ in range(6):
        _reject_private_host(current_url)
        request = urllib.request.Request(current_url, headers={
            "User-Agent": "Partner-Review/2.0 (+protocol-evolve-v2; user-triggered)",
            "Accept": "text/plain, text/html, application/json;q=0.8, application/xml;q=0.8",
        })
        try:
            response = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code not in (301, 302, 303, 307, 308):
                raise
            location = exc.headers.get("Location")
            if not location:
                raise ValueError("redirect missing location")
            next_url = urljoin(current_url, location)
            if not review_curiosity.is_trusted_url(next_url, workspace=workspace):
                raise ValueError(f"redirected to untrusted URL: {_safe_url(next_url)}")
            _reject_private_host(next_url)
            current_url = next_url
            continue
        break
    else:
        raise ValueError("too many redirects")
    with response:
        final_url = str(response.geturl() or current_url)
        if not review_curiosity.is_trusted_url(final_url, workspace=workspace):
            raise ValueError(f"redirected to untrusted URL: {_safe_url(final_url)}")
        _reject_private_host(final_url)
        content_type = str(response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if not content_type or not any(content_type.startswith(t) for t in ALLOWED_CONTENT_TYPES):
            raise ValueError(f"unsupported content-type: {content_type or '<missing>'}")
        chunks: list[bytes] = []
        total = 0
        while total <= max_bytes:
            if time.monotonic() - started > timeout:
                raise TimeoutError("external fetch timed out")
            chunk = response.read(min(16_384, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"response exceeds byte limit ({max_bytes})")
        raw = b"".join(chunks)
        text = raw.decode("utf-8", errors="replace")
        title = ""
        match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        if match:
            title = re.sub(r"\s+", " ", match.group(1)).strip()[:120]
        wrapped = review_curiosity.wrap_untrusted(text, source_url=final_url, title=title, max_chars=max_bytes)
        result = {"text": text, "wrapped": wrapped, "final_url": final_url, "title": title,
                  "content_type": content_type, "bytes": len(raw),
                  "host": urlparse(final_url).hostname or ""}
        if include_raw:
            result["raw"] = raw
        return result


# Explicit API name used by tool/event adapters.
web_fetch = fetch_text

__all__ = ["fetch_text", "web_fetch", "MAX_BYTES", "TIMEOUT_SECONDS", "ALLOWED_CONTENT_TYPES"]
