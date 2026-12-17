#requires -Version 5.1
<#
.SYNOPSIS
  Upgrade (or repair) an existing per-user Partner desktop install.

.DESCRIPTION
  Runs from the NEW package directory.  It checks that a previous install
  exists, compares the new package version with the installed version, and
  delegates to install.ps1, which:
    * verifies the new package hashes strictly before copying,
    * stops the running core/PartnerApp owned by the install,
    * stages + re-verifies, swaps with a backup, and rolls back on failure,
    * keeps the data directory and workspace/config untouched,
    * keeps the previous install as <install>.backup-<oldversion>-<time>.

  Downgrades are refused unless -AllowDowngrade is passed.  Re-running the
  same version is allowed (repair).

.EXAMPLE
  cd dist\partner-1.3.99-win64
  powershell -NoProfile -ExecutionPolicy Bypass -File .\upgrade.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\upgrade.ps1 -InstallDir "$env:LOCALAPPDATA\Programs\Partner" -DryRun
#>
[CmdletBinding()]
param(
    [string]$PackageDir = $PSScriptRoot,
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [switch]$Portable,
    [switch]$Force,
    [switch]$SkipHashCheck,
    [switch]$AllowDowngrade,
    [int]$KeepBackups = 1,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "common.ps1")

$startedAt = Get-Date -Format "yyyy-MM-ddTHH:mm:ss"
$script:LogFile = ""

function Compare-PartnerVersion {
    param([string]$Left, [string]$Right)
    # Compare dot/hyphen separated numeric components; non-numeric tails are
    # treated as 0 (good enough for release ordering, deliberately simple).
    $l = ([string]$Left -replace '^v', '') -split '[.\-+]'
    $r = ([string]$Right -replace '^v', '') -split '[.\-+]'
    $n = [Math]::Max($l.Count, $r.Count)
    for ($i = 0; $i -lt $n; $i++) {
        $a = 0
        $b = 0
        if ($i -lt $l.Count) { [void][int]::TryParse($l[$i], [ref]$a) }
        if ($i -lt $r.Count) { [void][int]::TryParse($r[$i], [ref]$b) }
        if ($a -lt $b) { return -1 }
        if ($a -gt $b) { return 1 }
    }
    return 0
}

try {
    $pkg = [System.IO.Path]::GetFullPath($PackageDir)
    if (-not (Test-Path -LiteralPath $pkg -PathType Container)) { throw "package directory not found: $pkg" }
    if ([string]::IsNullOrWhiteSpace($InstallDir)) {
        if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
            $InstallDir = Join-Path $env:LOCALAPPDATA "Programs\Partner"
        } else {
            throw "-InstallDir is required when LOCALAPPDATA is not set"
        }
    }
    $InstallDir = Assert-PartnerSafePath -Path $InstallDir -Label "install dir" -AllowAnyUserPath:$Portable
    if ([System.IO.Path]::GetFullPath($pkg).TrimEnd('\') -ieq $InstallDir.TrimEnd('\')) {
        throw "run upgrade.ps1 from the NEW package directory, not from the installed directory"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $pkg "install.ps1") -PathType Leaf)) {
        throw "install.ps1 not found in package directory: $pkg"
    }
    $DataDirRaw = Resolve-PartnerDataDir -InstallDir $InstallDir -DataDir $DataDir -Portable:$Portable
    $DataDirFull = Assert-PartnerSafePath -Path $DataDirRaw -Label "data dir" -AllowAnyUserPath
    if (-not $DryRun) {
        New-Item -ItemType Directory -Force -Path (Join-Path $DataDirFull "logs") | Out-Null
        $script:LogFile = Join-Path $DataDirFull "logs\upgrade.log"
    }
    function Write-Log {
        param([string]$Message)
        Write-PartnerLog -Message $Message -LogFile $script:LogFile
    }

    if (-not (Test-PartnerInstallMarker -InstallDir $InstallDir)) {
        throw "no existing Partner install found at $InstallDir; run install.ps1 for a fresh install"
    }
    $existingInfo = Get-PartnerInstallInfo -InstallDir $InstallDir
    $oldVersion = "unknown"
    if ($null -ne $existingInfo -and $existingInfo.version) { $oldVersion = [string]$existingInfo.version }

    $newVersion = "unknown"
    $manifestPath = Join-Path $pkg "manifest.json"
    if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
        try {
            $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($manifest.version) { $newVersion = [string]$manifest.version }
        } catch {
            throw "package manifest.json is unreadable; run build_manifest.py --update and retry"
        }
    } else {
        throw "package is missing manifest.json; run build_manifest.py --update and retry"
    }
    Write-Log ("upgrade starting: package=" + $pkg + " install=" + $InstallDir + " old=" + $oldVersion + " new=" + $newVersion)

    if ($oldVersion -ne "unknown" -and $newVersion -ne "unknown") {
        $cmp = Compare-PartnerVersion -Left $newVersion -Right $oldVersion
        if ($cmp -lt 0 -and -not $AllowDowngrade) {
            throw ("downgrade refused: installed=" + $oldVersion + " package=" + $newVersion + " (pass -AllowDowngrade to force)")
        }
        if ($cmp -eq 0) { Write-Log "same version: this is a repair/reinstall" }
        if ($cmp -gt 0) { Write-Log ("version upgrade: " + $oldVersion + " -> " + $newVersion) }
    }
    if ($DryRun) { Write-Log "DRY RUN: not modifying the install" }

    $forward = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", (Join-Path $pkg "install.ps1"),
        "-PackageDir", $pkg,
        "-InstallDir", $InstallDir,
        "-DataDir", $DataDirFull,
        "-KeepBackups", [string]$KeepBackups
    )
    if ($Portable) { $forward += "-Portable" }
    if ($Force) { $forward += "-Force" }
    if ($SkipHashCheck) { $forward += "-SkipHashCheck" }
    if ($DryRun) { $forward += "-DryRun" }
    & powershell.exe @forward
    $code = $LASTEXITCODE
    if ($code -eq 0) {
        Write-Log ("upgrade finished: " + $oldVersion + " -> " + $newVersion)
    } else {
        Write-Log ("upgrade failed with exit code " + $code + " (install.ps1 rolled back if the swap failed)")
    }
    exit $code
} catch {
    $message = $_.Exception.Message
    if ($script:LogFile) { Write-PartnerLog -Message ("ERROR: " + $message) -LogFile $script:LogFile -Quiet }
    Write-Host ("Partner upgrade failed: " + $message) -ForegroundColor Red
    exit 1
}
