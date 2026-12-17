#!/usr/bin/env python3
"""Verify a Partner Windows package/install directory against SHA256SUMS + manifest.

Checks
------
1. ``SHA256SUMS`` parses as ``<64-hex>  <relative/path>`` lines (``sha256sum``
   format), paths are relative, contain no ``..`` and stay inside the package;
2. every listed file exists and its SHA256 matches;
3. ``manifest.json`` is listed in ``SHA256SUMS``, its schema/version are sane,
   and its per-file list agrees exactly with ``SHA256SUMS`` (minus
   ``manifest.json``);
4. the manifest's ``aggregate_sha256`` matches a recomputation over its files;
5. with ``--strict`` no unlisted payload files exist (``SHA256SUMS`` itself is
   the only allowed extra).

Exit codes: 0 ok, 1 verification failed, 2 usage/IO error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

SCHEMA = "partner.desktop.windows_manifest/v1"
MANIFEST_NAME = "manifest.json"
SUMS_NAME = "SHA256SUMS"
LINE_RE = re.compile(r"^([0-9a-fA-F]{64})  (.+)$")


class VerifyError(RuntimeError):
    pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_rel(rel: str) -> Optional[Path]:
    text = str(rel or "")
    if not text or "\x00" in text:
        return None
    if text.startswith("/") or text.startswith("\\"):
        return None
    if "\\" in text:
        return None
    if any(part in ("..", "") for part in text.split("/")):
        return None
    path = Path(*text.split("/"))
    if path.is_absolute() or path.anchor:
        return None
    return path


def verify_dir(directory: str | Path, *, strict: bool = False) -> dict[str, Any]:
    root = Path(directory).expanduser().resolve()
    errors: list[str] = []
    warnings: list[str] = []
    result: dict[str, Any] = {
        "ok": False,
        "schema": "partner.desktop.verify/v1",
        "dir": str(root),
        "strict": bool(strict),
        "checked_files": 0,
        "errors": errors,
        "warnings": warnings,
    }
    if not root.is_dir():
        errors.append(f"package directory not found: {root}")
        return result
    sums_path = root / SUMS_NAME
    manifest_path = root / MANIFEST_NAME
    if not sums_path.is_file():
        errors.append(f"missing {SUMS_NAME}")
        return result
    if not manifest_path.is_file():
        errors.append(f"missing {MANIFEST_NAME}")
        return result

    listed: dict[str, str] = {}
    try:
        lines = sums_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        errors.append(f"could not read {SUMS_NAME}: {exc}")
        return result
    for lineno, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        match = LINE_RE.match(line)
        if not match:
            errors.append(f"{SUMS_NAME}:{lineno}: malformed line")
            continue
        digest, rel = match.group(1).lower(), match.group(2)
        rel_path = _safe_rel(rel)
        if rel_path is None:
            errors.append(f"{SUMS_NAME}:{lineno}: unsafe path {rel!r}")
            continue
        if rel in listed:
            errors.append(f"{SUMS_NAME}:{lineno}: duplicate path {rel!r}")
            continue
        listed[rel] = digest

    if MANIFEST_NAME not in listed:
        errors.append(f"{SUMS_NAME} does not cover {MANIFEST_NAME}")
    if not listed:
        errors.append(f"{SUMS_NAME} is empty")

    # 1) verify every file hash
    for rel, digest in sorted(listed.items()):
        rel_path = _safe_rel(rel)
        if rel_path is None:
            continue
        target = root / rel_path
        if not target.is_file():
            errors.append(f"missing file: {rel}")
            continue
        actual = _sha256_file(target)
        result["checked_files"] += 1
        if actual != digest:
            errors.append(f"hash mismatch: {rel}")

    # 2) manifest consistency
    manifest: dict[str, Any] = {}
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            errors.append(f"{MANIFEST_NAME} must be a JSON object")
        else:
            manifest = loaded
    except (OSError, ValueError) as exc:
        errors.append(f"could not parse {MANIFEST_NAME}: {exc}")

    version = str(manifest.get("version") or "")
    result["version"] = version
    if manifest:
        if manifest.get("schema") != SCHEMA:
            errors.append(f"unexpected manifest schema: {manifest.get('schema')!r}")
        if not version:
            errors.append("manifest version is missing")
        rows = manifest.get("files")
        if not isinstance(rows, list) or not rows:
            errors.append("manifest has no file list")
            rows = []
        manifest_map: dict[str, str] = {}
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                errors.append(f"manifest files[{index}] is not an object")
                continue
            rel = str(row.get("path") or "")
            digest = str(row.get("sha256") or "").lower()
            rel_path = _safe_rel(rel)
            if rel_path is None:
                errors.append(f"manifest files[{index}]: unsafe path {rel!r}")
                continue
            if rel in manifest_map:
                errors.append(f"manifest duplicate path: {rel!r}")
                continue
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                errors.append(f"manifest files[{index}]: invalid sha256 for {rel!r}")
                continue
            manifest_map[rel] = digest
        sums_payload = {rel: digest for rel, digest in listed.items() if rel != MANIFEST_NAME}
        if manifest_map != sums_payload:
            only_manifest = sorted(set(manifest_map) - set(sums_payload))
            only_sums = sorted(set(sums_payload) - set(manifest_map))
            if only_manifest:
                errors.append("manifest lists files not covered by SHA256SUMS: "
                              + ", ".join(only_manifest[:8]))
            if only_sums:
                errors.append("SHA256SUMS lists files missing from manifest: "
                              + ", ".join(only_sums[:8]))
            for rel in sorted(set(manifest_map) & set(sums_payload)):
                if manifest_map[rel] != sums_payload[rel]:
                    errors.append(f"manifest/SHA256SUMS hash disagreement: {rel}")
        expected_aggregate = hashlib.sha256(
            "".join(f"{row['sha256']}  {row['path']}\n" for row in rows
                    if isinstance(row, dict) and row.get("sha256") and row.get("path"))
            .encode("utf-8")
        ).hexdigest()
        if manifest.get("aggregate_sha256") != expected_aggregate:
            errors.append("manifest aggregate_sha256 does not match its file list")
        result["aggregate_sha256"] = str(manifest.get("aggregate_sha256") or "")
        result["manifest_sha256"] = listed.get(MANIFEST_NAME, "")
        if manifest.get("file_count") != len(rows):
            errors.append("manifest file_count does not match files list length")

    # 3) strict: no unlisted files
    if strict:
        allowed = set(listed) | {SUMS_NAME}
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if rel not in allowed:
                errors.append(f"unlisted file in package: {rel}")

    result["ok"] = not errors
    result["listed_files"] = len(listed)
    return result


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a Partner Windows package/install")
    parser.add_argument("--dir", default="", help="package/install directory (default: script directory)")
    parser.add_argument("--strict", action="store_true", help="reject unlisted files")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    directory = args.dir or str(Path(__file__).resolve().parent)
    try:
        result = verify_dir(directory, strict=args.strict)
    except Exception as exc:  # noqa: BLE001 - CLI reports explicitly
        result = {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"], "warnings": []}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"verify: {result.get('dir', directory)}")
        print(f"version: {result.get('version', '-')}  checked: {result.get('checked_files', 0)}  "
              f"listed: {result.get('listed_files', 0)}")
        print(f"aggregate_sha256: {result.get('aggregate_sha256', '-')}")
        for error in result.get("errors", []):
            print(f"ERROR: {error}")
        for warning in result.get("warnings", []):
            print(f"WARN: {warning}")
        print("OK" if result.get("ok") else "FAILED")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
