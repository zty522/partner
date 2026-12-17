"""Windows delivery: manifest build/verify, hash tamper checks, script static checks.

No Windows execution happens here: PowerShell/cmd scripts are checked
statically (ASCII, delimiter balance, required safety constructs, forbidden
patterns), while build_manifest.py / verify_manifest.py run natively and the
real repo payload is built + verified in the evidence directory.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WIN = ROOT / "desktop" / "windows"
BUILD = WIN / "build_manifest.py"
VERIFY = WIN / "verify_manifest.py"
FIXED_TIME = "2026-12-17T00:00:00+00:00"
FIXED_COMMIT = "fixturecommit000000000000000000000000000"

PS1_FILES = (
    "common.ps1", "install.ps1", "upgrade.ps1", "uninstall.ps1", "prepare_runtime.ps1",
)
CMD_FILES = ("install.cmd", "upgrade.cmd", "uninstall.cmd", "launch.cmd")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture()
def mini_repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    _write(root / "partner" / "__init__.py", '__version__ = "9.9.9"\n')
    _write(root / "partner" / "module.py", "def hello():\n    return 'world'\n")
    _write(root / "partner" / "web" / "static" / "index.html", "<html>partner</html>\n")
    _write(root / "partner" / "web" / "static" / "assets" / "app.js", "console.log('ok');\n")
    _write(root / "partner" / "web" / "static" / "assets" / "app.js.map", '{"version":3}\n')
    _write(root / "partner" / "web" / "frontend_src" / "src" / "App.tsx", "export const App = 1;\n")
    _write(root / "partner" / "web" / "frontend_src" / "node_modules" / "x" / "index.js", "x\n")
    _write(root / "partner" / "__pycache__" / "module.cpython-310.pyc", "pyc")
    _write(root / "partner" / "debug.log", "log\n")
    _write(root / "partner" / "eval_platform" / "fixtures" / "redaction_payloads.json",
           '{"api_key": "sk-live-abc1234567890abcdef"}\n')
    _write(root / "scripts" / "runtime" / "run_partner_web.py", "print('web')\n")
    _write(root / "scripts" / "runtime" / "run_executor.py", "print('executor')\n")
    _write(root / "scripts" / "runtime" / "partner_start.sh", "#!/usr/bin/env bash\n")
    _write(root / "scripts" / "runtime" / "__pycache__" / "run_partner_web.pyc", "pyc")
    _write(root / "scripts" / "cua_bridge.py", "print('bridge')\n")
    _write(root / "scripts" / "__init__.py", "")
    _write(root / "pyproject.toml", "[project]\nname='partner-research'\n")
    _write(root / "LICENSE", "Apache-2.0\n")
    _write(root / "README.md", "# Partner\n")
    # Things that must never be selected into the payload:
    _write(root / ".env", "SECRET=do-not-ship\n")
    _write(root / "config" / "api.json", '{"api_key": "sk-real"}\n')
    _write(root / "tests" / "test_x.py", "def test_x():\n    pass\n")
    _write(root / "docs-local" / "private.md", "private\n")
    _write(root / "desktop" / "windows" / "README.md", "not copied from source root\n")
    return root


def _run_build(out: Path, *extra: str, source_root: Path | None = None,
               expect_rc: int = 0) -> dict:
    cmd = [
        sys.executable, str(BUILD),
        "--out", str(out),
        "--scripts-dir", str(WIN),
        "--json",
    ]
    if source_root is not None:
        cmd += ["--source-root", str(source_root)]
    cmd += list(extra)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == expect_rc, (
        f"build rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return payload


def _run_verify(directory: Path, *extra: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(VERIFY), "--dir", str(directory), "--json", *extra],
        capture_output=True, text=True,
    )
    return proc.returncode, json.loads(proc.stdout)


def _build_mini(mini_repo: Path, out: Path, *extra: str, expect_rc: int = 0) -> dict:
    return _run_build(
        out, "--source-root", str(mini_repo), "--built-at", FIXED_TIME,
        "--commit", FIXED_COMMIT, *extra, expect_rc=expect_rc,
    )


# ---------------------------------------------------------------------------
# build_manifest.py: allowlist, determinism, layout, checksums
# ---------------------------------------------------------------------------


def test_build_manifest_payload_allowlist_and_layout(mini_repo, tmp_path):
    out = tmp_path / "pkg"
    result = _build_mini(mini_repo, out)
    assert result["ok"] is True
    assert result["version"] == "9.9.9"
    assert result["components"]["app"]["present"] is True
    assert result["components"]["runtime"]["present"] is False
    assert result["components"]["partnerapp"]["present"] is False
    assert result["components"]["cua_bridge"]["present"] is False
    assert result["components"]["scripts"]["present"] is True
    assert any("runtime/python is not bundled" in gap for gap in result["gaps"])
    assert any("partnerapp is not bundled" in gap for gap in result["gaps"])
    assert any("hash-verified, not code-signed" in gap for gap in result["gaps"])

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == "partner.desktop.windows_manifest/v1"
    assert manifest["version"] == "9.9.9"
    assert manifest["built_at"] == FIXED_TIME
    assert manifest["source"]["commit"] == FIXED_COMMIT
    paths = {row["path"] for row in manifest["files"]}
    # App payload included; build artifacts/private data excluded.
    assert "app/partner/__init__.py" in paths
    assert "app/partner/web/static/index.html" in paths
    assert "app/partner/web/static/assets/app.js" in paths
    assert "app/scripts/runtime/run_partner_web.py" in paths
    assert "app/scripts/runtime/run_executor.py" in paths
    assert "app/scripts/cua_bridge.py" in paths
    assert "app/pyproject.toml" in paths and "app/LICENSE" in paths and "app/README.md" in paths
    assert "app/partner/eval_platform/fixtures/redaction_payloads.json" in paths  # fixture ships
    for excluded in (
        "app/partner/web/frontend_src/src/App.tsx",
        "app/partner/web/frontend_src/node_modules/x/index.js",
        "app/partner/web/static/assets/app.js.map",
        "app/partner/__pycache__/module.cpython-310.pyc",
        "app/partner/debug.log",
        "app/.env",
        "app/config/api.json",
        "app/tests/test_x.py",
    ):
        assert excluded not in paths, excluded
    assert not any("docs-local" in p or "desktop/windows" in p for p in paths)
    # Root scripts copied from desktop/windows (the real scripts), not from source root.
    for name in PS1_FILES + CMD_FILES + ("build_manifest.py", "verify_manifest.py",
                                         "requirements-runtime.txt",
                                         "python-runtime.lock.json", "README.md", "GAPS.md"):
        assert (out / name).is_file(), name
        assert name in paths, name
    assert "app/desktop/windows/README.md" not in paths

    # SHA256SUMS is sha256sum format and covers manifest.json too.
    sums = (out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    assert len(sums) == len(manifest["files"]) + 1
    assert all(re.match(r"^[0-9a-f]{64}  \S", line) for line in sums)
    listed = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in sums}
    assert listed["manifest.json"] == hashlib.sha256((out / "manifest.json").read_bytes()).hexdigest()
    for row in manifest["files"]:
        assert listed[row["path"]] == row["sha256"]
        target = out / row["path"]
        assert target.is_file()
        assert hashlib.sha256(target.read_bytes()).hexdigest() == row["sha256"]

    # Manifest aggregate is derived from the sorted file list.
    aggregate_lines = "".join(f"{row['sha256']}  {row['path']}\n" for row in manifest["files"])
    assert manifest["aggregate_sha256"] == hashlib.sha256(aggregate_lines.encode("utf-8")).hexdigest()
    assert manifest["file_count"] == len(manifest["files"])

    rc, verify = _run_verify(out, "--strict")
    assert rc == 0 and verify["ok"] is True
    assert verify["version"] == "9.9.9"


def test_build_manifest_is_deterministic(mini_repo, tmp_path):
    out1, out2 = tmp_path / "pkg1", tmp_path / "pkg2"
    r1 = _build_mini(mini_repo, out1)
    r2 = _build_mini(mini_repo, out2)
    assert r1["aggregate_sha256"] == r2["aggregate_sha256"]
    assert r1["manifest_sha256"] == r2["manifest_sha256"]
    assert (out1 / "manifest.json").read_bytes() == (out2 / "manifest.json").read_bytes()
    assert (out1 / "SHA256SUMS").read_bytes() == (out2 / "SHA256SUMS").read_bytes()


def test_build_manifest_zip_is_deterministic_and_verifiable(mini_repo, tmp_path):
    out1, out2 = tmp_path / "pkg1", tmp_path / "pkg2"
    zip1, zip2 = tmp_path / "a.zip", tmp_path / "b.zip"
    r1 = _build_mini(mini_repo, out1, "--zip", str(zip1))
    r2 = _build_mini(mini_repo, out2, "--zip", str(zip2))
    assert r1["zip"]["sha256"] == r2["zip"]["sha256"]
    assert zip1.stat().st_size == zip2.stat().st_size
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(zip1) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names and "SHA256SUMS" in names
        assert "app/partner/__init__.py" in names
        assert not any("frontend_src" in name or name.endswith(".map") for name in names)
        zf.extractall(extracted)
    rc, verify = _run_verify(extracted, "--strict")
    assert rc == 0 and verify["ok"] is True

    # A zip inside the package dir is rejected (would be an unlisted file).
    payload = _run_build(out1, "--source-root", str(mini_repo), "--built-at", FIXED_TIME,
                         "--force", "--zip", str(out1 / "pkg.zip"), expect_rc=2)
    assert payload["ok"] is False and "outside the package" in payload["error"]


# ---------------------------------------------------------------------------
# verify_manifest.py / tamper detection
# ---------------------------------------------------------------------------


def test_verify_detects_tampered_file_manifest_and_unlisted(mini_repo, tmp_path):
    out = tmp_path / "pkg"
    _build_mini(mini_repo, out)
    rc, result = _run_verify(out, "--strict")
    assert rc == 0 and result["ok"] is True

    # 1) payload byte changed
    target = out / "app" / "partner" / "module.py"
    original = target.read_bytes()
    target.write_bytes(original + b"# tampered\n")
    rc, result = _run_verify(out, "--strict")
    assert rc == 1 and result["ok"] is False
    assert any("hash mismatch: app/partner/module.py" in e for e in result["errors"])
    target.write_bytes(original)
    assert _run_verify(out, "--strict")[0] == 0

    # 2) manifest.json edited after SHA256SUMS was produced
    manifest_text = (out / "manifest.json").read_text(encoding="utf-8")
    (out / "manifest.json").write_text(manifest_text.replace("9.9.9", "6.6.6"), encoding="utf-8")
    rc, result = _run_verify(out)
    assert rc == 1
    assert any("manifest.json" in e for e in result["errors"])
    (out / "manifest.json").write_text(manifest_text, encoding="utf-8")
    assert _run_verify(out, "--strict")[0] == 0

    # 3) a bogus but well-formed hash in SHA256SUMS
    sums_path = out / "SHA256SUMS"
    sums_original = sums_path.read_text(encoding="utf-8")
    lines = sums_original.splitlines()
    forged = []
    for line in lines:
        digest, rel = line.split("  ", 1)
        if rel == "app/partner/module.py":
            digest = "0" * 64
        forged.append(f"{digest}  {rel}")
    sums_path.write_text("\n".join(forged) + "\n", encoding="utf-8")
    rc, result = _run_verify(out)
    assert rc == 1
    assert any("hash mismatch: app/partner/module.py" in e for e in result["errors"])
    sums_path.write_text(sums_original, encoding="utf-8")

    # 4) unlisted file: non-strict tolerates, strict rejects
    extra = out / "app" / "sneaky.dll"
    extra.write_bytes(b"not in manifest")
    assert _run_verify(out)[0] == 0
    rc, result = _run_verify(out, "--strict")
    assert rc == 1
    assert any("unlisted file in package: app/sneaky.dll" in e for e in result["errors"])
    extra.unlink()
    assert _run_verify(out, "--strict")[0] == 0


def test_verify_rejects_unsafe_and_malformed_sums(mini_repo, tmp_path):
    out = tmp_path / "pkg"
    _build_mini(mini_repo, out)
    sums_path = out / "SHA256SUMS"
    original = sums_path.read_text(encoding="utf-8")

    # Path traversal in SHA256SUMS is never read and fails verification.
    outside = tmp_path / "outside.txt"
    outside.write_text("do not read me", encoding="utf-8")
    outside_hash = hashlib.sha256(outside.read_bytes()).hexdigest()
    sums_path.write_text(original + f"{outside_hash}  ../outside.txt\n", encoding="utf-8")
    rc, result = _run_verify(out)
    assert rc == 1
    assert any("unsafe path" in e for e in result["errors"])

    # Absolute path rejected too.
    sums_path.write_text(original + f"{outside_hash}  /etc/passwd\n", encoding="utf-8")
    rc, result = _run_verify(out)
    assert rc == 1
    assert any("unsafe path" in e for e in result["errors"])

    # Malformed line rejected.
    sums_path.write_text(original + "not-a-checksum-line\n", encoding="utf-8")
    rc, result = _run_verify(out)
    assert rc == 1
    assert any("malformed line" in e for e in result["errors"])

    # Missing file.
    sums_path.write_text(original, encoding="utf-8")
    (out / "app" / "partner" / "module.py").unlink()
    rc, result = _run_verify(out)
    assert rc == 1
    assert any("missing file: app/partner/module.py" in e for e in result["errors"])


def test_build_manifest_rejects_secrets_and_unknown_root_files(mini_repo, tmp_path):
    # Secret scan: non-fixture file with a high-confidence key-like token fails build.
    leak = mini_repo / "partner" / "leak.py"
    _write(leak, 'KEY = "sk-abcdefghijklmnopqrstuvwxyz123456"\n')
    out = tmp_path / "pkg-secret"
    failed = _build_mini(mini_repo, out, expect_rc=2)
    assert failed["ok"] is False
    assert "secret scan rejected" in failed["error"]
    assert "partner/leak.py" in failed["error"]
    assert not out.exists() or not (out / "manifest.json").exists()

    # Explicit opt-out records the hit instead of failing.
    result = _build_mini(mini_repo, out, "--allow-scan-hits")
    assert result["ok"] is True
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["secret_scan"]["allowed"] is True
    assert any(hit["path"] == "partner/leak.py" for hit in manifest["secret_scan"]["hits"])
    leak.unlink()

    # Unknown root file in package dir causes an explicit error.
    out2 = tmp_path / "pkg-extra"
    _build_mini(mini_repo, out2)
    (out2 / "stray.txt").write_text("stray", encoding="utf-8")
    failed = _build_mini(mini_repo, out2, "--update", expect_rc=2)
    assert failed["ok"] is False
    assert "unexpected file in package root" in failed["error"]


def test_existing_out_requires_update_or_force(mini_repo, tmp_path):
    out = tmp_path / "pkg"
    _build_mini(mini_repo, out)
    failed = _build_mini(mini_repo, out, expect_rc=2)
    assert failed["ok"] is False
    assert "--update" in failed["error"] and "--force" in failed["error"]
    # --update refreshes app/scripts in place.
    result = _build_mini(mini_repo, out, "--update")
    assert result["ok"] is True
    rc, verify = _run_verify(out, "--strict")
    assert rc == 0 and verify["ok"] is True


# ---------------------------------------------------------------------------
# components: runtime / partnerapp / cua_bridge, update mode
# ---------------------------------------------------------------------------


def _fake_components(tmp_path) -> tuple[Path, Path, Path]:
    runtime = tmp_path / "runtime-src"
    _write(runtime / "python" / "python.exe", "MZ fake python")
    _write(runtime / "python" / "pythonw.exe", "MZ fake pythonw")
    _write(runtime / "python" / "Lib" / "site-packages" / "flask" / "__init__.py", "# flask\n")
    _write(runtime / "python" / "requirements.lock.txt", "Flask==3.1.3\n")
    partnerapp = tmp_path / "partnerapp-src"
    _write(partnerapp / "PartnerApp.exe", "MZ fake PartnerApp")
    _write(partnerapp / "PartnerApp.cs", "// partner-win source")
    _write(partnerapp / "WebView2Loader.dll", "dll")
    cua = tmp_path / "win-bridge"
    _write(cua / "cua_windows_backend.py", "class WindowsBackend: pass\n")
    _write(cua / "win_cua_supervisor.py", "# supervisor (must be adapted to manual approval)\n")
    _write(cua / "notes.txt", "not copied (only *.py)")
    return runtime, partnerapp, cua


def test_components_and_update_mode(mini_repo, tmp_path):
    runtime, partnerapp, cua = _fake_components(tmp_path)
    out = tmp_path / "pkg"
    _build_mini(mini_repo, out)
    result = _build_mini(
        mini_repo, out, "--update",
        "--runtime-dir", str(runtime),
        "--partnerapp-dir", str(partnerapp),
        "--cua-bridge-dir", str(cua),
    )
    assert result["ok"] is True
    assert result["runtime_present"] is True
    assert result["partnerapp_present"] is True
    assert result["cua_bridge_present"] is True
    assert result["components"]["runtime"]["file_count"] >= 4
    assert result["components"]["partnerapp"]["file_count"] == 3
    assert result["components"]["cua_bridge"]["file_count"] == 2
    assert not any("runtime/python is not bundled" in g for g in result["gaps"])
    assert not any("partnerapp is not bundled" in g for g in result["gaps"])
    assert not any("CUA bridge extras are not bundled" in g for g in result["gaps"])
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    paths = {row["path"] for row in manifest["files"]}
    assert "runtime/python/python.exe" in paths
    assert "runtime/python/Lib/site-packages/flask/__init__.py" in paths
    assert "partnerapp/PartnerApp.exe" in paths
    assert "partnerapp/PartnerApp.cs" in paths
    assert "cua_bridge/cua_windows_backend.py" in paths
    assert "cua_bridge/win_cua_supervisor.py" in paths
    assert "cua_bridge/notes.txt" not in paths  # only *.py for CUA extras
    rc, verify = _run_verify(out, "--strict")
    assert rc == 0 and verify["ok"] is True

    # --update without component dirs preserves runtime/partnerapp/cua_bridge.
    preserved = _build_mini(mini_repo, out, "--update")
    assert preserved["runtime_present"] is True
    assert preserved["partnerapp_present"] is True
    assert preserved["cua_bridge_present"] is True
    assert _run_verify(out, "--strict")[0] == 0

    # --force rebuild drops components not re-supplied.
    rebuilt = _build_mini(mini_repo, out, "--force")
    assert rebuilt["runtime_present"] is False
    assert rebuilt["partnerapp_present"] is False
    assert not (out / "runtime").exists() and not (out / "partnerapp").exists()
    assert _run_verify(out, "--strict")[0] == 0


def test_component_validation_and_runtime_layouts(mini_repo, tmp_path):
    runtime, partnerapp, cua = _fake_components(tmp_path)
    out = tmp_path / "pkg"
    _build_mini(mini_repo, out)

    # runtime tree passed as the directory that directly contains python.exe.
    direct = tmp_path / "direct-python"
    _write(direct / "python.exe", "MZ")
    result = _build_mini(mini_repo, out, "--force", "--runtime-dir", str(direct))
    assert result["runtime_present"] is True
    assert (out / "runtime" / "python" / "python.exe").is_file()
    assert _run_verify(out, "--strict")[0] == 0

    # runtime dir without python.exe is rejected explicitly.
    bad_runtime = tmp_path / "bad-runtime"
    _write(bad_runtime / "readme.txt", "no python here")
    failed = _build_mini(mini_repo, out, "--force", "--runtime-dir", str(bad_runtime), expect_rc=2)
    assert failed["ok"] is False
    assert "python.exe" in failed["error"]

    # partnerapp dir without PartnerApp.exe is rejected explicitly.
    bad_app = tmp_path / "bad-app"
    _write(bad_app / "readme.txt", "no exe")
    failed = _build_mini(mini_repo, out, "--force", "--partnerapp-dir", str(bad_app), expect_rc=2)
    assert failed["ok"] is False
    assert "PartnerApp.exe" in failed["error"]


# ---------------------------------------------------------------------------
# Windows scripts: static checks (no Windows execution)
# ---------------------------------------------------------------------------


def _strip_ps_comments_and_strings(text: str) -> str:
    """Return PS code with comments and string literals removed (for balance checks)."""

    out: list[str] = []
    i, n = 0, len(text)
    state = "normal"
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "normal":
            if ch == "<" and nxt == "#":
                state = "block_comment"
                i += 2
                continue
            if ch == "#":
                state = "line_comment"
                i += 1
                continue
            if ch == "'":
                state = "single"
                out.append(" ")
                i += 1
                continue
            if ch == '"':
                state = "double"
                out.append(" ")
                i += 1
                continue
            out.append(ch)
            i += 1
            continue
        if state == "block_comment":
            if ch == "#" and nxt == ">":
                state = "normal"
                i += 2
            else:
                i += 1
            continue
        if state == "line_comment":
            if ch == "\n":
                state = "normal"
                out.append("\n")
            i += 1
            continue
        if state == "single":
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                state = "normal"
            i += 1
            continue
        if state == "double":
            if ch == "`":
                i += 2
                continue
            if ch == '"':
                state = "normal"
            i += 1
            continue
    assert state in ("normal", "line_comment"), f"unterminated PS string/comment: {state}"
    return "".join(out)


def _check_balance(text: str) -> list[str]:
    code = _strip_ps_comments_and_strings(text)
    pairs = {"{": "}", "(": ")", "[": "]"}
    stack: list[str] = []
    problems: list[str] = []
    for idx, ch in enumerate(code):
        if ch in pairs:
            stack.append(ch)
        elif ch in pairs.values():
            if not stack or pairs[stack[-1]] != ch:
                problems.append(f"unexpected {ch!r} at offset {idx}")
                continue
            stack.pop()
    if stack:
        problems.append(f"unclosed delimiters: {''.join(stack)}")
    return problems


def test_windows_scripts_exist_ascii_and_balanced():
    expected = set(PS1_FILES + CMD_FILES) | {
        "build_manifest.py", "verify_manifest.py", "requirements-runtime.txt",
        "python-runtime.lock.json", "README.md", "GAPS.md",
    }
    for name in expected:
        assert (WIN / name).is_file(), f"missing desktop/windows/{name}"

    for name in PS1_FILES:
        raw = (WIN / name).read_bytes()
        text = raw.decode("ascii")  # raises if non-ASCII
        assert "\x00" not in text
        assert "Set-StrictMode -Version Latest" in text
        assert "$ErrorActionPreference = \"Stop\"" in text or name == "common.ps1"
        assert not _check_balance(text), f"{name}: {_check_balance(text)}"
        # End-of-line consistency is not required, but no CR-only weirdness.
        assert "\r" not in text.replace("\r\n", "")

    for name in CMD_FILES:
        raw = (WIN / name).read_bytes()
        text = raw.decode("ascii")
        assert text.startswith("@echo off"), name
        lines = text.split("\r\n")
        if name != "launch.cmd":
            assert any(line.startswith("powershell.exe -NoProfile -ExecutionPolicy Bypass -File") for line in lines), name
        assert not any(line.strip() and not line.endswith("\r") for line in text.split("\n")[:-1]), (
            f"{name} should use CRLF line endings"
        )


def test_windows_scripts_required_safety_constructs():
    common = (WIN / "common.ps1").read_text(encoding="ascii")
    install = (WIN / "install.ps1").read_text(encoding="ascii")
    upgrade = (WIN / "upgrade.ps1").read_text(encoding="ascii")
    uninstall = (WIN / "uninstall.ps1").read_text(encoding="ascii")
    prepare = (WIN / "prepare_runtime.ps1").read_text(encoding="ascii")
    launch = (WIN / "launch.cmd").read_text(encoding="ascii")
    all_ps = common + install + upgrade + uninstall + prepare

    # Shared helpers: hash verification, path guards, shortcut, HKCU registry, stop.
    for symbol in (
        "Assert-PartnerSafePath", "Get-PartnerSha256", "Read-PartnerSums",
        "Assert-PartnerPackageIntegrity", "Stop-PartnerCore", "New-PartnerShortcut",
        "Set-PartnerUninstallRegistry", "Remove-PartnerUninstallRegistry",
        "Get-PartnerDataDir", "Resolve-PartnerDataDir", "Write-PartnerJsonFile",
        "WScript.Shell", "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Partner",
        "Get-FileHash", "Move-Item", "Move-Item -LiteralPath", "Get-PartnerRelativePath",
        "PartnerApp from this install is still running", "close it before continuing",
    ):
        assert symbol in common, f"common.ps1 missing {symbol}"

    # install.ps1: verify-before-copy, atomic-ish swap + rollback, metadata,
    # shortcut, registry, data retention, dry-run, explicit opt-out.
    for needle in (
        "Assert-PartnerPackageIntegrity -PackageDir $pkg -Strict",
        "runtime\\python\\python.exe",
        "partnerapp\\PartnerApp.exe",
        "uninstall.ps1",
        "staging", "backup", "rolling back",
        "version.json", ".partner-install", "data-dir.txt",
        "partner.desktop.launcher --app-exe", "--exit-with-app",
        "Get-PartnerSha256 -Path $target",
        "Set-PartnerUninstallRegistry",
        "New-PartnerShortcut", "Partner.lnk",
        "DryRun", "SkipHashCheck", "KeepBackups",
        "Programs\\Partner",
    ):
        assert needle in install, f"install.ps1 missing {needle}"
    # install.ps1 must not start the core or run the app during install.
    assert "run_partner_web.py" not in install or "Test-Path" in install
    assert "Start-Process" not in install

    # uninstall.ps1: data-retaining default, explicit purge, marker guard,
    # self-relocation, owned-shortcut/registry checks, no blind delete.
    for needle in (
        "-PurgeData", "KEPT", "PURGE", "KeepBackups", "PARTNER_UNINSTALL_RELOCATED",
        "not a Partner install", "refusing to purge a data dir that contains the install dir",
        "shortcut belongs to another install", "HKCU uninstall entry points to another install",
        "Test-PartnerInstallMarker", "Stop-PartnerCore", "Remove-PartnerUninstallRegistry",
        "Set-Location -LiteralPath $env:TEMP", "Remove-Item -LiteralPath $InstallDir -Recurse -Force",
        "install marker is missing",
    ):
        assert needle in uninstall, f"uninstall.ps1 missing {needle}"

    # upgrade.ps1: existing-install check, version gate, delegation, backup note.
    for needle in (
        "no existing Partner install", "AllowDowngrade", "downgrade refused",
        "Compare-PartnerVersion", "install.ps1", "upgrade.log", "-DryRun",
        "run upgrade.ps1 from the NEW package directory",
    ):
        assert needle in upgrade, f"upgrade.ps1 missing {needle}"

    # prepare_runtime.ps1: pinned hash before extract, no iex, pip install + freeze.
    for needle in (
        "64-hex SHA256 is required", "Get-PartnerSha256 -Path $archive",
        "if ($actual -ne $expected)", "Invoke-WebRequest", "-UseBasicParsing",
        "Expand-Archive", "tar.exe", "python.exe", "pip install", "pip freeze",
        "pip check", "RUNTIME_INFO.json", "requirements.lock.txt",
        "Refusing" if False else "refusing to fetch/extract an unverified runtime",
        "python-build-standalone",
    ):
        assert needle in prepare, f"prepare_runtime.ps1 missing {needle}"

    # launch.cmd: wrapper semantics (no hardcoded user path; install-relative).
    for needle in (
        "PARTNER_INSTALL=%~dp0", "data-dir.txt", "partner.desktop.launcher",
        "--app-exe", "--exit-with-app", "runtime\\python\\pythonw.exe",
        "partnerapp\\PartnerApp.exe", "PYTHONPATH=",
    ):
        assert needle in launch, f"launch.cmd missing {needle}"

    # Forbidden patterns across all scripts (checked on code with comments and
    # string literals stripped, so docs/comments may mention them in warnings).
    for name, text in (("common.ps1", common), ("install.ps1", install),
                       ("upgrade.ps1", upgrade), ("uninstall.ps1", uninstall),
                       ("prepare_runtime.ps1", prepare)):
        lowered = _strip_ps_comments_and_strings(text).lower()
        assert "invoke-expression" not in lowered and " iex " not in lowered, name
        assert "runas" not in lowered, name  # never elevate; per-user only
        assert "remove-item -recurse -force c:\\" not in lowered, name
        assert "rm -rf" not in lowered, name
        assert "certutil" not in lowered, name
        assert not re.search(r"sk-[a-z0-9]{20,}", lowered), name
        assert "setx" not in lowered, name  # no machine/user PATH mutation
        assert "reg add" not in lowered, name  # registry only via HKCU PowerShell provider
        assert "allowunverified" not in lowered, name


def test_windows_assets_and_docs_contract():
    lock = json.loads((WIN / "python-runtime.lock.json").read_text(encoding="utf-8"))
    assert lock["schema"] == "partner.desktop.python_runtime_lock/v1"
    assert isinstance(lock["sources"], list) and lock["sources"]
    for entry in lock["sources"]:
        assert not entry["sha256"] or re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
    assert lock["requirements_file"] == "requirements-runtime.txt"
    assert any("unfilled" in note.lower() or "FILL" in note for note in lock["notes"])

    req = (WIN / "requirements-runtime.txt").read_text(encoding="utf-8")
    for dep in ("flask>=3.0", "PyYAML>=6.0", "aiohttp>=3.8", "requests>=2.31",
                "pillow>=10.0", "httpx>=0.27", "python-pptx", "reportlab", "json5",
                "json-repair", "beautifulsoup4"):
        assert dep in req, f"requirements-runtime.txt missing {dep}"

    readme = (WIN / "README.md").read_text(encoding="utf-8")
    gaps = (WIN / "GAPS.md").read_text(encoding="utf-8")
    for needle in (
        "%LOCALAPPDATA%\\Programs\\Partner", "SHA256SUMS", "manifest.json",
        "aggregate_sha256", "--update", "--strict", "-PurgeData", "-KeepBackups",
        "partner-win", "PartnerApp.exe", "PartnerApp.cs", "--url", "--ready-file",
        "PARTNER_DESKTOP_URL", "ready.json", "run\\stop.request", "--stop",
        "python-build-standalone", "WebView2", "cua_windows_backend.py",
        "win_cua_supervisor.py", "build_manifest.py", "prepare_runtime.ps1",
        "install.ps1", "upgrade.ps1", "uninstall.ps1", "launch.cmd",
        "manual approval", "data-retaining", "rollback", "not signed",
    ):
        assert needle in readme, f"desktop/windows/README.md missing {needle}"
    for needle in (
        "Windows real-machine", "lead", "PowerShell 5.1", "A1", "A3", "A7", "A8",
        "code signing", "partner-win", "PartnerApp.exe", "WebView2",
        "cua_windows_backend.py", "win_cua_supervisor.py", "auto-approve",
        "data-retaining", "-PurgeData", "SHA256", "unfilled",
    ):
        assert needle in gaps, f"desktop/windows/GAPS.md missing {needle}"
    # Honest status wording present; no claim that Windows install was verified.
    assert "Scripts are delivered" in readme
    assert "Windows real-machine verification is performed by the local lead" in gaps


# ---------------------------------------------------------------------------
# payload sanity for the real repository (small, no runtime build)
# ---------------------------------------------------------------------------


def test_real_payload_selection_rules():
    """Ensure the real repo payload excludes heavy/private trees and includes app."""
    sys.path.insert(0, str(WIN))
    try:
        import build_manifest as bm  # type: ignore

        files = bm._app_payload_files(ROOT)
    finally:
        sys.path.pop(0)
    rels = {rel for rel, _path in files}
    assert "partner/desktop/launcher.py" in rels
    assert "partner/web/desktop_api.py" in rels
    assert "partner/web/static/index.html" in rels
    assert "scripts/runtime/run_partner_web.py" in rels
    assert "scripts/cua_bridge.py" in rels
    assert "partner/__init__.py" in rels
    assert not any("frontend_src" in rel for rel in rels)
    assert not any("node_modules" in rel for rel in rels)
    assert not any(rel.endswith(".map") for rel in rels)
    assert not any("__pycache__" in rel for rel in rels)
    assert not any(rel.endswith(".pyc") for rel in rels)
    assert not any(rel.startswith("partner/desktop/") is False and "docs-local" in rel for rel in rels)
