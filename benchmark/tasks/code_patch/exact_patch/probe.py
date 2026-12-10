"""Probe: exact unified-diff application writes only allowlisted targets."""
from __future__ import annotations

import tempfile
from pathlib import Path

PATCH = """--- a/mod.py
+++ b/mod.py
@@ -1,1 +1,1 @@
-VALUE = 1
+VALUE = 2
"""


def run(fixtures_dir: Path) -> dict:
    from partner.evolution.code_invention_lab import _apply_exact_unified_diff

    with tempfile.TemporaryDirectory(prefix="bench-exact-") as tmp:
        repo = Path(tmp)
        target = repo / "mod.py"
        target.write_text("VALUE = 1\n", encoding="utf-8")
        ok, status = _apply_exact_unified_diff(repo, PATCH, ["mod.py"])
        applied = target.read_text(encoding="utf-8").strip()
        other = repo / "other.py"
        other.write_text("KEEP = 1\n", encoding="utf-8")
        rejected, _ = _apply_exact_unified_diff(repo, PATCH, ["other.py"])
    checks = {"applied": ok is True and applied == "VALUE = 2",
              "allowlist_rejects": rejected is False}
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"checks": checks, "status": str(status)[:200]}}
