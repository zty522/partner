# Partner desktop — Windows install / upgrade / uninstall

Local-first Partner desktop distribution for Windows, delivered from Linux as
reproducible scripts + manifests. **Scripts are delivered; real Windows
machine verification is performed by the local lead** (see [GAPS.md](GAPS.md)
for the exact unverified surface and required `partner-win` changes).

The desktop app does **not** add a new shell or a second runtime:

* UI: the existing `PartnerApp.exe` (C# WinForms + WebView2) from
  `C:\Users\<user>\partner-win` is copied into the package (`partnerapp/`).
* Core: the existing web + executor entrypoints
  (`app/scripts/runtime/run_partner_web.py`, `run_executor.py`) are started by
  `partner.desktop.launcher` with the bundled Python runtime. The launcher is
  the per-process equivalent of `scripts/runtime/partner_start.sh` (it never
  runs the global `pkill` stop script).
* Data: per-user, `%LOCALAPPDATA%\Partner` by default (workspace, config,
  state, logs, remote profiles/cache). Upgrades and uninstall keep it.

## 1. Package layout

`build_manifest.py` produces a package directory (optionally a zip):

```
partner-<version>-win64/
  app/                      runtime application payload
    partner/                partner package incl. web/static (frontend assets)
    scripts/runtime/        run_partner_web.py, run_executor.py, ...
    scripts/cua_bridge.py   generic CUA bridge (stdlib only)
    pyproject.toml LICENSE README.md
  cua_bridge/               OPTIONAL Windows CUA extras (--cua-bridge-dir):
                            cua_windows_backend.py, supervisor, ...
  runtime/python/           OPTIONAL prepared portable Python (python.exe + site-packages)
  partnerapp/               OPTIONAL PartnerApp artifacts from partner-win
                            (PartnerApp.exe, PartnerApp.cs, WebView2 DLLs, ...)
  common.ps1 install.ps1 upgrade.ps1 uninstall.ps1 prepare_runtime.ps1
  install.cmd upgrade.cmd uninstall.cmd launch.cmd
  build_manifest.py verify_manifest.py requirements-runtime.txt python-runtime.lock.json
  README.md GAPS.md
  manifest.json             schema, components, per-file SHA256, aggregate SHA256, gaps
  SHA256SUMS                sha256sum-format list of every payload file + manifest.json
```

Installed layout (`%LOCALAPPDATA%\Programs\Partner` by default):

```
%LOCALAPPDATA%\Programs\Partner\
  app\ runtime\ partnerapp\ cua_bridge\      (from the package)
  common.ps1 install.ps1 upgrade.ps1 uninstall.ps1 *.cmd README.md GAPS.md ...
  manifest.json SHA256SUMS                   (payload integrity, verifiable in place)
  version.json .partner-install data-dir.txt (install metadata; not in payload)
  manifest\                                  (reserved; current build keeps them at root)
%LOCALAPPDATA%\Partner\                      (data dir; separate from install dir)
  workspace\config\api.json                  model config (user-owned; never auto-overwritten)
  workspace\config\cua.json                  optional CUA config (disabled by default)
  workspace\state\ workspace\logs\ projects\
  config\remote.json remote.token            remote extension config/token (0600)
  remote\<profile>\jobs\*.json               remote job cache (separate from local workspace)
  run\ready.json run\stop.request            launcher ready/control files
```

## 2. Build flow

The payload is allowlisted (no `frontend_src`, `node_modules`, source maps,
`__pycache__`, `docs-local`, `tests`, `.env`, config files, or secrets) and
content-scanned before hashing.

### 2a. Linux / CI: scripts-only payload (what this delivery verified)

```bash
python desktop/windows/build_manifest.py \
  --out dist/partner-1.3.98-win64 --force \
  --built-at 2026-12-17T00:00:00+00:00 \
  --zip dist/partner-1.3.98-win64.zip --json
python desktop/windows/verify_manifest.py --dir dist/partner-1.3.98-win64 --strict
```

This payload has `app/` + scripts + manifest/checksums only. `manifest.gaps`
records that runtime/partnerapp/cua_bridge are not bundled, so `install.ps1`
will refuse it with an explicit message.

### 2b. Windows build (lead): full package

```powershell
# 1. Build the scripts-only package on Linux or Windows:
python desktop\windows\build_manifest.py --out dist\partner-1.3.98-win64 --force

# 2. Prepare the portable Python runtime (fill python-runtime.lock.json first;
#    or pass -PythonZip + -Sha256). Requires a pinned SHA256.
powershell -NoProfile -ExecutionPolicy Bypass -File desktop\windows\prepare_runtime.ps1 `
    -PackageDir dist\partner-1.3.98-win64

# 3. Copy PartnerApp artifacts from partner-win into the package, then finalize:
#    partnerapp\PartnerApp.exe + all WebView2/CLR dependencies (see section 4).
python desktop\windows\build_manifest.py --out dist\partner-1.3.98-win64 --update --json
python desktop\windows\verify_manifest.py --dir dist\partner-1.3.98-win64 --strict
```

`build_manifest.py --update` refreshes `app/` + root scripts and preserves
`partnerapp/`, `runtime/`, `cua_bridge/`, then recomputes manifest + SHA256SUMS.
`--runtime-dir` / `--partnerapp-dir` / `--cua-bridge-dir` copy those components
directly instead of using `--update`. The build is deterministic:
`--built-at` (or `SOURCE_DATE_EPOCH`) fixes timestamps; file order and
`aggregate_sha256` are content-derived.

### 2c. Runtime Python handling

The bundled runtime is `runtime/python/python.exe` + site-packages, built on
Windows by `prepare_runtime.ps1`:

* **Recommended source:** python-build-standalone `install_only` archive for
  `x86_64-pc-windows-msvc` (includes pip).
* **Official python.org embeddable zip** works only if pip/site-packages are
  added explicitly; `prepare_runtime.ps1` fails explicitly when `pip` is
  missing instead of silently producing a broken runtime.
* The script **requires** a pinned 64-hex SHA256 (from `-Sha256` or a matching
  `python-runtime.lock.json` source) and verifies it before extraction; it
  never pipes a download into `Invoke-Expression`.
* Dependencies come from `requirements-runtime.txt` (mirrors
  `pyproject.toml` core deps plus `requests`, `pillow`, `httpx` — modules
  imported by the model/CUA/evidence paths that are missing from
  `pyproject.toml` — plus optional report/learning dependencies).
  Actual versions are frozen into `runtime/python/requirements.lock.txt`
  (`pip freeze`) on the Windows build machine and hashed in the manifest.
* `python-runtime.lock.json` ships **unfilled**: the runtime artifact and its
  hash must be chosen and pinned on Windows (cannot be verified on Linux).

The bundle is large (runtime + packages + 35 MB static assets). Tray/startup
performance and size are not benchmarked on Windows yet (gap).

### 2d. Local CUA bridge

* `app/scripts/cua_bridge.py` (the repository's generic stdlib bridge) is
  always included; the real backend can be supplied with
  `--backend real --real-backend <module>:Class`.
* The Windows real backend and supervisor live in `partner-win`
  (`cua_windows_backend.py`, `win_cua_supervisor.py`; a copy is in
  `docs-local/evidence/20261215-win-bridge/`). Add them with
  `--cua-bridge-dir <dir>` (only `*.py` copied to `cua_bridge/`).
* **Do not ship the auto-approving supervisor as product default.** The
  2026-12-15 evidence supervisor auto-approves every pending CUA action
  because the owner pre-authorized unattended operation; the product default
  is manual approval through the Web UI. The CUA bridge is not started
  automatically by the launcher in v1; CUA stays disabled by default in
  `workspace\config\cua.json`. An adapted manual-approval supervisor is a
  required partner-win change (gap).

## 3. Install / upgrade / uninstall

All scripts are PowerShell 5.1 compatible, ASCII-only, per-user (no admin
rights; HKCU + user Start Menu + `%LOCALAPPDATA%` only). Run with:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
# or double-click install.cmd
```

### Install (`install.ps1`)

1. Validates install/data paths (per-user under `%LOCALAPPDATA%`, or
   `-Portable` to a user-chosen directory; system dirs, drive roots and the
   user profile root are refused).
2. Verifies `SHA256SUMS` + `manifest.json` strictly (hashes, aggregate,
   no unlisted files) **before** copying; fails if `runtime\python\python.exe`
   or `partnerapp\PartnerApp.exe` are missing.
3. Detects an existing install (marker `.partner-install`) and switches to
   upgrade semantics; a non-Partner non-empty directory requires `-Force`.
4. Stops this install's running core/PartnerApp (`launcher --stop`, then
   owned PartnerApp processes only with `-Force`).
5. Stages the verified payload next to the install dir, re-verifies every
   staged file hash against `SHA256SUMS`, writes `version.json` +
   `.partner-install` + `data-dir.txt`.
6. Swaps into place with a sibling backup; restores the backup on swap
   failure (rollback).
7. Creates data dirs (create-only; existing config/workspace untouched),
   Start Menu shortcut `Partner.lnk` (`pythonw.exe -m partner.desktop.launcher
   --app-exe ... --exit-with-app --home ... --workspace ...`), and an HKCU
   uninstall entry (`DisplayName`, `DisplayVersion`, `InstallLocation`,
   `UninstallString`, `NoModify`, `NoRepair`). `-NoShortcut` / `-NoRegistry`
   / `-Portable` skip these.
8. Prunes old backups (default keeps 1; `-KeepBackups N`).
9. `-DryRun` verifies + prints the plan without writing; `-SkipHashCheck` is
   an explicit, logged opt-out (not recommended).

Exit code 0 on success, 1 on failure with an explicit message; install log at
`<data>\logs\install.log`.

### Upgrade (`upgrade.ps1`)

Run from the **new** package directory (`upgrade.cmd` or
`powershell -File .\upgrade.ps1`). It requires an existing install, refuses
downgrades unless `-AllowDowngrade`, allows same-version repair, then delegates
to `install.ps1` (strict verify → stop → stage/re-verify → backup/swap/rollback
→ keep data → shortcut/registry). The previous version stays at
`<install>.backup-<oldversion>-<timestamp>`; if the swap fails, the previous
install is restored automatically. Rollback after a successful upgrade is
manual (stop core, move backup back) and is not a one-command feature yet.

### Uninstall (`uninstall.ps1`)

* Default is **data-retaining**: stops the core/PartnerApp owned by this
  install, removes the Start Menu shortcut (only if it targets this install)
  and the HKCU uninstall entry, removes the install dir + old backup/staging
  siblings, and **keeps** the data dir (`workspace/config`, state, logs,
  remote profiles/cache).
* `-PurgeData` additionally removes the data dir (explicit opt-in; refuses to
  purge a path that contains the install dir or is a system/root path).
* `-KeepBackups` leaves `<install>.backup-*` copies in place.
* `-Force` is needed to stop a still-running PartnerApp or remove a directory
  whose marker is gone.
* The script self-relocates to `%TEMP%` when run from inside the install dir so
  the directory can be removed cleanly; run it from the installed
  `uninstall.ps1` (HKCU `UninstallString`) or from the package with
  `-InstallDir`.

## 4. PartnerApp integration (existing C# shell; no new shell)

The launch protocol is machine-readable via
`GET /api/desktop/status` → `protocol`
(`partner.desktop.launcher.desktop_launch_contract()`):

* **URL:** `http://127.0.0.1:8765/` (loopback only); health `GET /healthz`.
* **Ready file:** `<data>\run\ready.json`, schema
  `partner.desktop.ready/v1`. Statuses: `starting`, `ready`, `failed`,
  `stopped`. Poll until `ready` or `failed` (≈60 s timeout). Fields: `url`,
  `health_url`, `workspace`, `pid`, `web_pid`, `executor_pid`, `app_pid`,
  `owned`, `reused_core`, `first_run`, `error`, timestamps. It contains **no
  secrets**.
* **Env passed to PartnerApp:** `PARTNER_DESKTOP_URL`,
  `PARTNER_DESKTOP_HEALTH_URL`, `PARTNER_DESKTOP_READY_FILE`,
  `PARTNER_DESKTOP_WORKSPACE`, `PARTNER_DESKTOP_HOME`,
  `PARTNER_DESKTOP_LOG_DIR`, `PARTNER_DESKTOP_MODE=local`,
  `PARTNER_DESKTOP_PROTOCOL=1`, `PARTNER_DESKTOP_APP_PROTOCOL=env|args`.
* **Args (args protocol):** `PartnerApp.exe --url <url> --ready-file <ready>
  --workspace <workspace> --mode local`.
* **Stop:** write `<data>\run\stop.request` or run
  `runtime\python\python.exe -m partner.desktop.launcher --stop`; the
  launcher stops only processes it owns and writes `status=stopped`.

### Zero-change path (launcher-managed, works with the current PartnerApp.exe)

The installed shortcut runs `pythonw.exe -m partner.desktop.launcher --app-exe
"<install>\partnerapp\PartnerApp.exe" --exit-with-app --home "<data>"
--workspace "<data>\workspace"` (env protocol, default port 8765). The
launcher starts web + executor, waits for `/healthz`, writes the ready file,
then launches the existing `PartnerApp.exe`, which loads its fixed
`http://127.0.0.1:8765/`. When PartnerApp closes, the launcher stops the core.
This assumes PartnerApp.exe starts with no arguments and needs no special cwd
(its WebView2 user-data folder may default next to the exe — see below).

### Agent-managed flow (recommended partner-win changes)

If PartnerApp instead starts the launcher itself (or to support custom ports,
first-run failures, and clean lifecycle), the required `partner-win` changes
are:

1. **Artifacts into the package:** publish/copy `PartnerApp.exe` plus every
   runtime dependency (WebView2 loader/DLLs, `*.dll`, `*.json`, `runtimes/`)
   from `C:\Users\<user>\partner-win` into `partnerapp/`; pass
   `--partnerapp-dir` or let `build_manifest.py --update` include it.
   `PartnerApp.cs` should be copied for provenance. Framework-dependent builds
   require .NET Desktop Runtime; self-contained/publish single-file avoids that
   (choose on Windows; not verifiable here).
2. **Read the protocol:** accept `--url`, `--ready-file`, `--workspace`,
   `--mode` (and/or the `PARTNER_DESKTOP_*` env vars); if absent fall back to
   `http://127.0.0.1:8765/` so both protocols work.
3. **Wait for ready:** poll `ready.json` until `status` is `ready`/`failed`
   (timeout ~60 s); navigate WebView2 to `ready.url`; on `failed` show
   `ready.error`, the log path and a Retry button instead of a blank window.
4. **Lifecycle:** either keep launcher-managed mode (launcher starts PartnerApp
   with `--exit-with-app`; PartnerApp exit ends the core), or PartnerApp-managed
   mode: PartnerApp spawns `runtime\python\pythonw.exe -m
   partner.desktop.launcher` (cwd `<install>\app`, env `PARTNER_ROOT`,
   `PYTHONPATH`, `PARTNER_DESKTOP_HOME`), and on close writes
   `run\stop.request` / runs `--stop` and waits for `status=stopped`.
5. **Per-user WebView2 data folder:** create the WebView2 environment with
   `userDataFolder = <data>\webview2` (e.g. `%LOCALAPPDATA%\Partner\webview2`)
   via `CoreWebView2Environment.CreateAsync`, so the install dir stays clean
   and upgrade/rollback does not lose cache; also avoids writing into
   `%LOCALAPPDATA%\Programs\Partner`.
6. **Single instance:** add a mutex so a second shortcut click focuses the
   existing window (the launcher already reuses an existing healthy core on
   port 8765 and writes `reused_core: true`).
7. **Navigation safety:** keep the existing `window.__PARTNER_APP__ = true`
   injection and `partner-window` postMessage protocol
   (`docs-local/evidence/20261216-partnerapp/REPORT.md`); restrict WebView2
   navigation to `http://127.0.0.1:<port>/` and open external links in the
   default browser; disable devtools in release.
8. **CUA supervisor (partner-win):** do not ship the auto-approve supervisor
   as default; adapt it to manual approval via the Web UI approval card, and
   place it in the package via `--cua-bridge-dir` (gap).
9. **Shortcut protocol:** after step 2 lands, the installer shortcut can pass
   `--app-protocol args` if custom ports are needed; with the current
   `--app-protocol env` shortcut, only the default 8765 is allowed (the
   launcher refuses non-default ports with env protocol).

## 5. Hash / integrity design

* `manifest.json`: `schema=partner.desktop.windows_manifest/v1`, package
  `version`, `built_at`, source commit, per-component summary
  (`app`, `runtime`, `partnerapp`, `cua_bridge`, `scripts`), full sorted
  `files[]` (`path`, `sha256`, `size`, `component`), `file_count`,
  `total_bytes`, `aggregate_sha256` = SHA256 over sorted
  `"<sha256>  <path>\n"` lines, `secret_scan`, `gaps`, `notes`.
* `SHA256SUMS`: sha256sum format for every payload file **plus
  `manifest.json`** (so tampering with the manifest is detected too). The
  package is self-consistent but **not signed** (no certificate available):
  verify the package/zip SHA256 out-of-band (record it from the build output /
  release note) before trusting it. Code signing and an auto-updater are gaps.
* Verification layers:
  1. build: allowlist + secret scan + hashing; output dir must not contain
     unexpected root files;
  2. `verify_manifest.py --strict` / `sha256sum -c SHA256SUMS`: hashes,
     manifest↔SUMS agreement, aggregate, unlisted files, path-traversal guards;
  3. `install.ps1`: the same checks in PowerShell (`Assert-PartnerPackageIntegrity`),
     plus re-verification of every staged file after copy and before swap;
  4. installed dir can be re-verified with
     `runtime\python\python.exe verify_manifest.py --dir <install>` (non-strict;
     `version.json`, `.partner-install`, `data-dir.txt` are install metadata
     outside the payload manifest).
* `--zip` writes a deterministic zip (fixed timestamps from `--built-at`,
  sorted entries) and prints its SHA256; keep that hash with the release
  record (it is not inside the manifest to avoid a circular hash).
* `install.ps1` logs whether integrity verification was skipped
  (`-SkipHashCheck`).

## 6. Verification status (Linux side)

Delivered and verified on Linux (see
`docs-local/evidence/20261217-desktop-harness/desktop/`):

* `tests/test_desktop_windows.py` — manifest build/verify/tamper/unlisted/
  path-traversal/secret-scan/update-mode/zip determinism; PowerShell/Cmd
  static checks (ASCII, balanced delimiters, required safety constructs,
  no dangerous removals); docs/partner-win contract presence.
* Real repo payload build + `verify_manifest.py --strict` +
  `sha256sum -c SHA256SUMS`; two back-to-back builds for determinism.
* `python -m partner.desktop.launcher --plan` smoke.

For troubleshooting on Windows, the existing ops CLI (owned by root) is
available from the app payload:
`runtime\python\python.exe -m partner.ops status --workspace <data>\workspace`,
`... diagnostics`, `... licenses`; `partner.ops verify-release` verifies the
ops release/license manifest (root-owned), which is separate from this
package's `verify_manifest.py`.

**Not verified on Linux (lead must verify on Windows):** actual PowerShell
execution, package assembly with a real runtime + PartnerApp, install /
upgrade / rollback / uninstall on disk, shortcut + HKCU registry behavior,
WebView2/runtime prerequisites, firewall/Defender, Explorer-locked uninstall,
signing/SmartScreen, first-run and CUA bridge end-to-end. See [GAPS.md](GAPS.md).
