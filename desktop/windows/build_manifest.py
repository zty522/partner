#!/usr/bin/env python3
"""Build a deterministic, checksummed payload for the Windows installer.

The package directory produced here is what ``install.ps1`` verifies and
installs::

    partner-<version>-win64/
      app/            Partner application payload (partner/, scripts/runtime/,
                      scripts/cua_bridge.py, pyproject.toml, LICENSE, README.md;
                      static frontend assets under partner/web/static/ — no
                      frontend_src, node_modules, source maps or __pycache__)
      cua_bridge/     optional Windows CUA extras (cua_windows_backend.py,
                      win_cua_supervisor.py, ...) passed via --cua-bridge-dir
      runtime/python/ optional portable Python runtime (python.exe + site-packages)
      partnerapp/     optional PartnerApp artifacts copied from partner-win
                      (PartnerApp.exe, PartnerApp.cs, WebView2 DLLs, ...)
      *.ps1 / *.cmd / verify_manifest.py / requirements-runtime.txt / README.md / GAPS.md
      manifest.json   schema, components, per-file SHA256, aggregate hash
      SHA256SUMS      sha256sum-format list of every payload file + manifest.json

Design notes
------------
* Linux/CI can build the scripts-only payload (no runtime / PartnerApp): the
  manifest records honest gaps.  On the Windows machine run
  ``prepare_runtime.ps1``, place partner-win artifacts, then
  ``build_manifest.py --out <dir> --update`` to finalize the full package.
* ``SHA256SUMS`` covers every payload file plus ``manifest.json``; the manifest
  aggregate covers payload files.  ``verify_manifest.py`` checks both and can
  reject unlisted files (``--strict``).  There is no code-signing certificate
  in this project, so hashes prove integrity of the package against tampering
  *before* the package is trusted, not publisher authenticity — record the
  package/zip hash out-of-band (see gaps).
* Payload selection is an allowlist, and a high-confidence secret scan +
  denied-filename check runs over the selected files before hashing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

SCHEMA = "partner.desktop.windows_manifest/v1"
PLATFORM = "win64"
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,39}$")
MANIFEST_NAME = "manifest.json"
SUMS_NAME = "SHA256SUMS"
COMPONENT_DIRS = ("app", "runtime", "partnerapp", "cua_bridge")
APP_ROOT_FILES = ("pyproject.toml", "LICENSE", "README.md")
APP_SCRIPT_FILES = ("scripts/cua_bridge.py", "scripts/__init__.py")
EXCLUDED_DIR_NAMES = frozenset({
    "__pycache__", ".git", "node_modules", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".venv", "venv", ".idea", ".vscode",
})
EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".map", ".log", ".tmp", ".swp", ".orig", ".rej")
EXCLUDED_NAMES = frozenset({".DS_Store", "Thumbs.db"})
SECRET_FILENAME_RE = re.compile(
    r"(^|/)(\.env(?:\.[^/]*)?|api\.json|remote\.token|.*\.(?:pem|key|p12|pfx)|"
    r"id_rsa|id_ed25519|cookies(?:\.json)?|.*\.token)(/|$)", re.IGNORECASE)
SECRET_PATTERNS = (
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("openai-like-key", re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)
SCAN_SUFFIXES = frozenset({
    ".py", ".json", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".md", ".txt", ".yml",
    ".yaml", ".toml", ".sh", ".ps1", ".cmd", ".bat", ".html", ".css", ".cfg",
    ".ini", ".xml", ".csv", ".svg", ".in",
})
MAX_SCAN_BYTES = 4 * 1024 * 1024


class BuildError(RuntimeError):
    pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _aggregate(files: Iterable[Mapping[str, Any]]) -> str:
    lines = "".join(f"{row['sha256']}  {row['path']}\n" for row in files)
    return _sha256_bytes(lines.encode("utf-8"))


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _default_version(source_root: Path) -> str:
    init = source_root / "partner" / "__init__.py"
    try:
        match = re.search(r'__version__\s*=\s*"([^"]+)"', init.read_text(encoding="utf-8"))
    except OSError:
        match = None
    return match.group(1) if match else "0.0.0"


def _resolve_built_at(raw: Optional[str]) -> str:
    if raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise BuildError(f"invalid --built-at (ISO-8601 expected): {raw!r}") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if epoch:
        try:
            return datetime.fromtimestamp(int(epoch), tz=timezone.utc).isoformat(timespec="seconds")
        except (ValueError, OSError) as exc:
            raise BuildError(f"invalid SOURCE_DATE_EPOCH: {epoch!r}") from exc
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _git_commit(source_root: Path, override: Optional[str] = None) -> str:
    if override:
        return override.strip()[:40]
    try:
        out = subprocess.run(
            ["git", "-C", str(source_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if out.returncode == 0:
            return out.stdout.strip()[:40]
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _app_payload_files(source_root: Path) -> list[tuple[str, Path]]:
    """Allowlisted runtime payload from the repository (deterministic order)."""

    selected: list[tuple[str, Path]] = []

    def _add(path: Path) -> None:
        if not path.is_file():
            return
        rel = path.relative_to(source_root).as_posix()
        selected.append((rel, path))

    partner_root = source_root / "partner"
    if not partner_root.is_dir():
        raise BuildError(f"missing partner package under {source_root}")
    for path in sorted(partner_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source_root).as_posix()
        parts = set(Path(rel).parts)
        if parts & EXCLUDED_DIR_NAMES:
            continue
        if rel.startswith("partner/web/frontend_src/"):
            continue
        if path.name in EXCLUDED_NAMES or path.suffix.lower() in EXCLUDED_SUFFIXES:
            continue
        _add(path)

    runtime_dir = source_root / "scripts" / "runtime"
    if runtime_dir.is_dir():
        for path in sorted(runtime_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(source_root).as_posix()
            if set(Path(rel).parts) & EXCLUDED_DIR_NAMES:
                continue
            if path.name in EXCLUDED_NAMES or path.suffix.lower() in EXCLUDED_SUFFIXES:
                continue
            _add(path)
    for script in ("scripts/cua_bridge.py", "scripts/__init__.py"):
        _add(source_root / script)
    for root_file in APP_ROOT_FILES:
        _add(source_root / root_file)
    selected.sort(key=lambda item: item[0])
    return selected


def _root_script_files(scripts_dir: Path) -> list[tuple[str, Path]]:
    if not scripts_dir.is_dir():
        raise BuildError(f"scripts dir not found: {scripts_dir}")
    files: list[tuple[str, Path]] = []
    for path in sorted(scripts_dir.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        if name in (MANIFEST_NAME, SUMS_NAME):
            continue
        if name.startswith(".") or name in EXCLUDED_NAMES:
            continue
        if name.endswith((".pyc", ".pyo", ".log", ".tmp")):
            continue
        files.append((name, path))
    return files


FIXTURE_DIR_MARKERS = ("/fixtures/", "/testdata/")


def _is_fixture_path(rel: str) -> bool:
    """Fixture directories intentionally contain fake secrets (redaction tests).

    They are still subject to the denied-filename check, but the content
    scanner skips them so deterministic redaction/eval fixtures can ship.
    """

    padded = "/" + rel.strip("/") + "/"
    return any(marker in padded for marker in FIXTURE_DIR_MARKERS)


def _secret_scan(entries: list[tuple[str, Path]], out_root: Path) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    for rel, source in entries:
        if SECRET_FILENAME_RE.search(rel):
            hits.append({"path": rel, "rule": "denied-filename"})
            continue
        if _is_fixture_path(rel):
            continue
        suffix = Path(rel).suffix.lower()
        if suffix not in SCAN_SUFFIXES:
            continue
        try:
            if source.stat().st_size > MAX_SCAN_BYTES:
                continue
            text = source.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for rule, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                hits.append({"path": rel, "rule": rule})
                break
    return hits


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _validate_out(out: Path, source_root: Path) -> None:
    resolved = out.resolve()
    if resolved == resolved.parent:
        raise BuildError("refusing to use a filesystem root as --out")
    if resolved == Path.home().resolve():
        raise BuildError("refusing to use the user home directory as --out")
    if resolved == source_root.resolve():
        raise BuildError("refusing to use the repository root as --out")
    for protected in ("partner", "scripts", "desktop", "docs", "docs-local", "tests", ".git"):
        protected_path = (source_root / protected).resolve()
        if resolved == protected_path or _is_within(resolved, protected_path):
            raise BuildError(f"refusing to write package inside source tree {protected}/: {resolved}")


def _copy_tree_files(entries: list[tuple[str, Path]], target: Path) -> None:
    for rel, source in entries:
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)


def _copy_optional_dir(src: Optional[str], out: Path, name: str, required_file: str,
                       *, update: bool) -> bool:
    target = out / name
    if src:
        source = Path(src).expanduser().resolve()
        if not source.is_dir():
            raise BuildError(f"--{name.replace('_', '-')}-dir is not a directory: {source}")
        if required_file and not (source / required_file).is_file():
            raise BuildError(f"{source} is missing {required_file}")
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(
            source, target,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "*.tmp"),
        )
        return True
    if update:
        if target.exists():
            if required_file and not (target / required_file).is_file():
                raise BuildError(f"existing {target} is missing {required_file}")
            return True
        return False
    if target.exists():
        shutil.rmtree(target)
    return False


def _copy_runtime(src: Optional[str], out: Path, *, update: bool) -> bool:
    """Copy a portable Python runtime to ``runtime/python/python.exe``."""

    target = out / "runtime"
    if src:
        source = Path(src).expanduser().resolve()
        if not source.is_dir():
            raise BuildError(f"--runtime-dir is not a directory: {source}")
        if (source / "python" / "python.exe").is_file():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(source, target,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        elif (source / "python.exe").is_file():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(source, target / "python",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        else:
            raise BuildError(
                f"--runtime-dir must contain python.exe or python/python.exe: {source}"
            )
        return True
    if update:
        if target.exists():
            if not (target / "python" / "python.exe").is_file():
                raise BuildError(
                    f"existing {target} is missing python/python.exe; rebuild without --update"
                )
            return True
        return False
    if target.exists():
        shutil.rmtree(target)
    return False


def _walk_component_files(out: Path, allowed_root: set[str]) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    found_dirs: set[str] = set()
    for entry in sorted(out.iterdir()):
        if entry.is_file():
            if entry.name in (MANIFEST_NAME, SUMS_NAME):
                continue
            if entry.name not in allowed_root:
                raise BuildError(
                    f"unexpected file in package root: {entry.name!r}; remove it or add it via desktop/windows/"
                )
            files.append((entry.name, entry))
        elif entry.is_dir():
            if entry.name not in COMPONENT_DIRS:
                raise BuildError(
                    f"unexpected directory in package root: {entry.name!r}"
                )
            found_dirs.add(entry.name)
            for path in sorted(entry.rglob("*")):
                if path.is_file():
                    rel = path.relative_to(out).as_posix()
                    if set(Path(rel).parts) & EXCLUDED_DIR_NAMES:
                        continue
                    if path.name in EXCLUDED_NAMES or path.suffix.lower() in (".pyc", ".pyo", ".tmp"):
                        continue
                    files.append((rel, path))
        else:
            raise BuildError(f"unexpected entry in package root: {entry}")
    files.sort(key=lambda item: item[0])
    return files


def _component_of(rel: str, allowed_root: set[str]) -> str:
    head = rel.split("/", 1)[0]
    if "/" in rel and head in COMPONENT_DIRS:
        return head
    return "scripts" if rel in allowed_root else "other"


def _zip_timestamp(built_at: str) -> tuple[int, int, int, int, int, int]:
    try:
        parsed = datetime.fromisoformat(built_at.replace("Z", "+00:00"))
    except ValueError:
        parsed = datetime(1980, 1, 1, tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    if parsed.year < 1980:
        return (1980, 1, 1, 0, 0, 0)
    if parsed.year > 2107:
        return (2107, 12, 31, 23, 59, 58)
    return (parsed.year, parsed.month, parsed.day, parsed.hour, parsed.minute, parsed.second)


def _write_zip(out: Path, zip_path: Path, file_rels: list[str], built_at: str) -> str:
    date_time = _zip_timestamp(built_at)
    order = sorted(set(file_rels) | {MANIFEST_NAME, SUMS_NAME})
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in order:
            source = out / rel
            if not source.is_file():
                continue
            info = zipfile.ZipInfo(rel, date_time=date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, source.read_bytes())
    return _sha256_file(zip_path)


def build(args: argparse.Namespace) -> dict[str, Any]:
    source_root = Path(args.source_root).expanduser().resolve() if args.source_root else _repo_root()
    scripts_dir = (Path(args.scripts_dir).expanduser().resolve() if args.scripts_dir
                   else source_root / "desktop" / "windows")
    out = Path(args.out).expanduser().resolve()
    _validate_out(out, source_root)

    version = str(args.version or _default_version(source_root)).strip()
    if not VERSION_RE.match(version):
        raise BuildError(f"invalid version: {version!r}")
    built_at = _resolve_built_at(args.built_at)

    if out.exists() and not (args.update or args.force):
        raise BuildError(
            f"output directory already exists: {out}; pass --update to refresh app/scripts "
            "and keep runtime/partnerapp, or --force to rebuild it"
        )
    app_files = _app_payload_files(source_root)
    root_scripts = _root_script_files(scripts_dir)
    allowed_root = {name for name, _ in root_scripts}

    # Scan before touching the output directory so a rejected build leaves no
    # partial package behind.
    scan_entries = app_files + root_scripts
    hits = _secret_scan(scan_entries, out)
    if hits and not args.allow_scan_hits:
        raise BuildError(
            "secret scan rejected payload files: "
            + ", ".join(f"{hit['path']} ({hit['rule']})" for hit in hits)
        )

    if args.force and out.exists():
        for name in (*COMPONENT_DIRS, "manifest.json", "SHA256SUMS"):
            target = out / name
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
    out.mkdir(parents=True, exist_ok=True)

    # Rebuild app/ + root scripts from the source tree (non-destructive to runtime/partnerapp on --update).
    app_target = out / "app"
    if app_target.exists():
        shutil.rmtree(app_target)
    app_target.mkdir(parents=True, exist_ok=True)
    _copy_tree_files(app_files, app_target)
    for name, source in root_scripts:
        shutil.copy2(source, out / name)

    runtime_present = _copy_runtime(args.runtime_dir, out, update=bool(args.update))
    partnerapp_present = _copy_optional_dir(args.partnerapp_dir, out, "partnerapp",
                                            "PartnerApp.exe", update=bool(args.update))
    cua_present = False
    cua_src = args.cua_bridge_dir
    cua_target = out / "cua_bridge"
    if cua_src:
        source = Path(cua_src).expanduser().resolve()
        if not source.is_dir():
            raise BuildError(f"--cua-bridge-dir is not a directory: {source}")
        if cua_target.exists():
            shutil.rmtree(cua_target)
        cua_target.mkdir(parents=True, exist_ok=True)
        for path in sorted(source.glob("*.py")):
            shutil.copy2(path, cua_target / path.name)
        cua_present = any(cua_target.iterdir())
    elif args.update and cua_target.exists():
        cua_present = any(cua_target.iterdir())
    elif not args.update and cua_target.exists():
        shutil.rmtree(cua_target)

    files = _walk_component_files(out, allowed_root)
    rows: list[dict[str, Any]] = []
    for rel, path in files:
        rows.append({
            "path": rel,
            "sha256": _sha256_file(path),
            "size": path.stat().st_size,
            "component": _component_of(rel, allowed_root),
        })
    total_bytes = sum(row["size"] for row in rows)
    aggregate = _aggregate(rows)

    gaps: list[str] = []
    notes: list[str] = []
    if not runtime_present:
        gaps.append(
            "runtime/python is not bundled; prepare it on Windows with "
            "prepare_runtime.ps1 and rerun build_manifest.py --update (or pass --runtime-dir)"
        )
    if not partnerapp_present:
        gaps.append(
            "partnerapp is not bundled; copy PartnerApp artifacts from partner-win and rerun "
            "build_manifest.py --update (or pass --partnerapp-dir)"
        )
    if not cua_present:
        gaps.append(
            "Windows CUA bridge extras are not bundled; app/scripts/cua_bridge.py is the "
            "generic bridge, pass --cua-bridge-dir <partner-win bridge dir> to add "
            "cua_windows_backend.py / win_cua_supervisor.py"
        )
    gaps.append(
        "package is hash-verified, not code-signed (no signing certificate available); "
        "record the package/zip SHA256 out-of-band"
    )
    notes.append("frontend static assets are included from partner/web/static; frontend_src and source maps are excluded")
    notes.append("Windows real-machine install/upgrade/uninstall is verified by the local lead, not on Linux")

    components: dict[str, Any] = {}
    for component in ("app", "runtime", "partnerapp", "cua_bridge", "scripts"):
        subset = [row for row in rows if row["component"] == component]
        components[component] = {
            "present": bool(subset),
            "file_count": len(subset),
            "total_bytes": sum(row["size"] for row in subset),
            "aggregate_sha256": _aggregate(subset) if subset else "",
        }

    manifest = {
        "schema": SCHEMA,
        "platform": PLATFORM,
        "version": version,
        "built_at": built_at,
        "generated_by": "desktop/windows/build_manifest.py",
        "source": {
            "commit": _git_commit(source_root, args.commit),
            "partner_version": _default_version(source_root),
        },
        "components": components,
        "files": rows,
        "file_count": len(rows),
        "total_bytes": total_bytes,
        "aggregate_sha256": aggregate,
        "secret_scan": {"hits": hits, "allowed": bool(args.allow_scan_hits)},
        "gaps": gaps,
        "notes": notes,
    }
    manifest_path = out / MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    manifest_sha = _sha256_file(manifest_path)

    sums_lines = [f"{row['sha256']}  {row['path']}" for row in rows]
    sums_lines.append(f"{manifest_sha}  {MANIFEST_NAME}")
    sums_lines.sort(key=lambda line: line.split("  ", 1)[1])
    (out / SUMS_NAME).write_text("\n".join(sums_lines) + "\n", encoding="utf-8")

    result: dict[str, Any] = {
        "ok": True,
        "schema": SCHEMA,
        "out": str(out),
        "version": version,
        "built_at": built_at,
        "file_count": len(rows),
        "total_bytes": total_bytes,
        "aggregate_sha256": aggregate,
        "manifest_sha256": manifest_sha,
        "components": {name: {"present": info["present"], "file_count": info["file_count"]}
                       for name, info in components.items()},
        "runtime_present": runtime_present,
        "partnerapp_present": partnerapp_present,
        "cua_bridge_present": cua_present,
        "gaps": gaps,
    }
    if args.zip:
        zip_path = Path(args.zip).expanduser().resolve()
        if _is_within(zip_path, out):
            raise BuildError("--zip must be outside the package directory")
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        if zip_path.exists():
            zip_path.unlink()
        zip_sha = _write_zip(out, zip_path, [row["path"] for row in rows], built_at)
        result["zip"] = {"path": str(zip_path), "sha256": zip_sha, "bytes": zip_path.stat().st_size}
    return result


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a deterministic, checksummed Partner Windows package payload"
    )
    parser.add_argument("--out", required=True, help="output package directory (e.g. dist/partner-1.3.98-win64)")
    parser.add_argument("--source-root", default="", help="repository root (default: this checkout)")
    parser.add_argument("--scripts-dir", default="", help="desktop/windows scripts dir (default: <repo>/desktop/windows)")
    parser.add_argument("--runtime-dir", default="", help="portable Python tree (becomes runtime/python)")
    parser.add_argument("--partnerapp-dir", default="", help="partner-win artifacts (becomes partnerapp/)")
    parser.add_argument("--cua-bridge-dir", default="", help="Windows CUA bridge extras (*.py -> cua_bridge/)")
    parser.add_argument("--version", default="", help="package version (default: partner.__version__)")
    parser.add_argument("--built-at", default="", help="ISO-8601 build timestamp (or SOURCE_DATE_EPOCH)")
    parser.add_argument("--commit", default="", help="source commit override")
    parser.add_argument("--update", action="store_true",
                        help="refresh app/scripts in an existing package and keep runtime/partnerapp/cua_bridge")
    parser.add_argument("--force", action="store_true", help="rebuild an existing package directory from scratch")
    parser.add_argument("--zip", default="", help="also write a deterministic .zip outside the package dir")
    parser.add_argument("--allow-scan-hits", action="store_true",
                        help="record but do not fail on secret-scan hits (use only for known false positives)")
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    args = parser.parse_args(argv)
    if args.update and args.force:
        parser.error("--update and --force are mutually exclusive")
    try:
        result = build(args)
    except BuildError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"build_manifest: error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"package: {result['out']}")
        print(f"version: {result['version']}  built_at: {result['built_at']}")
        print(f"files: {result['file_count']}  bytes: {result['total_bytes']}")
        print(f"aggregate_sha256: {result['aggregate_sha256']}")
        print(f"manifest_sha256:  {result['manifest_sha256']}")
        for name, info in result["components"].items():
            print(f"  component {name}: present={info['present']} files={info['file_count']}")
        if result.get("zip"):
            print(f"zip: {result['zip']['path']} sha256={result['zip']['sha256']}")
        for gap in result["gaps"]:
            print(f"gap: {gap}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
