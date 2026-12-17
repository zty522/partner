#requires -Version 5.1
<#
.SYNOPSIS
  Uninstall the per-user Partner desktop install.

.DESCRIPTION
  Default behavior (data-retaining):
    * stop the desktop core + PartnerApp owned by this install
    * remove the Start Menu shortcut and the HKCU uninstall entry
    * remove the install directory and its old backup/staging siblings
    * KEEP the data directory (%LOCALAPPDATA%\Partner by default):
      workspace/config (model + CUA config), state, logs, remote profiles,
      and cached remote job snapshots.  User data is never deleted by
      default.

  -PurgeData additionally removes the data directory (explicit opt-in).
  -KeepBackups keeps old backup directories (<install>.backup-*) instead of
  removing them with the install.
  -Force is required to stop a still-running PartnerApp or to remove a
  directory that no longer has the .partner-install marker.

  When this script runs from inside the install directory it copies itself and
  common.ps1 to %TEMP% and re-launches there, so the install directory can be
  removed cleanly.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -PurgeData
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [switch]$PurgeData,
    [switch]$KeepBackups,
    [switch]$Force,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "common.ps1")

$script:LogFile = ""

try {
    # ----- 1. resolve + validate paths -----------------------------------
    if ([string]::IsNullOrWhiteSpace($InstallDir)) {
        if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
            $InstallDir = Join-Path $env:LOCALAPPDATA "Programs\Partner"
        } else {
            throw "-InstallDir is required when LOCALAPPDATA is not set"
        }
    }
    $InstallDir = Assert-PartnerSafePath -Path $InstallDir -Label "install dir" -AllowAnyUserPath
    $DataDirRaw = Resolve-PartnerDataDir -InstallDir $InstallDir -DataDir $DataDir
    $DataDirFull = ""
    if (-not [string]::IsNullOrWhiteSpace($DataDirRaw)) {
        $DataDirFull = Assert-PartnerSafePath -Path $DataDirRaw -Label "data dir" -AllowAnyUserPath
    }
    $parent = Split-Path -Parent $InstallDir
    if ($DataDirFull -and ($DataDirFull.TrimEnd('\') -ieq $parent.TrimEnd('\'))) {
        throw "refusing to treat the install parent as the data dir: $DataDirFull"
    }
    if ($DataDirFull -and $InstallDir.StartsWith($DataDirFull.TrimEnd('\') + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "refusing to purge a data dir that contains the install dir: $DataDirFull"
    }

    # ----- 2. self-relocate when running from inside the install dir -----
    $selfDir = [System.IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')
    $relocated = $env:PARTNER_UNINSTALL_RELOCATED
    $insideInstall = ($selfDir -ieq $InstallDir.TrimEnd('\')) -or $selfDir.StartsWith($InstallDir.TrimEnd('\') + '\', [System.StringComparison]::OrdinalIgnoreCase)
    if (-not $relocated -and $insideInstall) {
        $tmp = Join-Path $env:TEMP ("partner-uninstall-" + [guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory -Force -Path $tmp | Out-Null
        Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $tmp "uninstall.ps1") -Force
        Copy-Item -LiteralPath (Join-Path $selfDir "common.ps1") -Destination (Join-Path $tmp "common.ps1") -Force
        $env:PARTNER_UNINSTALL_RELOCATED = "1"
        $forward = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $tmp "uninstall.ps1"), "-InstallDir", $InstallDir)
        if ($DataDirFull) { $forward += @("-DataDir", $DataDirFull) }
        if ($PurgeData) { $forward += "-PurgeData" }
        if ($KeepBackups) { $forward += "-KeepBackups" }
        if ($Force) { $forward += "-Force" }
        if ($DryRun) { $forward += "-DryRun" }
        & powershell.exe @forward
        $code = $LASTEXITCODE
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
        exit $code
    }

    # ----- 3. log + marker guards ----------------------------------------
    $logBase = $env:TEMP
    if ($DataDirFull -and (Test-Path -LiteralPath $DataDirFull -PathType Container)) {
        $logBase = Join-Path $DataDirFull "logs"
    }
    if (-not $DryRun) {
        New-Item -ItemType Directory -Force -Path $logBase | Out-Null
        $script:LogFile = Join-Path $logBase "uninstall.log"
    }
    function Write-Log {
        param([string]$Message)
        Write-PartnerLog -Message $Message -LogFile $script:LogFile
    }

    Write-Log ("Partner uninstall starting: install=" + $InstallDir + " data=" + $DataDirFull + " purgeData=" + $PurgeData + " keepBackups=" + $KeepBackups)

    $marker = Test-PartnerInstallMarker -InstallDir $InstallDir
    $looksLikePartner = (Test-Path -LiteralPath (Join-Path $InstallDir "app\partner\desktop\launcher.py") -PathType Leaf) -or (Test-Path -LiteralPath (Join-Path $InstallDir "version.json") -PathType Leaf)
    if (-not $marker -and -not $looksLikePartner) {
        throw "not a Partner install (no .partner-install marker and no app payload): $InstallDir; refusing to delete"
    }
    if (-not $marker -and -not $Force) {
        throw "install marker is missing ($InstallDir); pass -Force to remove a partially installed directory"
    }
    $info = Get-PartnerInstallInfo -InstallDir $InstallDir
    $installedVersion = "unknown"
    if ($null -ne $info -and $info.version) { $installedVersion = [string]$info.version }

    if ($DryRun) {
        Write-Host ("DRY RUN: would uninstall Partner " + $installedVersion)
        Write-Host ("  remove install:  " + $InstallDir)
        Write-Host ("  remove backups:  " + (-not $KeepBackups))
        Write-Host ("  remove shortcut: " + (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Partner.lnk"))
        Write-Host ("  remove HKCU uninstall entry: true")
        if ($PurgeData) {
            Write-Host ("  PURGE data:      " + $DataDirFull)
        } else {
            Write-Host ("  keep data:       " + $DataDirFull + "  (use -PurgeData to remove)")
        }
        exit 0
    }

    # ----- 4. stop core + PartnerApp -------------------------------------
    $wasRunning = Stop-PartnerCore -InstallDir $InstallDir -DataDir $DataDirFull -Force:$Force
    if ($wasRunning) { Write-Log "stopped the running desktop core" }
    $readyPath = Join-Path $DataDirFull "run\ready.json"
    if (Test-Path -LiteralPath $readyPath -PathType Leaf) {
        $launcherPid = 0
        $readyStatus = ""
        try {
            $ready = Get-Content -LiteralPath $readyPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $readyStatus = [string]$ready.status
            if ($ready.pid) { $launcherPid = [int]$ready.pid }
        } catch {
        }
        $launcherAlive = $false
        if ($launcherPid -gt 0) {
            $launcherAlive = $null -ne (Get-Process -Id $launcherPid -ErrorAction SilentlyContinue)
        }
        if ($launcherAlive -and ($readyStatus -eq "ready" -or $readyStatus -eq "starting")) {
            if (-not $Force) {
                throw "desktop core still reports running (pid $launcherPid); close Partner and retry, or pass -Force"
            }
            Stop-Process -Id $launcherPid -Force -ErrorAction SilentlyContinue
            Write-Log ("force-stopped launcher pid " + $launcherPid)
        }
    }

    # ----- 5. shortcut + HKCU uninstall entry ----------------------------
    $shortcutPath = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Partner.lnk"
    if (Test-Path -LiteralPath $shortcutPath -PathType Leaf) {
        $belongs = $false
        try {
            $shell = New-Object -ComObject WScript.Shell
            try {
                $lnk = $shell.CreateShortcut($shortcutPath)
                $blob = [string]$lnk.TargetPath + " " + [string]$lnk.Arguments
                if ($blob.IndexOf($InstallDir, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { $belongs = $true }
            } finally {
                [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
            }
        } catch {
            $belongs = $true
        }
        if ($belongs) {
            Remove-Item -LiteralPath $shortcutPath -Force
            Write-Log ("removed shortcut: " + $shortcutPath)
        } else {
            Write-Log ("shortcut belongs to another install; left untouched: " + $shortcutPath)
        }
    }
    $uninstallKey = $script:PartnerUninstallKey
    if (Test-Path -Path $uninstallKey) {
        $registered = ""
        try {
            $prop = Get-ItemProperty -Path $uninstallKey -Name "InstallLocation" -ErrorAction SilentlyContinue
            if ($null -ne $prop -and $prop.InstallLocation) { $registered = [string]$prop.InstallLocation }
        } catch {
        }
        if ($registered -and ($registered.TrimEnd('\') -ieq $InstallDir.TrimEnd('\'))) {
            Remove-PartnerUninstallRegistry
            Write-Log "removed HKCU uninstall entry"
        } elseif (-not $registered) {
            Remove-PartnerUninstallRegistry
            Write-Log "removed HKCU uninstall entry (no InstallLocation recorded)"
        } else {
            Write-Log ("HKCU uninstall entry points to another install; left untouched: " + $registered)
        }
    }

    # ----- 6. remove install dir (+ backups/staging unless kept) ---------
    $leaf = Split-Path -Leaf $InstallDir
    Set-Location -LiteralPath $env:TEMP
    if (Test-Path -LiteralPath $InstallDir -PathType Container) {
        try {
            Remove-Item -LiteralPath $InstallDir -Recurse -Force
        } catch {
            throw ("could not remove install dir (close Partner/Explorer windows and retry): " + $_.Exception.Message)
        }
    }
    if (Test-Path -LiteralPath $InstallDir) {
        throw "install dir still exists after removal attempt: $InstallDir"
    }
    Write-Log ("removed install dir: " + $InstallDir)
    if (-not $KeepBackups) {
        foreach ($pattern in @(($leaf + ".backup-*"), ($leaf + ".staging-*"))) {
            foreach ($old in @(Get-ChildItem -LiteralPath $parent -Directory -Filter $pattern -ErrorAction SilentlyContinue)) {
                try {
                    Remove-Item -LiteralPath $old.FullName -Recurse -Force
                    Write-Log ("removed old install copy: " + $old.Name)
                } catch {
                    Write-Log ("could not remove old install copy " + $old.Name + ": " + $_.Exception.Message)
                }
            }
        }
    }

    # ----- 7. data retention / optional purge ----------------------------
    $dataAction = "kept"
    if ($PurgeData) {
        if ($DataDirFull -and (Test-Path -LiteralPath $DataDirFull -PathType Container)) {
            try {
                Remove-Item -LiteralPath $DataDirFull -Recurse -Force
                $dataAction = "purged"
                Write-Log ("purged data dir: " + $DataDirFull)
            } catch {
                throw ("could not purge data dir; close Partner/locked files and retry: " + $_.Exception.Message)
            }
        } else {
            $dataAction = "absent"
        }
    } else {
        Write-Log ("kept data dir: " + $DataDirFull + " (use -PurgeData to remove workspace/config/state/logs/remote data)")
    }

    Write-Host ""
    Write-Host ("Partner " + $installedVersion + " uninstalled.")
    Write-Host ("  removed install: " + $InstallDir)
    if ($dataAction -eq "purged") {
        Write-Host ("  data dir:        " + $DataDirFull + "  (PURGED by explicit -PurgeData)")
    } elseif ($dataAction -eq "kept") {
        Write-Host ("  data dir:        " + $DataDirFull + "  (KEPT; workspace/config/state/logs/remote)")
        Write-Host ("  to remove data later: remove-Item -LiteralPath `"" + $DataDirFull + "`" -Recurse -Force  (after confirming what you keep)")
    } else {
        Write-Host "  data dir:        (none found)"
    }
    Write-Host ("  log:             " + $script:LogFile)
    exit 0
} catch {
    $message = $_.Exception.Message
    if ($script:LogFile) { Write-PartnerLog -Message ("ERROR: " + $message) -LogFile $script:LogFile -Quiet }
    Write-Host ("Partner uninstall failed: " + $message) -ForegroundColor Red
    exit 1
}
