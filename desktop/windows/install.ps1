#requires -Version 5.1
<#
.SYNOPSIS
  Per-user install / upgrade / repair for the Partner desktop app (Windows).

.DESCRIPTION
  Installs a verified package payload to %LOCALAPPDATA%\Programs\Partner by
  default (or a standalone directory with -Portable).  Steps:

    1. resolve + validate install/data paths (per-user; system dirs refused)
    2. verify the package: SHA256SUMS + manifest.json (hashes, aggregate,
       strict unlisted-file check) BEFORE copying anything
    3. stop the running desktop core/PartnerApp owned by this install
    4. stage the verified payload next to the install dir and re-verify hashes
    5. swap atomically-ish with a backup; roll back on failure
    6. create data dirs (non-destructive), Start Menu shortcut, per-user
       uninstall registry entry (HKCU), version.json + .partner-install marker
    7. prune old backups (default: keep 1)

  Data under the data dir (%LOCALAPPDATA%\Partner by default) is never
  overwritten by install or upgrade; uninstall keeps it unless -PurgeData.

.PARAMETER PackageDir
  Verified package directory (default: directory containing this script).

.PARAMETER InstallDir
  Default %LOCALAPPDATA%\Programs\Partner; with -Portable default .\Partner.

.PARAMETER DataDir
  Default: <portable>\data for -Portable, else %LOCALAPPDATA%\Partner.

.PARAMETER Force
  Allow replacing a non-Partner directory and stop this install's PartnerApp.

.PARAMETER SkipHashCheck
  NOT recommended: skip SHA256SUMS/manifest verification (explicit opt-out;
  the install log records that integrity was not verified).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Portable -InstallDir D:\Apps\Partner
#>
[CmdletBinding()]
param(
    [string]$PackageDir = $PSScriptRoot,
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [switch]$Portable,
    [switch]$NoShortcut,
    [switch]$NoRegistry,
    [switch]$SkipHashCheck,
    [switch]$Force,
    [int]$KeepBackups = 1,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "common.ps1")

$startedAt = Get-Date -Format "yyyy-MM-ddTHH:mm:ss"
$script:LogFile = ""
$staging = ""

function Write-Log {
    param([string]$Message)
    Write-PartnerLog -Message $Message -LogFile $script:LogFile
}

try {
    # ----- 1. resolve + validate paths -----------------------------------
    $pkg = [System.IO.Path]::GetFullPath($PackageDir)
    if (-not (Test-Path -LiteralPath $pkg -PathType Container)) {
        throw "package directory not found: $pkg"
    }
    if ([string]::IsNullOrWhiteSpace($InstallDir)) {
        if ($Portable) {
            $InstallDir = Join-Path (Get-Location) "Partner"
        } elseif (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
            $InstallDir = Join-Path $env:LOCALAPPDATA "Programs\Partner"
        } else {
            throw "-InstallDir is required when LOCALAPPDATA is not set"
        }
    }
    $InstallDir = Assert-PartnerSafePath -Path $InstallDir -Label "install dir" -AllowAnyUserPath:$Portable
    if ([string]::IsNullOrWhiteSpace($DataDir)) {
        $DataDir = Get-PartnerDataDir -InstallDir $InstallDir -Portable:$Portable
    }
    $DataDir = Assert-PartnerSafePath -Path $DataDir -Label "data dir" -AllowAnyUserPath
    $DataDirFull = [System.IO.Path]::GetFullPath($DataDir).TrimEnd('\')
    $parent = Split-Path -Parent $InstallDir
    if ($DataDirFull -ieq $parent.TrimEnd('\')) {
        throw "data dir must not be the parent of the install dir: $DataDir"
    }
    if (-not $DryRun) {
        $script:LogFile = Join-Path $DataDirFull "logs\install.log"
        New-Item -ItemType Directory -Force -Path (Join-Path $DataDirFull "logs") | Out-Null
    }

    Write-Log ("Partner install starting: package=" + $pkg + " install=" + $InstallDir + " data=" + $DataDirFull + " portable=" + $Portable)

    # ----- 2. verify package BEFORE copying ------------------------------
    $manifest = $null
    if ($SkipHashCheck) {
        Write-Log "WARNING: -SkipHashCheck set; package integrity is NOT verified"
        $manifestPath = Join-Path $pkg "manifest.json"
        if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
            try { $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $manifest = $null }
        }
    } else {
        Write-Log "verifying package against SHA256SUMS + manifest.json (strict)"
        $manifest = Assert-PartnerPackageIntegrity -PackageDir $pkg -Strict
        $verifiedVersion = [string]$manifest.version
        $verifiedCount = [string]$manifest.file_count
        $verifiedAggregate = [string]$manifest.aggregate_sha256
        Write-Log ("package verified: version=" + $verifiedVersion + " files=" + $verifiedCount + " aggregate=" + $verifiedAggregate)
    }
    $version = "unknown"
    if ($null -ne $manifest -and $manifest.version) { $version = [string]$manifest.version }

    # required artifacts: explicit gap instead of a half-install
    if (-not (Test-Path -LiteralPath (Join-Path $pkg "app\partner\desktop\launcher.py") -PathType Leaf)) {
        throw "package app payload is incomplete (missing app\partner\desktop\launcher.py)"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $pkg "app\scripts\runtime\run_partner_web.py") -PathType Leaf)) {
        throw "package app payload is incomplete (missing app\scripts\runtime\run_partner_web.py)"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $pkg "app\scripts\runtime\run_executor.py") -PathType Leaf)) {
        throw "package app payload is incomplete (missing app\scripts\runtime\run_executor.py)"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $pkg "runtime\python\python.exe") -PathType Leaf)) {
        throw "bundled Python runtime missing from package (runtime\python\python.exe). Run prepare_runtime.ps1 on Windows, then build_manifest.py --out <package> --update"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $pkg "partnerapp\PartnerApp.exe") -PathType Leaf)) {
        throw "PartnerApp artifacts missing from package (partnerapp\PartnerApp.exe). Copy them from partner-win, then build_manifest.py --out <package> --update"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $pkg "uninstall.ps1") -PathType Leaf)) {
        throw "package is missing uninstall.ps1"
    }

    # ----- 3. existing install / upgrade detection -----------------------
    $installExists = Test-Path -LiteralPath $InstallDir -PathType Container
    $markerExists = Test-PartnerInstallMarker -InstallDir $InstallDir
    $existingInfo = Get-PartnerInstallInfo -InstallDir $InstallDir
    if ($installExists -and -not $markerExists -and -not $Force) {
        $entries = @(Get-ChildItem -LiteralPath $InstallDir -Force -ErrorAction SilentlyContinue)
        if ($entries.Count -gt 0) {
            throw "install dir exists but is not a Partner install (no .partner-install marker): $InstallDir; pass -Force to replace it"
        }
    }
    $oldVersion = ""
    if ($null -ne $existingInfo -and $existingInfo.version) { $oldVersion = [string]$existingInfo.version }
    $mode = "install"
    if ($markerExists) { $mode = "upgrade" }
    Write-Log ("mode=" + $mode + " oldVersion=" + $oldVersion + " newVersion=" + $version)

    if ($DryRun) {
        Write-Host ("DRY RUN: would " + $mode + " Partner " + $version)
        Write-Host ("  install: " + $InstallDir)
        Write-Host ("  data:    " + $DataDirFull)
        Write-Host ("  portable: " + [bool]$Portable + " shortcut: " + (-not $NoShortcut) + " registry: " + ((-not $NoRegistry) -and (-not $Portable)))
        exit 0
    }

    # ----- 4. stop running core / PartnerApp -----------------------------
    $wasRunning = Stop-PartnerCore -InstallDir $InstallDir -DataDir $DataDirFull -Force:$Force
    if ($wasRunning) { Write-Log "stopped the running desktop core before replacing files" }

    # ----- 5. stage verified package next to the install dir -------------
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $leaf = Split-Path -Leaf $InstallDir
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    $staging = Join-Path $parent ($leaf + ".staging-" + $stamp + "-" + $PID)
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $staging | Out-Null
    Write-Log ("staging: " + $staging)

    try {
        foreach ($entry in @(Get-ChildItem -LiteralPath $pkg -Force)) {
            $name = $entry.Name
            if ($name -eq "SHA256SUMS" -or $name -eq "manifest.json") { continue }
            $dest = Join-Path $staging $name
            if ($entry.PSIsContainer) {
                Copy-Item -LiteralPath $entry.FullName -Destination $dest -Recurse -Force
            } else {
                Copy-Item -LiteralPath $entry.FullName -Destination $dest -Force
            }
        }
        Copy-Item -LiteralPath (Join-Path $pkg "manifest.json") -Destination (Join-Path $staging "manifest.json") -Force
        Copy-Item -LiteralPath (Join-Path $pkg "SHA256SUMS") -Destination (Join-Path $staging "SHA256SUMS") -Force

        # Re-verify every copied payload file against the manifest before swapping.
        $sums = Read-PartnerSums -SumsPath (Join-Path $staging "SHA256SUMS")
        foreach ($row in $sums) {
            if ($row.Path -eq "manifest.json") { continue }
            $target = Join-Path $staging ($row.Path -replace '/', '\')
            if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { throw ("staged file missing: " + $row.Path) }
            if ((Get-PartnerSha256 -Path $target) -ne $row.Hash) { throw ("staged file hash mismatch: " + $row.Path) }
        }
        Write-Log ("staged payload verified: " + $sums.Count + " checksum entries")

        # install metadata (written after verification; not part of payload)
        $builtAt = ""
        $aggregate = ""
        if ($null -ne $manifest) {
            if ($manifest.built_at) { $builtAt = [string]$manifest.built_at }
            if ($manifest.aggregate_sha256) { $aggregate = [string]$manifest.aggregate_sha256 }
        }
        $manifestSha = ""
        if ($null -ne $manifest) { $manifestSha = Get-PartnerSha256 -Path (Join-Path $staging "manifest.json") }
        $hashVerified = -not $SkipHashCheck
        $installInfo = [ordered]@{
            schema = $script:PartnerInstallSchema
            product = $script:PartnerProductName
            version = $version
            installed_at = $startedAt
            install_dir = $InstallDir
            data_dir = $DataDirFull
            portable = [bool]$Portable
            python = "runtime\python\python.exe"
            app_exe = "partnerapp\PartnerApp.exe"
            launcher = "app\partner\desktop\launcher.py"
            uninstall_script = "uninstall.ps1"
            package = [ordered]@{
                version = $version
                built_at = $builtAt
                aggregate_sha256 = $aggregate
                manifest_sha256 = $manifestSha
                hash_verified = $hashVerified
            }
        }
        Write-PartnerJsonFile -Path (Join-Path $staging "version.json") -Object $installInfo
        $marker = [ordered]@{
            schema = "partner.desktop.install_marker/v1"
            product = $script:PartnerProductName
            version = $version
            installed_at = $startedAt
            install_dir = $InstallDir
            data_dir = $DataDirFull
        }
        Write-PartnerJsonFile -Path (Join-Path $staging $script:PartnerInstallMarker) -Object $marker
        [System.IO.File]::WriteAllText((Join-Path $staging "data-dir.txt"), $DataDirFull + "`r`n", (New-Object System.Text.UTF8Encoding($false)))

        # ----- 6. swap with backup + rollback ----------------------------
        $backup = ""
        $oldLabel = "unknown"
        if ($oldVersion) { $oldLabel = $oldVersion }
        if (Test-Path -LiteralPath $InstallDir -PathType Container) {
            $backup = Join-Path $parent ($leaf + ".backup-" + $oldLabel + "-" + $stamp)
            if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force }
            Write-Log ("backup: " + $backup)
            Move-Item -LiteralPath $InstallDir -Destination $backup
        }
        try {
            Move-Item -LiteralPath $staging -Destination $InstallDir
            $staging = ""
            Write-Log "installed files moved into place"
        } catch {
            Write-Log ("install swap failed: " + $_.Exception.Message)
            if ($backup -and (Test-Path -LiteralPath $backup -PathType Container) -and -not (Test-Path -LiteralPath $InstallDir -PathType Container)) {
                Write-Log "rolling back to the previous install"
                Move-Item -LiteralPath $backup -Destination $InstallDir -ErrorAction SilentlyContinue
            }
            throw
        }

        # ----- 7. data dirs: create only, never overwrite config/data -----
        $dataDirs = @(
            $DataDirFull,
            (Join-Path $DataDirFull "workspace"),
            (Join-Path $DataDirFull "workspace\config"),
            (Join-Path $DataDirFull "workspace\logs")
        )
        foreach ($dir in $dataDirs) {
            if (-not (Test-Path -LiteralPath $dir -PathType Container)) {
                New-Item -ItemType Directory -Force -Path $dir | Out-Null
            }
        }
        Write-Log "data directories ready (existing config/data untouched)"

        # ----- 8. shortcut + registry -------------------------------------
        $pythonw = Join-Path $InstallDir "runtime\python\pythonw.exe"
        if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
            $pythonw = Join-Path $InstallDir "runtime\python\python.exe"
        }
        $appExe = Join-Path $InstallDir "partnerapp\PartnerApp.exe"
        $workspaceDir = Join-Path $DataDirFull "workspace"
        $launchArgs = '-m partner.desktop.launcher --app-exe "' + $appExe + '" --exit-with-app --home "' + $DataDirFull + '" --workspace "' + $workspaceDir + '"'
        $shortcutPath = ""
        if (-not $NoShortcut) {
            $programs = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
            $shortcutPath = Join-Path $programs "Partner.lnk"
            New-PartnerShortcut -ShortcutPath $shortcutPath -TargetPath $pythonw -Arguments $launchArgs -WorkingDirectory (Join-Path $InstallDir "app") -Description "Partner desktop app" -IconLocation ($appExe + ",0")
            Write-Log ("shortcut: " + $shortcutPath)
        }
        if (-not $NoRegistry -and -not $Portable) {
            $uninstallString = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $InstallDir "uninstall.ps1") + '" -InstallDir "' + $InstallDir + '" -DataDir "' + $DataDirFull + '"'
            Set-PartnerUninstallRegistry -InstallDir $InstallDir -Version $version -UninstallString $uninstallString
            Write-Log "per-user uninstall registry entry written (HKCU)"
        }

        # ----- 9. prune old backups --------------------------------------
        if ($KeepBackups -ge 0) {
            $backups = @(Get-ChildItem -LiteralPath $parent -Directory -Filter ($leaf + ".backup-*") -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending)
            if ($backups.Count -gt $KeepBackups) {
                foreach ($old in @($backups | Select-Object -Skip $KeepBackups)) {
                    try {
                        Remove-Item -LiteralPath $old.FullName -Recurse -Force
                        Write-Log ("pruned old backup: " + $old.Name)
                    } catch {
                        Write-Log ("could not prune backup " + $old.Name + ": " + $_.Exception.Message)
                    }
                }
            }
        }

        # ----- 10. post-install sanity (does not start the core) ---------
        $installed = Get-PartnerInstallInfo -InstallDir $InstallDir
        if ($null -eq $installed -or [string]$installed.version -ne $version) {
            throw "post-install verification failed: version.json mismatch"
        }
        if (-not (Test-PartnerInstallMarker -InstallDir $InstallDir)) {
            throw "post-install verification failed: install marker missing"
        }
        Write-Log ("Partner " + $version + " " + $mode + " complete")

        Write-Host ""
        Write-Host ("Partner " + $version + " " + $mode + " complete.")
        Write-Host ("  install:  " + $InstallDir)
        Write-Host ("  data:     " + $DataDirFull + "  (kept on upgrade/uninstall unless -PurgeData)")
        if ($shortcutPath) { Write-Host ("  shortcut: " + $shortcutPath) }
        Write-Host ("  log:      " + $script:LogFile)
        Write-Host "  first run: open Partner; configure <data>\workspace\config\api.json (copy api.json.example)"
        exit 0
    } catch {
        if ($staging -and (Test-Path -LiteralPath $staging)) {
            Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
        }
        throw
    }
} catch {
    $message = $_.Exception.Message
    if ($script:LogFile) { Write-PartnerLog -Message ("ERROR: " + $message) -LogFile $script:LogFile -Quiet }
    Write-Host ("Partner install failed: " + $message) -ForegroundColor Red
    exit 1
}
