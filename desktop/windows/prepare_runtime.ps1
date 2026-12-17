#requires -Version 5.1
<#
.SYNOPSIS
  Prepare the bundled portable Python runtime for the Partner Windows package.

.DESCRIPTION
  Runs on Windows (build machine) and creates <package>\runtime\python with:
    * a portable CPython (recommended: python-build-standalone "install_only"
      archive, which includes pip; the official embeddable zip lacks pip),
    * Partner's runtime dependencies installed from requirements-runtime.txt,
    * requirements.lock.txt (pip freeze of the actual versions),
    * RUNTIME_INFO.json (source URL/file, verified zip SHA256, python version).

  Supply-chain rules:
    * the archive SHA256 is REQUIRED (64 hex chars) from -Sha256 or from a
      matching entry in python-runtime.lock.json; unverified downloads or
      archives are refused before extraction;
    * downloads use Invoke-WebRequest to a file; nothing is piped to
      Invoke-Expression;
    * the hash is re-checked on the local file before extraction.

  This script does NOT run on Linux.  The Linux-side evidence only validates
  the manifest/hash tooling (`build_manifest.py` accepts any prepared runtime
  directory or --update preserves one); real runtime assembly is a Windows
  step performed by the local lead.

.EXAMPLE
  # Run from the package directory, after filling the lock file (url + sha256):
  powershell -NoProfile -ExecutionPolicy Bypass -File .\prepare_runtime.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\prepare_runtime.ps1 `
      -OutDir D:\build\partner-1.3.98-win64\runtime\python `
      -PythonZip D:\downloads\cpython-3.10.11-win64.tar.gz -Sha256 <64-hex>
#>
[CmdletBinding()]
param(
    [string]$OutDir = "",
    [string]$PackageDir = "",
    [string]$PythonUrl = "",
    [string]$PythonZip = "",
    [string]$Sha256 = "",
    [string]$LockFile = "",
    [string]$RequirementsFile = "",
    [switch]$SkipRequirements,
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "common.ps1")

$tmpRoot = ""
$staging = ""

try {
    if ([string]::IsNullOrWhiteSpace($LockFile)) { $LockFile = Join-Path $PSScriptRoot "python-runtime.lock.json" }
    if ([string]::IsNullOrWhiteSpace($RequirementsFile)) { $RequirementsFile = Join-Path $PSScriptRoot "requirements-runtime.txt" }
    if ([string]::IsNullOrWhiteSpace($OutDir)) {
        if (-not [string]::IsNullOrWhiteSpace($PackageDir)) {
            $OutDir = Join-Path ([System.IO.Path]::GetFullPath($PackageDir)) "runtime\python"
        } else {
            $OutDir = Join-Path $PSScriptRoot "runtime\python"
        }
    }
    $OutDir = Assert-PartnerSafePath -Path $OutDir -Label "runtime out dir" -AllowAnyUserPath
    if (-not (Test-Path -LiteralPath $RequirementsFile -PathType Leaf)) {
        throw "requirements file not found: $RequirementsFile"
    }

    # ----- resolve pinned source + hash ----------------------------------
    $lock = $null
    if (Test-Path -LiteralPath $LockFile -PathType Leaf) {
        try { $lock = Get-Content -LiteralPath $LockFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch { throw ("runtime lock file is not valid JSON: " + $LockFile) }
    }
    $entry = $null
    if ($null -ne $lock -and $lock.sources) {
        foreach ($candidate in $lock.sources) {
            $matchUrl = ($PythonUrl -and [string]$candidate.url -eq $PythonUrl)
            $matchFile = ($PythonZip -and $candidate.file -and ((Split-Path -Leaf $PythonZip) -eq [string]$candidate.file))
            if ($matchUrl -or $matchFile) { $entry = $candidate }
        }
    }
    $expected = [string]$Sha256
    if ([string]::IsNullOrWhiteSpace($expected) -and $null -ne $entry -and $entry.sha256) {
        $expected = [string]$entry.sha256
    }
    if ($expected -notmatch '^[0-9a-fA-F]{64}$') {
        throw "a pinned 64-hex SHA256 is required (-Sha256 or a matching python-runtime.lock.json entry); refusing to fetch/extract an unverified runtime"
    }
    $expected = $expected.ToLowerInvariant()
    if ([string]::IsNullOrWhiteSpace($PythonZip) -and [string]::IsNullOrWhiteSpace($PythonUrl)) {
        if ($null -ne $entry -and $entry.url) {
            $PythonUrl = [string]$entry.url
        } else {
            throw "provide -PythonZip <local archive> or -PythonUrl <url> (or fill python-runtime.lock.json)"
        }
    }
    $sourceUrl = $PythonUrl
    $sourceFile = $PythonZip

    $tmpRoot = Join-Path $env:TEMP ("partner-runtime-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $tmpRoot | Out-Null
    $archive = ""
    if (-not [string]::IsNullOrWhiteSpace($PythonZip)) {
        if (-not (Test-Path -LiteralPath $PythonZip -PathType Leaf)) { throw ("runtime archive not found: " + $PythonZip) }
        $archive = [System.IO.Path]::GetFullPath($PythonZip)
        Write-Host ("using local runtime archive: " + $archive)
    } else {
        $archive = Join-Path $tmpRoot ("runtime-source" + [System.IO.Path]::GetExtension(([uri]$PythonUrl).AbsolutePath))
        Write-Host ("downloading runtime: " + $PythonUrl)
        Invoke-WebRequest -Uri $PythonUrl -OutFile $archive -UseBasicParsing
    }
    $actual = Get-PartnerSha256 -Path $archive
    if ($actual -ne $expected) {
        throw ("runtime archive SHA256 mismatch: expected " + $expected + " got " + $actual + "; refusing to extract")
    }
    Write-Host ("runtime archive SHA256 verified: " + $actual)

    # ----- extract to temp, then normalize layout -------------------------
    $extractDir = Join-Path $tmpRoot "extract"
    New-Item -ItemType Directory -Force -Path $extractDir | Out-Null
    $lower = $archive.ToLowerInvariant()
    if ($lower.EndsWith(".zip")) {
        Expand-Archive -LiteralPath $archive -DestinationPath $extractDir -Force
    } elseif ($lower.EndsWith(".tar.gz") -or $lower.EndsWith(".tgz")) {
        $tar = Get-Command tar.exe -ErrorAction SilentlyContinue
        if ($null -eq $tar) { throw "tar.exe not available; use a .zip archive or install Windows tar" }
        & tar.exe -xzf $archive -C $extractDir
        if ($LASTEXITCODE -ne 0) { throw ("tar extraction failed with exit code " + $LASTEXITCODE) }
    } else {
        throw "unsupported runtime archive format (use .zip or .tar.gz): $archive"
    }
    $pythonExe = Get-ChildItem -LiteralPath $extractDir -Recurse -Filter "python.exe" -File | Select-Object -First 1
    if ($null -eq $pythonExe) { throw "no python.exe found inside the runtime archive" }
    $runtimeSource = Split-Path -Parent $pythonExe.FullName

    # ----- stage runtime + install requirements ---------------------------
    $parent = Split-Path -Parent $OutDir
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $staging = Join-Path $parent ((Split-Path -Leaf $OutDir) + ".staging-" + (Get-Date -Format "yyyyMMdd-HHmmss") + "-" + $PID)
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $staging | Out-Null
    Copy-Item -Path (Join-Path $runtimeSource "*") -Destination $staging -Recurse -Force
    $stagedPython = Join-Path $staging "python.exe"
    if (-not (Test-Path -LiteralPath $stagedPython -PathType Leaf)) { throw "staged runtime is missing python.exe" }

    $pyVersion = (& $stagedPython --version 2>&1 | Out-String).Trim()
    Write-Host ("staged python: " + $pyVersion)
    if (-not $SkipRequirements) {
        & $stagedPython -m pip --version *> $null
        if ($LASTEXITCODE -ne 0) {
            throw "the selected runtime has no pip (e.g. official embeddable zip); use python-build-standalone install_only or add pip before packaging"
        }
        Write-Host "installing runtime requirements..."
        & $stagedPython -m pip install --disable-pip-version-check --no-warn-script-location -r $RequirementsFile
        if ($LASTEXITCODE -ne 0) { throw ("pip install failed with exit code " + $LASTEXITCODE) }
        & $stagedPython -m pip freeze > (Join-Path $staging "requirements.lock.txt")
        if ($LASTEXITCODE -ne 0) { throw "pip freeze failed" }
        & $stagedPython -m pip check
        if ($LASTEXITCODE -ne 0) { throw "pip check reported broken dependencies" }
    } else {
        Write-Host "WARNING: -SkipRequirements set; runtime has no Partner dependencies installed"
    }

    $info = [ordered]@{
        schema = "partner.desktop.runtime_info/v1"
        python_version = $pyVersion
        built_at = (Get-Date -Format "yyyy-MM-ddTHH:mm:ss")
        source = [ordered]@{
            url = $sourceUrl
            local_file = $sourceFile
            archive_name = (Split-Path -Leaf $archive)
            sha256 = $actual
            verified = $true
        }
        requirements_file = (Split-Path -Leaf $RequirementsFile)
        requirements_skipped = [bool]$SkipRequirements
        lock_file = (Split-Path -Leaf $LockFile)
        notes = "exact package versions are recorded in requirements.lock.txt (pip freeze on the Windows build machine)"
    }
    Write-PartnerJsonFile -Path (Join-Path $staging "RUNTIME_INFO.json") -Object $info

    # ----- swap into place ------------------------------------------------
    if (Test-Path -LiteralPath $OutDir -PathType Container) {
        if (-not $Force) { throw ("runtime dir already exists: " + $OutDir + " (pass -Force to replace it)") }
        $old = $OutDir + ".old-" + (Get-Date -Format "yyyyMMdd-HHmmss")
        Move-Item -LiteralPath $OutDir -Destination $old
        try {
            Move-Item -LiteralPath $staging -Destination $OutDir
            $staging = ""
            Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue
        } catch {
            Move-Item -LiteralPath $old -Destination $OutDir -ErrorAction SilentlyContinue
            throw
        }
    } else {
        Move-Item -LiteralPath $staging -Destination $OutDir
        $staging = ""
    }
    & (Join-Path $OutDir "python.exe") --version
    if ($LASTEXITCODE -ne 0) { throw "prepared runtime python.exe did not run" }

    Write-Host ""
    Write-Host ("runtime ready: " + $OutDir)
    Write-Host ("  python: " + $pyVersion + "  source sha256: " + $actual)
    Write-Host "  next: python desktop/windows/build_manifest.py --out <package> --update --json"
    Write-Host "        (or --runtime-dir <OutDir>); then verify_manifest.py --dir <package> --strict"
    exit 0
} catch {
    Write-Host ("prepare_runtime failed: " + $_.Exception.Message) -ForegroundColor Red
    exit 1
} finally {
    if ($staging -and (Test-Path -LiteralPath $staging)) { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue }
    if ($tmpRoot -and (Test-Path -LiteralPath $tmpRoot)) { Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue }
}
