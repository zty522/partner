# Partner - GitHub command-line installer for Windows PowerShell.
#
# Usage (one line, no checkout needed; Git for Windows and Python 3.10+ required):
#   irm https://raw.githubusercontent.com/zty522/partner/main/scripts/install.ps1 | iex
#
# Or from a checkout (recommended if execution policy blocks scripts):
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
#
# Options:
#   -InstallDir DIR   install directory (default: %USERPROFILE%\.partner)
#   -RepoUrl URL      git repository (default: https://github.com/zty522/partner.git)
#   -Branch NAME      clone/update this branch (default: repository default branch)
#   -Python BIN       Python used to create the virtualenv (default: py -3 / python, 3.10+)
#   -BinDir DIR       also write partner.cmd there (default: none; no PATH changes)
#   -SystemSitePackages  let the virtualenv reuse installed packages (offline fallback)
#   -NoLink           do not write a wrapper into -BinDir
#   -Help             show this help
#
# What it does:
#   1. clones or fast-forward updates the repository into the install directory;
#   2. creates <dir>\.venv and runs `pip install -e .` (installs the `partner`
#      console command into the virtualenv);
#   3. writes <dir>\partner.cmd and prints how to start and open the web console.
#
# Nothing is installed system-wide and no admin rights are needed. User data
# (workspace, logs, API settings) lives outside the checkout, so updating the
# checkout never touches it.

param(
    [string]$InstallDir = "",
    [string]$RepoUrl = "",
    [string]$Branch = "",
    [string]$Python = "",
    [string]$BinDir = "",
    [switch]$SystemSitePackages,
    [switch]$NoLink,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

function Show-Usage {
    Write-Host "Partner GitHub installer (Windows PowerShell)"
    Write-Host ""
    Write-Host "Usage:"
    Write-Host "  irm https://raw.githubusercontent.com/zty522/partner/main/scripts/install.ps1 | iex"
    Write-Host "  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 [options]"
    Write-Host ""
    Write-Host "Options:"
    Write-Host "  -InstallDir DIR        install directory (default: %USERPROFILE%\.partner)"
    Write-Host "  -RepoUrl URL           git repository (default: https://github.com/zty522/partner.git)"
    Write-Host "  -Branch NAME           clone/update this branch (default: repository default branch)"
    Write-Host "  -Python BIN            Python 3.10+ for the virtualenv (default: py -3, then python)"
    Write-Host "  -BinDir DIR            also write partner.cmd to DIR (default: none; PATH is not modified)"
    Write-Host "  -SystemSitePackages    reuse already installed packages (offline fallback)"
    Write-Host "  -NoLink                do not write a wrapper into -BinDir"
    Write-Host "  -Help                  show this help"
    Write-Host ""
    Write-Host "Environment variables: PARTNER_INSTALL_DIR, PARTNER_REPO_URL, PARTNER_BRANCH,"
    Write-Host "                       PARTNER_PYTHON, PARTNER_BIN_DIR, PARTNER_VENV_SYSTEM_SITE_PACKAGES=1"
}

if ($Help) {
    Show-Usage
    return
}

function Resolve-FullPath([string]$Path) {
    if ($Path -eq "~") {
        return $env:USERPROFILE
    }
    if ($Path.StartsWith("~/") -or $Path.StartsWith("~\")) {
        $Path = Join-Path $env:USERPROFILE $Path.Substring(2)
    }
    if (-not [System.IO.Path]::IsPathRooted($Path)) {
        $Path = Join-Path (Get-Location).Path $Path
    }
    return [System.IO.Path]::GetFullPath($Path)
}

function Test-PythonCandidate([string]$Exe, [string[]]$Prefix) {
    try {
        & $Exe @Prefix -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Get-PythonVersion([string]$Exe, [string[]]$Prefix) {
    try {
        $lines = @(& $Exe @Prefix -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null)
        if ($lines.Count -gt 0) {
            return [string]$lines[0]
        }
        return "?"
    } catch {
        return "?"
    }
}

if (-not $InstallDir) {
    if ($env:PARTNER_INSTALL_DIR) { $InstallDir = $env:PARTNER_INSTALL_DIR } else { $InstallDir = Join-Path $env:USERPROFILE ".partner" }
}
if (-not $RepoUrl) {
    if ($env:PARTNER_REPO_URL) { $RepoUrl = $env:PARTNER_REPO_URL } else { $RepoUrl = "https://github.com/zty522/partner.git" }
}
if (-not $Branch -and $env:PARTNER_BRANCH) { $Branch = $env:PARTNER_BRANCH }
if (-not $Python -and $env:PARTNER_PYTHON) { $Python = $env:PARTNER_PYTHON }
if ($env:PARTNER_VENV_SYSTEM_SITE_PACKAGES -eq "1") { $SystemSitePackages = $true }
if (-not $BinDir -and $env:PARTNER_BIN_DIR) { $BinDir = $env:PARTNER_BIN_DIR }
if ($NoLink) { $BinDir = "" }

$InstallDir = Resolve-FullPath $InstallDir
if ($BinDir) { $BinDir = Resolve-FullPath $BinDir }

if (-not $InstallDir -or $InstallDir -eq [System.IO.Path]::GetPathRoot($InstallDir)) {
    throw "InstallDir must be a subdirectory (default: %USERPROFILE%\.partner)."
}
if ($InstallDir.TrimEnd("\") -eq $env:USERPROFILE.TrimEnd("\")) {
    throw "InstallDir must not be the user profile directory itself; use a subdirectory such as %USERPROFILE%\.partner."
}

# --- prerequisites -----------------------------------------------------------
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "Git was not found. Install Git for Windows (https://git-scm.com/download/win, or: winget install Git.Git), reopen the terminal and run the installer again."
}

$pythonExe = ""
$pythonPrefix = @()
$pythonVersion = ""
$tooOld = ""

if ($Python) {
    try {
        $resolved = Get-Command $Python -ErrorAction Stop
        $candidateExe = $resolved.Source
    } catch {
        if (Test-Path $Python) { $candidateExe = $Python } else { throw "Python not found: $Python (-Python / PARTNER_PYTHON)." }
    }
    if (-not (Test-PythonCandidate $candidateExe @())) {
        throw "The specified Python is too old: $Python ($(Get-PythonVersion $candidateExe @())); Python 3.10 or newer is required."
    }
    $pythonExe = $candidateExe
    $pythonVersion = Get-PythonVersion $candidateExe @()
} else {
    $candidates = New-Object System.Collections.ArrayList
    if (Get-Command py -ErrorAction SilentlyContinue) { [void]$candidates.Add([string[]]@("py", "-3")) }
    if (Get-Command python -ErrorAction SilentlyContinue) { [void]$candidates.Add([string[]]@("python")) }
    if (Get-Command python3 -ErrorAction SilentlyContinue) { [void]$candidates.Add([string[]]@("python3")) }
    foreach ($cand in $candidates) {
        $exe = [string]$cand[0]
        $prefix = @()
        if ($cand.Length -gt 1) { $prefix = @($cand[1..($cand.Length - 1)]) }
        if (Test-PythonCandidate $exe $prefix) {
            $pythonExe = $exe
            $pythonPrefix = $prefix
            $pythonVersion = Get-PythonVersion $exe $prefix
            break
        }
        if (-not $tooOld) { $tooOld = "$exe ($(Get-PythonVersion $exe $prefix))" }
    }
    if (-not $pythonExe) {
        if ($tooOld) {
            throw "The Python found is too old: $tooOld; Python 3.10 or newer is required. Install a newer Python (https://www.python.org/downloads/windows/, or: winget install Python.Python.3.12) and run the installer again, or pass -Python."
        }
        throw "Python 3.10+ was not found. Install it from https://www.python.org/downloads/windows/ (or: winget install Python.Python.3.12), reopen the terminal and run the installer again. The 'py -3' launcher and 'python' are both tried."
    }
}

Write-Host "[partner] Python: $pythonExe $($pythonPrefix -join ' ') ($pythonVersion)"
Write-Host "[partner] Install dir: $InstallDir"

# --- fetch or update the repository -----------------------------------------
if (Test-Path (Join-Path $InstallDir ".git")) {
    Write-Host "[partner] Existing checkout found; updating..."
    Push-Location $InstallDir
    try {
        & git fetch origin --prune
        if ($LASTEXITCODE -ne 0) { throw "git fetch failed; check your network connection or the git state in $InstallDir." }
        if ($Branch) {
            & git checkout $Branch
            if ($LASTEXITCODE -ne 0) { throw "git checkout $Branch failed in $InstallDir." }
            & git pull --ff-only origin $Branch
            if ($LASTEXITCODE -ne 0) { throw "git pull --ff-only origin $Branch failed; resolve the git state in $InstallDir or choose another -InstallDir." }
        } else {
            & git pull --ff-only
            if ($LASTEXITCODE -ne 0) { throw "git pull --ff-only failed: local changes or a diverged branch. Resolve the git state in $InstallDir or choose another -InstallDir." }
        }
    } finally {
        Pop-Location
    }
} else {
    if ((Test-Path $InstallDir) -and ((Get-ChildItem -Force $InstallDir | Measure-Object).Count -gt 0)) {
        throw "Directory $InstallDir already exists and is not a Partner checkout. Choose another -InstallDir or empty that directory."
    }
    if (-not (Test-Path $InstallDir)) {
        New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    }
    Write-Host "[partner] Cloning Partner into $InstallDir ..."
    if ($Branch) {
        & git clone --branch $Branch --depth 1 $RepoUrl $InstallDir
        if ($LASTEXITCODE -ne 0) { throw "git clone failed; check your network connection or the repository URL: $RepoUrl" }
    } else {
        & git clone --depth 1 $RepoUrl $InstallDir
        if ($LASTEXITCODE -ne 0) { throw "git clone failed; check your network connection or the repository URL: $RepoUrl" }
    }
}

if (-not (Test-Path (Join-Path $InstallDir "pyproject.toml")) -or -not (Test-Path (Join-Path $InstallDir "partner"))) {
    throw "$InstallDir does not look like a complete Partner checkout (pyproject.toml or partner\ missing); check -RepoUrl / -Branch."
}

# --- virtualenv + editable install ------------------------------------------
$venvDir = Join-Path $InstallDir ".venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
$needCreate = $true

if (Test-Path $venvPy) {
    & $venvPy -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        $needCreate = $false
    } else {
        Write-Host "[partner] Existing virtualenv uses an old Python; recreating..."
        Remove-Item -Recurse -Force $venvDir
    }
}

if ($needCreate) {
    Write-Host "[partner] Creating virtualenv: $venvDir"
    $venvArgs = @()
    $venvArgs += $pythonPrefix
    $venvArgs += @("-m", "venv")
    if ($SystemSitePackages) {
        Write-Host "[partner] (-SystemSitePackages: reusing already installed Python packages)"
        $venvArgs += "--system-site-packages"
    }
    $venvArgs += $venvDir
    & $pythonExe @venvArgs
    if ($LASTEXITCODE -ne 0) { throw "Failed to create the virtualenv: $venvDir" }
}

if (-not (Test-Path $venvPy)) {
    throw "Virtualenv python not found after creation: $venvPy"
}

Write-Host "[partner] Installing Partner and its dependencies (first run may take a few minutes)..."
Push-Location $InstallDir
try {
    & $venvPy -m pip install -e .
    if ($LASTEXITCODE -ne 0) { throw "pip install -e . failed. If this is a network problem, retry or set PIP_INDEX_URL to a mirror and run the installer again." }
} finally {
    Pop-Location
}

$partnerExe = Join-Path $venvDir "Scripts\partner.exe"
if (-not (Test-Path $partnerExe)) {
    throw "Install finished but the partner command was not created: $partnerExe (see the pip output above)."
}

# --- partner.cmd wrapper (+ optional -BinDir) --------------------------------
$partnerCmd = Join-Path $InstallDir "partner.cmd"
$cmdContent = "@echo off`r`n`"%~dp0.venv\Scripts\partner.exe`" %*"
Set-Content -Path $partnerCmd -Value $cmdContent -Encoding ASCII

$linked = ""
if ($BinDir) {
    try {
        if (-not (Test-Path $BinDir)) { New-Item -ItemType Directory -Force -Path $BinDir | Out-Null }
        $linkCmd = Join-Path $BinDir "partner.cmd"
        $linkContent = "@echo off`r`n`"$partnerExe`" %*"
        Set-Content -Path $linkCmd -Value $linkContent -Encoding ASCII
        $linked = $linkCmd
    } catch {
        Write-Host "[partner] WARNING: could not write a wrapper into $BinDir; use $partnerCmd instead." -ForegroundColor Yellow
    }
}

# --- summary ----------------------------------------------------------------
Write-Host ""
Write-Host "Partner installation complete."
Write-Host ""
Write-Host "  Install dir:     $InstallDir"
Write-Host "  partner command: $partnerCmd"
Write-Host "  (also: $partnerExe)"
if ($linked) {
    Write-Host "  Wrapper written: $linked"
}
Write-Host ""
Write-Host "Start:"
Write-Host "  cd `"$InstallDir`""
Write-Host "  .\partner.cmd"
Write-Host "  # or: & `"$partnerExe`""
Write-Host "  # or: & `"$(Join-Path $venvDir 'Scripts\python.exe')`" -m partner.desktop"
Write-Host ""
Write-Host "Then open in your browser: http://127.0.0.1:8765/"
Write-Host "First use: on the chat page click the 'API Settings' button next to the input box and fill in"
Write-Host "           base_url, model and API key. Settings are saved to <workspace>\config\api.json"
Write-Host "           and are never committed to the repository."
Write-Host ""
Write-Host "Workspace: default %LOCALAPPDATA%\Partner\workspace"
Write-Host "           override with: partner --workspace <dir>   or set PARTNER_WORKSPACE=<dir>"
Write-Host "Useful commands:"
Write-Host "  partner --status         show the running status"
Write-Host "  partner --stop           stop the local core"
Write-Host "  partner --port 9000      start on another port"
Write-Host "  partner --help           list all start options"
Write-Host "Update: run this installer again (git pull --ff-only, then reinstall)."
Write-Host ""
