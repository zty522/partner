"""Third-party/license inventory and release-manifest hash verification."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

_KNOWN_LICENSES = {
    "flask": "BSD-3-Clause", "werkzeug": "BSD-3-Clause", "jinja2": "BSD-3-Clause",
    "click": "BSD-3-Clause", "itsdangerous": "BSD-3-Clause", "markupsafe": "BSD-3-Clause",
    "pillow": "MIT-CMU", "pytest": "MIT", "pytest-asyncio": "Apache-2.0",
    "requests": "Apache-2.0", "urllib3": "MIT", "charset-normalizer": "MIT", "idna": "BSD-3-Clause",
    "certifi": "MPL-2.0", "numpy": "BSD-3-Clause", "pyyaml": "MIT", "packaging": "Apache-2.0",
    "python-dotenv": "BSD-3-Clause", "openai": "Apache-2.0", "httpx": "BSD-3-Clause",
    "pydantic": "MIT", "anyio": "MIT", "sniffio": "MIT", "h11": "MIT", "httpcore": "BSD-3-Clause",
    "distro": "Apache-2.0", "jiter": "MIT", "tqdm": "MPL-2.0", "typing-extensions": "PSF-2.0",
    "annotated-types": "MIT", "pydantic-core": "MIT", "beautifulsoup4": "MIT", "soupsieve": "MIT",
    "lxml": "BSD-3-Clause", "playwright": "Apache-2.0", "greenlet": "MIT", "pyee": "MIT",
}


def _parse_requirements(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = re.match(r"^([A-Za-z0-9_.\-]+)", line)
        if not match:
            continue
        name = match.group(1).lower()
        spec = line[len(match.group(1)):].strip()
        rows.append({
            "name": name,
            "spec": spec,
            "license": _KNOWN_LICENSES.get(name, "UNKNOWN (verify before release)"),
            "direct": True,
        })
    return rows


def _installed_packages() -> list[dict[str, Any]]:
    try:
        from importlib import metadata
    except ImportError:  # pragma: no cover
        return []
    out: list[dict[str, Any]] = []
    for dist in metadata.distributions():
        name = (dist.metadata.get("Name") or "").strip()
        if not name:
            continue
        key = name.lower().replace("_", "-")
        lic = (dist.metadata.get("License-Expression") or dist.metadata.get("License") or "").strip()
        if not lic or len(lic) > 80:
            lic = _KNOWN_LICENSES.get(key, lic[:80] if lic else "UNKNOWN")
        out.append({"name": name, "version": dist.version, "license": lic})
    return sorted(out, key=lambda r: r["name"].lower())


def build_inventory(repo_root: str | Path) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    reqs: list[dict[str, Any]] = []
    for name in ("requirements.txt", "requirements_dev.txt"):
        path = root / name
        if path.is_file():
            for row in _parse_requirements(path.read_text(encoding="utf-8")):
                row["source"] = name
                reqs.append(row)
    pyproject = root / "pyproject.toml"
    project_license = "UNKNOWN"
    if (root / "LICENSE").is_file():
        head = (root / "LICENSE").read_text(encoding="utf-8", errors="replace")[:400]
        if "Apache License" in head:
            project_license = "Apache-2.0"
        elif "MIT License" in head or "Permission is hereby granted" in head:
            project_license = "MIT"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8")
        try:
            import tomllib  # Python 3.11+; fallback regex below for 3.10
        except ImportError:
            tomllib = None  # type: ignore[assignment]
        dep_names: list[str] = []
        if tomllib is not None:
            try:
                dep_names = list((tomllib.loads(text).get("project") or {}).get("dependencies") or [])
            except Exception:  # noqa: BLE001
                dep_names = []
        if not dep_names:
            block = re.search(r'dependencies\s*=\s*\[(.*?)\]', text, re.S)
            if block:
                dep_names = re.findall(r'"([^"]+)"', block.group(1))
        for line in dep_names:
            row = _parse_requirements(str(line))
            for item in row:
                item["source"] = "pyproject.toml"
                reqs.append(item)
        m = re.search(r'license\s*=\s*\{[^}]*text\s*=\s*"([^"]+)"', text)
        if m:
            project_license = m.group(1)
        m2 = re.search(r'license\s*=\s*"([^"]+)"', text)
        if m2:
            project_license = m2.group(1)
    installed = _installed_packages()
    by_name = {r["name"].lower().replace("_", "-"): r for r in installed}
    for row in reqs:
        if str(row.get("license") or "").startswith("UNKNOWN"):
            found = by_name.get(str(row["name"]).lower().replace("_", "-"))
            if found and found.get("license") and not str(found["license"]).startswith("UNKNOWN"):
                row["license"] = found["license"]
                row["license_source"] = "installed-metadata"
    return {
        "schema_version": 1,
        "project": {"name": "partner", "license": project_license},
        "direct_dependencies": reqs,
        "installed_count": len(installed),
        "installed": installed,
        "unknown_licenses": [r["name"] for r in reqs if r["license"].startswith("UNKNOWN")],
        "note": "Inventory is generated from repo requirements + local importlib metadata; "
                "verify versions/sublicenses before a public release.",
    }


def verify_manifest(manifest_path: str | Path, *, root: str | Path | None = None,
                    allowed_sources: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Verify files listed in a JSON manifest (``{"files": {rel: sha256}}``)."""
    path = Path(manifest_path)
    base = Path(root).resolve() if root else path.parent
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"manifest unreadable: {type(exc).__name__}", "checked": 0}
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict) or not files:
        return {"ok": False, "error": "manifest has no files map", "checked": 0}
    results: list[dict[str, Any]] = []
    ok = True
    for rel, expected in sorted(files.items()):
        target = (base / rel)
        try:
            target.resolve().relative_to(base.resolve())
        except ValueError:
            results.append({"path": rel, "ok": False, "error": "path escapes root"})
            ok = False
            continue
        if not target.is_file():
            results.append({"path": rel, "ok": False, "error": "missing"})
            ok = False
            continue
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        match = actual == str(expected)
        results.append({"path": rel, "ok": match, "sha256": actual,
                        "expected": str(expected)})
        ok = ok and match
    source = None
    if allowed_sources is not None:
        source = str(data.get("source") or "")
        if source not in allowed_sources:
            ok = False
    return {"ok": ok, "checked": len(results), "results": results,
            "source": source, "root": str(base)}


def write_manifest(root: str | Path, rel_paths: list[str], out: str | Path,
                   *, source: str = "", extra: dict[str, Any] | None = None) -> Path:
    base = Path(root).resolve()
    files: dict[str, str] = {}
    for rel in rel_paths:
        target = (base / rel)
        if target.is_file():
            files[rel] = hashlib.sha256(target.read_bytes()).hexdigest()
    payload = {"schema_version": 1, "source": source, "files": files}
    if extra:
        payload.update(extra)
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


__all__ = ["build_inventory", "verify_manifest", "write_manifest"]
