"""External-learning policy helpers (license allowlist, provenance checks)."""
from __future__ import annotations

from typing import Any, Dict

ALLOWED_LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "MPL-2.0"}
DENIED_LICENSES = {"GPL-3.0", "AGPL-3.0", "SSPL-1.0", "UNKNOWN", ""}


def license_allowed(license_id: Any) -> bool:
    text = str(license_id or "").strip()
    if text in ALLOWED_LICENSES:
        return True
    return False


def provenance_ok(record: Dict[str, Any]) -> bool:
    return all(bool(str(record.get(key) or "").strip())
               for key in ("url", "commit", "license", "sha256"))


__all__ = ["ALLOWED_LICENSES", "DENIED_LICENSES", "license_allowed", "provenance_ok"]
