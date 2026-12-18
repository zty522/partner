# Windows desktop delivery — gaps and Windows-side verification checklist

Status: **scripts, manifests and hash tooling delivered; Windows real-machine verification is performed by the local lead.** Nothing below was executed on a real Windows machine from this Linux environment (no PowerShell, no `pwsh`, no Windows runtime, no WebView2, no `partner-win` artifacts).

## A. Not verifiable on Linux (must be verified on Windows)

| # | Item | Why it cannot be verified here | Suggested check on Windows |
|---|---|---|---|
| A1 | PowerShell 5.1 syntax/runtime of `install.ps1`, `upgrade.ps1`, `uninstall.ps1`, `prepare_runtime.ps1`, `common.ps1` | No PowerShell on the Linux box; Linux tests only do static checks (ASCII, balanced delimiters, required guards/patterns) | `powershell -NoProfile -Command "[System.Management.Automation.Language.Parser]::ParseFile('...', [ref]$null, [ref]$errs)"` for each `.ps1`; then `-DryRun` on each |
| A2 | Full package assembly: real portable Python runtime + partner-win `PartnerApp.exe` | Runtime archive and `partner-win` exist only on Windows; `python-runtime.lock.json` is intentionally unfilled | `prepare_runtime.ps1`; copy PartnerApp artifacts; `build_manifest.py --update`; `verify_manifest.py --strict`; `sha256sum`/PS hash check |
| A3 | Fresh install to `%LOCALAPPDATA%\Programs\Partner` | Windows paths, ACLs, HKCU, Start Menu shortcut, COM `WScript.Shell` | Run `install.cmd`; check files, `version.json`, `.partner-install`, shortcut target/args/icon, HKCU `...\Uninstall\Partner`, `<data>\logs\install.log` |
| A4 | First launch: launcher → web + executor → `/healthz` → ready file → PartnerApp | Real loopback startup, bundled runtime deps (Flask, requests, PyYAML, ...), WebView2 runtime presence | Launch shortcut; poll `%LOCALAPPDATA%\Partner\run\ready.json` (`status=ready`), check `/healthz`, verify WebView2 loads `http://127.0.0.1:8765/`, close app and confirm web/executor pids stop |
| A5 | Existing `PartnerApp.exe` compatibility with launcher-managed zero-change path | Depends on how `PartnerApp.cs` handles no args / cwd / WebView2 user-data folder | Verify app opens 8765, window controls work, closing stops core; check no files were written inside the install dir (WebView2 cache goes to default location if not yet changed) |
| A6 | `--app-protocol args` and PartnerApp-managed flow | Requires the partner-win C# changes in section C | After C# changes: custom port, ready-file wait, error dialog, `stop.request` on close |
| A7 | Upgrade from vN to vN+1, backup creation, rollback on failure | Needs a real previous install and filesystem swap | Install old build; run new `upgrade.cmd`; check `<install>.backup-<old>-*`, data/config preserved, shortcut/registry updated; simulate swap failure to confirm rollback |
| A8 | Uninstall (data-retaining default) + `-PurgeData` + self-relocation | Windows file locks, Explorer, removal of running script dir | Run HKCU UninstallString; confirm install dir/shortcut/registry removed and `<data>` kept (data-retaining default); confirm `-PurgeData` removes `<data>`; test with PartnerApp open (refuses without `-Force`) |
| A9 | Python runtime download/extract + `pip install` from `requirements-runtime.txt` | Requires network + Windows Python/tar/pip; pins are not filled | Fill `python-runtime.lock.json`, run `prepare_runtime.ps1`, confirm hash check, `requirements.lock.txt`, `pip check`, and `runtime\python\python.exe --version` |
| A10 | Bundled CUA bridge (real Windows backend) | `cua_windows_backend.py` / supervisor are partner-win artifacts; no GUI session here | `--cua-bridge-dir`; test pairing + screenshot + manual approval via Web UI (not auto-approve) |
| A11 | Code signing / SmartScreen / Defender / installer integrity | No signing certificate; cannot sign on Linux | If a cert becomes available, sign `PartnerApp.exe` and the package/zip; otherwise keep SHA256 out-of-band + document SmartScreen "unknown publisher" |
| A12 | Size/startup performance, tray/close behavior, crash recovery UX | No Windows perf run | Measure cold start, package/install size; record time-to-ready; decide whether auto-restart of crashed core is needed |
| A13 | Uninstall of locked files / Explorer open in install dir | Windows-only failure mode | Test with Explorer window open; script reports explicit failure, retry after closing |

## B. Known design limitations / honest gaps

1. **No code signing, no auto-updater.** Integrity is SHA256-based and
   self-consistent inside the package; authenticity relies on verifying the
   package/zip SHA256 out-of-band. `--zip` hash is printed and not embedded in
   the manifest (avoids circular hashing). Auto-update/rollback orchestration
   is not implemented; upgrades are manual (run the new package's
   `upgrade.ps1`), and post-upgrade rollback is manual (move the sibling
   backup back).
2. **Runtime lock / dependency pins.** `requirements-runtime.txt` uses version
   floors copied from `pyproject.toml` (which now also declares `requests`,
   `httpx`, `pillow` and `numpy` for model/CUA/evidence and learning paths).
   Exact versions are frozen only when `prepare_runtime.ps1` runs `pip freeze`
   on Windows; Python-version pin and dependency lock review remain P5 work.
   `python-runtime.lock.json` ships unfilled on purpose — the script refuses
   any unverified download/extract.
   *Verified 2026-12-18 on a Windows 11 machine*: `scripts/install.ps1`
   (clone + venv + `pip install -e .`), `partner` CLI start (web + executor),
   `POST /api/config/api` through the chat "API 设置" dialog, and one
   `POST /api/turn` chat turn were exercised end to end. Four defects surfaced
   and were fixed in the same change: missing `requests`/`httpx`/`pillow`/
   `numpy` declarations, POSIX-only primitives (`fcntl`, `SIGKILL`, `killpg`,
   `os.kill(pid, 0)`, `os.fchmod`), the Linux `/proc/mounts` runtime-storage
   guard, and `~/.partner_workspace`-only config lookup (the desktop launcher
   passes `PARTNER_WORKSPACE`). The packaged `desktop/windows/` installer
   itself was not re-run on this Windows host.
3. **Existing `PartnerApp.exe` may be incompatible with per-user cwd/cache.**
   Without the partner-win changes, WebView2's user-data folder may default
   next to the exe (inside the install dir), and the app may ignore
   `PARTNER_DESKTOP_URL`/args. The launcher-managed env protocol on port 8765
   is designed to work with an unchanged exe if it loads the fixed default URL
   and no-args startup; this is an assumption to verify.
4. **CUA supervisor auto-approval is unsafe as product default.** The
   2026-12-15 `win_cua_supervisor.py` auto-approves pending actions by owner
   pre-authorization; the product default remains manual approval. The
   launcher does not auto-start CUA; an adapted manual-approval supervisor is
   required from partner-win. `cua_bridge/` is optional and not bundled from
   Linux.
5. **First-run does not configure the model for the user.** It creates
   `config/api.json.example` / `cua.json.example` and reports explicit
   blockers; the user (or a future UI form) must write `config/api.json`.
   There is no model-connection test at first run, and no UI yet wired to
   `GET /api/desktop/first-run` / `POST /api/desktop/first-run/init` in this
   delivery (root/UI integration).
6. **No crash auto-restart.** The launcher supervises web/executor and fails
   explicitly (`status=failed`, ready file error, exit code 4) when either
   exits unexpectedly; automatic restart/backoff is not implemented (P5
   launch-hardening).
7. **`launch.cmd` is a debug/portable fallback, not the primary launch path.**
   The Start Menu shortcut passes explicit Unicode-safe arguments; `launch.cmd`
   reads `data-dir.txt` via `set /p`, which may mis-handle non-ASCII paths in
   some console codepages.
8. **Desktop API is additive but not wired into `partner/web/app.py` yet.**
   Root owns app registration (`register_desktop_routes(app)`); the UI pages
   for desktop status/first-run/remote connect are root's integration.
9. **Remote extension is explicit and in-memory per process.** After a web
   process restart, a configured remote profile shows `disconnected` and
   requires reconnect; no auto-connect, no silent fallback. Remote-only desktop
   launch is rejected (`mode=remote` is unsupported in v1; local core always
   runs). Remote connections require the user to establish an SSH tunnel
   (`ssh -N -L 8766:127.0.0.1:8765 user@host`); the launcher/web UI does not
   manage tunnels. SSE replay is bounded (≤500 events, Host API replays then
   ends); live tailing is not implemented.
10. **Backups live next to the install dir** (`<install>.backup-*`), not inside
    `%LOCALAPPDATA%\Programs\Partner`; uninstall removes them by default
    (`-KeepBackups` keeps them). Data retention is under `%LOCALAPPDATA%\Partner`
    by default; `-Portable` stores data under `<install>\data`.
11. **No uninstall confirmation prompt.** `-PurgeData` is destructive and
    explicit; non-interactive HKCU uninstall never purges data. There is no
    GUI uninstaller page.
12. **Diagnostics/privacy/license/recovery tooling is owned by `partner/ops/`**
    (root); the Windows README only points to `python -m partner.ops
    status|diagnostics|licenses`. Integrating diagnostics into a desktop error
    dialog, privacy/telemetry UI, license inventory in the About box, and
    crash-recovery UX on Windows remains follow-up work.
13. **PartnerApp artifacts are not in this repository.** `PartnerApp.exe` /
    `PartnerApp.cs` live in `C:\Users\<user>\partner-win`; the package cannot be
    completed from Linux. The build fails explicitly until `partnerapp/PartnerApp.exe`
    is present.

## C. Required `partner-win` changes (exact list)

`C:\Users\<user>\partner-win` (maintained by lead) must provide/change:

1. **Artifacts to copy into `partnerapp/`:** `PartnerApp.exe`, all runtime
   dependencies (`*.dll`, WebView2 loader, `*.json`, `runtimes/` if
   framework-dependent), plus `PartnerApp.cs` for provenance. Do **not** copy
   `bin/`, `obj/`, `.vs/`, or user caches.
2. **Startup contract:** accept `--url`, `--ready-file`, `--workspace`,
   `--mode` and/or `PARTNER_DESKTOP_*` env; fall back to
   `http://127.0.0.1:8765/` when absent. Unknown args should not crash the
   current exe (zero-change launcher-managed path passes none in env protocol).
3. **Ready-file wait:** poll `<data>\run\ready.json` until `status` is
   `ready`/`failed` (~60 s); navigate to `ready.url`; on `failed` show
   `error` + log directory + Retry instead of a blank WebView2.
4. **Lifecycle hook:** launcher-managed (`--exit-with-app`) is the default
   path; for PartnerApp-managed, spawn `runtime\python\pythonw.exe -m
   partner.desktop.launcher` with cwd `<install>\app` and env `PARTNER_ROOT`,
   `PYTHONPATH`, `PARTNER_DESKTOP_HOME`; on close write
   `<data>\run\stop.request` or run `--stop` (wait for `status=stopped`).
5. **WebView2 user-data folder:** set `userDataFolder` to
   `<data>\webview2` (`%LOCALAPPDATA%\Partner\webview2`) via
   `CoreWebView2Environment.CreateAsync`, not next to the exe.
6. **Single instance:** mutex; second launch focuses the existing window
   (launcher already reuses a healthy core on 8765 with `reused_core: true`).
7. **Navigation/safety:** keep `window.__PARTNER_APP__ = true` injection and
   the `partner-window` postMessage protocol
   (`docs-local/evidence/20261216-partnerapp/REPORT.md`); restrict navigation
   to loopback `http://127.0.0.1:<port>/`, external links to default browser,
   devtools off in release.
8. **CUA supervisor:** replace the auto-approve supervisor with a
   manual-approval one (or omit auto-start) before bundling via
   `--cua-bridge-dir`; keep the real Windows backend as `cua_windows_backend.py`
   and keep `cua.json` default-off.
9. **Optional:** display `version.json`/ready status in an about/error dialog;
   handle missing WebView2 runtime with an explicit install prompt.
