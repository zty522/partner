# Partner Windows installer shared helpers.
# ASCII only, Windows PowerShell 5.1+ compatible (no PS7-only syntax).
# Dot-source from install.ps1 / upgrade.ps1 / uninstall.ps1.

Set-StrictMode -Version Latest

$script:PartnerProductName = "Partner"
$script:PartnerManifestSchema = "partner.desktop.windows_manifest/v1"
$script:PartnerInstallSchema = "partner.desktop.install/v1"
$script:PartnerInstallMarker = ".partner-install"
$script:PartnerUninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Partner"

function Write-PartnerLog {
    param(
        [Parameter(Mandatory = $true)][string]$Message,
        [string]$LogFile = "",
        [switch]$Quiet
    )
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-ddTHH:mm:ss"), $Message
    if (-not $Quiet) { Write-Host $line }
    if (-not [string]::IsNullOrWhiteSpace($LogFile)) {
        try {
            $dir = Split-Path -Parent $LogFile
            if ($dir -and -not (Test-Path -LiteralPath $dir)) {
                New-Item -ItemType Directory -Force -Path $dir | Out-Null
            }
            Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
        } catch {
            # logging must never abort an install/uninstall
        }
    }
}

function Assert-PartnerSafePath {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Label,
        [switch]$AllowAnyUserPath
    )
    if ([string]::IsNullOrWhiteSpace($Path)) { throw "$Label path is required" }
    $full = [System.IO.Path]::GetFullPath($Path)
    $root = [System.IO.Path]::GetPathRoot($full)
    if ($full.TrimEnd('\') -ieq $root.TrimEnd('\')) {
        throw "$Label must not be a drive root: $full"
    }
    $userProfile = [System.IO.Path]::GetFullPath($env:USERPROFILE)
    if ($full.TrimEnd('\') -ieq $userProfile.TrimEnd('\')) {
        throw "$Label must not be the user profile root: $full"
    }
    $blocked = @()
    foreach ($candidate in @($env:SystemRoot, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramData)) {
        if (-not [string]::IsNullOrWhiteSpace($candidate)) {
            $blocked += [System.IO.Path]::GetFullPath($candidate).TrimEnd('\')
        }
    }
    foreach ($b in $blocked) {
        if (($full.TrimEnd('\') -ieq $b) -or $full.StartsWith($b + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "$Label must not be inside a system directory ($b): $full"
        }
    }
    $local = ""
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $local = [System.IO.Path]::GetFullPath($env:LOCALAPPDATA).TrimEnd('\')
    }
    $inLocal = $local -and (($full.TrimEnd('\') -ieq $local) -or $full.StartsWith($local + '\', [System.StringComparison]::OrdinalIgnoreCase))
    if (-not $AllowAnyUserPath -and -not $inLocal) {
        throw "$Label must be under %LOCALAPPDATA% for a per-user install: $full (use -Portable for a standalone directory)"
    }
    return $full
}

function Get-PartnerSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Read-PartnerSums {
    param([Parameter(Mandatory = $true)][string]$SumsPath)
    if (-not (Test-Path -LiteralPath $SumsPath -PathType Leaf)) {
        throw "SHA256SUMS not found: $SumsPath"
    }
    $rows = New-Object System.Collections.ArrayList
    $seen = @{}
    $lineNo = 0
    foreach ($line in [System.IO.File]::ReadAllLines($SumsPath)) {
        $lineNo++
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $m = [regex]::Match($line, '^([0-9a-fA-F]{64})  (.+)$')
        if (-not $m.Success) { throw "SHA256SUMS line $lineNo is malformed" }
        $hash = $m.Groups[1].Value.ToLowerInvariant()
        $rel = $m.Groups[2].Value
        if ($rel.StartsWith('/') -or $rel.StartsWith('\') -or $rel.Contains('\') -or $rel.Contains(':') -or
            $rel -match '(^|/)\.\.(/|$)' -or $rel -match '(^|/)\.(/|$)' -or $rel -match '//') {
            throw "SHA256SUMS line $lineNo has an unsafe path: $rel"
        }
        if ($seen.ContainsKey($rel)) { throw "SHA256SUMS duplicate path: $rel" }
        $seen[$rel] = $true
        [void]$rows.Add((New-Object PSObject -Property @{ Hash = $hash; Path = $rel }))
    }
    return ,$rows
}

function Get-PartnerRelativePath {
    param([Parameter(Mandatory = $true)][string]$Root, [Parameter(Mandatory = $true)][string]$Path)
    $rootFull = [System.IO.Path]::GetFullPath($Root).TrimEnd('\')
    $pathFull = [System.IO.Path]::GetFullPath($Path)
    if ($pathFull -ieq $rootFull) { return "" }
    if (-not $pathFull.StartsWith($rootFull + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "path escapes root: $pathFull"
    }
    return $pathFull.Substring($rootFull.Length + 1).Replace('\', '/')
}

function Assert-PartnerPackageIntegrity {
    param(
        [Parameter(Mandatory = $true)][string]$PackageDir,
        [switch]$Strict
    )
    $pkg = [System.IO.Path]::GetFullPath($PackageDir)
    $sumsPath = Join-Path $pkg "SHA256SUMS"
    $manifestPath = Join-Path $pkg "manifest.json"
    if (-not (Test-Path -LiteralPath $pkg -PathType Container)) { throw "package directory not found: $pkg" }
    if (-not (Test-Path -LiteralPath $sumsPath -PathType Leaf)) { throw "package is missing SHA256SUMS (refusing unverified install)" }
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) { throw "package is missing manifest.json" }

    $rows = Read-PartnerSums -SumsPath $sumsPath
    if ($rows.Count -eq 0) { throw "SHA256SUMS is empty" }
    $listed = @{}
    foreach ($row in $rows) {
        $target = Join-Path $pkg ($row.Path -replace '/', '\')
        if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { throw ("package file missing: " + $row.Path) }
        $actual = Get-PartnerSha256 -Path $target
        if ($actual -ne $row.Hash) { throw ("package hash mismatch: " + $row.Path) }
        $listed[$row.Path] = $row.Hash
    }
    if (-not $listed.ContainsKey("manifest.json")) { throw "SHA256SUMS does not cover manifest.json (refusing unverified manifest)" }

    $manifest = $null
    try {
        $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        throw ("manifest.json is not valid JSON: " + $_.Exception.Message)
    }
    if ($null -eq $manifest -or $manifest.schema -ne $script:PartnerManifestSchema) {
        throw "manifest.json has an unexpected schema"
    }

    $manifestMap = @{}
    $sb = New-Object System.Text.StringBuilder
    foreach ($file in $manifest.files) {
        $rel = [string]$file.path
        $hash = ([string]$file.sha256).ToLowerInvariant()
        if ([string]::IsNullOrWhiteSpace($rel) -or $hash -notmatch '^[0-9a-f]{64}$') {
            throw "manifest.json contains an invalid file entry"
        }
        if ($manifestMap.ContainsKey($rel)) { throw ("manifest.json duplicate path: " + $rel) }
        $manifestMap[$rel] = $hash
        [void]$sb.Append($hash + "  " + $rel + "`n")
    }
    $sumsPayload = @{}
    foreach ($key in $listed.Keys) {
        if ($key -ne "manifest.json") { $sumsPayload[$key] = $listed[$key] }
    }
    if ($manifestMap.Count -ne $sumsPayload.Count) {
        throw "manifest.json and SHA256SUMS disagree on the payload file count"
    }
    foreach ($key in $manifestMap.Keys) {
        if (-not $sumsPayload.ContainsKey($key) -or $sumsPayload[$key] -ne $manifestMap[$key]) {
            throw ("manifest.json and SHA256SUMS disagree on: " + $key)
        }
    }
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($sb.ToString()))
        $aggregate = ([BitConverter]::ToString($bytes)).Replace('-', '').ToLowerInvariant()
    } finally {
        $sha.Dispose()
    }
    if ($aggregate -ne ([string]$manifest.aggregate_sha256).ToLowerInvariant()) {
        throw "manifest.json aggregate_sha256 does not match its file list"
    }

    if ($Strict) {
        $allowed = @{}
        foreach ($key in $listed.Keys) { $allowed[$key] = $true }
        $allowed["SHA256SUMS"] = $true
        foreach ($path in @(Get-ChildItem -LiteralPath $pkg -Recurse -File -Force)) {
            $rel = Get-PartnerRelativePath -Root $pkg -Path $path.FullName
            if (-not $allowed.ContainsKey($rel)) { throw ("unlisted file in package: " + $rel) }
        }
    }
    return $manifest
}

function Get-PartnerInstallInfo {
    param([Parameter(Mandatory = $true)][string]$InstallDir)
    $versionPath = Join-Path $InstallDir "version.json"
    if (-not (Test-Path -LiteralPath $versionPath -PathType Leaf)) { return $null }
    try {
        return (Get-Content -LiteralPath $versionPath -Raw -Encoding UTF8 | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Test-PartnerInstallMarker {
    param([Parameter(Mandatory = $true)][string]$InstallDir)
    return (Test-Path -LiteralPath (Join-Path $InstallDir $script:PartnerInstallMarker) -PathType Leaf)
}

function Get-PartnerDataDir {
    param([Parameter(Mandatory = $true)][string]$InstallDir, [switch]$Portable)
    if ($Portable) { return (Join-Path ([System.IO.Path]::GetFullPath($InstallDir)) "data") }
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        return (Join-Path ([System.IO.Path]::GetFullPath($env:LOCALAPPDATA)) "Partner")
    }
    return (Join-Path $env:USERPROFILE "AppData\Local\Partner")
}

function Resolve-PartnerDataDir {
    param(
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [string]$DataDir = "",
        [switch]$Portable
    )
    if (-not [string]::IsNullOrWhiteSpace($DataDir)) { return $DataDir }
    $file = Join-Path $InstallDir "data-dir.txt"
    if (Test-Path -LiteralPath $file -PathType Leaf) {
        try {
            $raw = [System.IO.File]::ReadAllText($file).Trim()
            if ($raw) { return $raw }
        } catch {
        }
    }
    return (Get-PartnerDataDir -InstallDir $InstallDir -Portable:$Portable)
}

function Stop-PartnerCore {
    param(
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [Parameter(Mandatory = $true)][string]$DataDir,
        [switch]$Force
    )
    $appDir = Join-Path $InstallDir "app"
    $python = Join-Path $InstallDir "runtime\python\python.exe"
    $readyPath = Join-Path $DataDir "run\ready.json"
    $wasRunning = $false
    if (Test-Path -LiteralPath $readyPath -PathType Leaf) {
        try {
            $ready = Get-Content -LiteralPath $readyPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($ready.status -eq "ready" -or $ready.status -eq "starting") { $wasRunning = $true }
        } catch {
        }
    }
    if (Test-Path -LiteralPath $python -PathType Leaf) {
        $savedHome = $env:PARTNER_DESKTOP_HOME
        $savedRoot = $env:PARTNER_ROOT
        $savedPythonPath = $env:PYTHONPATH
        try {
            $env:PARTNER_DESKTOP_HOME = $DataDir
            $env:PARTNER_ROOT = $appDir
            $env:PYTHONPATH = $appDir
            Push-Location -LiteralPath $appDir
            try {
                & $python -m partner.desktop.launcher --stop --home $DataDir --workspace (Join-Path $DataDir "workspace") --stop-timeout 12 2>&1 | Out-Null
            } catch {
                Write-PartnerLog -Message ("launcher --stop failed: " + $_.Exception.Message) -LogFile (Join-Path $DataDir "logs\install.log")
            } finally {
                Pop-Location
            }
        } finally {
            $env:PARTNER_DESKTOP_HOME = $savedHome
            $env:PARTNER_ROOT = $savedRoot
            $env:PYTHONPATH = $savedPythonPath
        }
    }
    $own = @()
    foreach ($p in @(Get-Process -Name PartnerApp -ErrorAction SilentlyContinue)) {
        try {
            $exe = $p.Path
            if ($exe -and $exe.StartsWith($InstallDir.TrimEnd('\') + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
                $own += $p
            }
        } catch {
        }
    }
    if ($own.Count -gt 0) {
        if (-not $Force) {
            throw "PartnerApp from this install is still running; close it before continuing (or pass -Force)"
        }
        foreach ($p in $own) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 2
    }
    return $wasRunning
}

function New-PartnerShortcut {
    param(
        [Parameter(Mandatory = $true)][string]$ShortcutPath,
        [Parameter(Mandatory = $true)][string]$TargetPath,
        [string]$Arguments = "",
        [string]$WorkingDirectory = "",
        [string]$Description = "",
        [string]$IconLocation = ""
    )
    $dir = Split-Path -Parent $ShortcutPath
    if ($dir -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $shell = New-Object -ComObject WScript.Shell
    try {
        $shortcut = $shell.CreateShortcut($ShortcutPath)
        $shortcut.TargetPath = $TargetPath
        $shortcut.Arguments = $Arguments
        $shortcut.WorkingDirectory = $WorkingDirectory
        $shortcut.Description = $Description
        if (-not [string]::IsNullOrWhiteSpace($IconLocation)) { $shortcut.IconLocation = $IconLocation }
        $shortcut.Save()
    } finally {
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
    }
}

function Set-PartnerUninstallRegistry {
    param(
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [Parameter(Mandatory = $true)][string]$Version,
        [Parameter(Mandatory = $true)][string]$UninstallString
    )
    $key = $script:PartnerUninstallKey
    New-Item -Path $key -Force | Out-Null
    Set-ItemProperty -Path $key -Name "DisplayName" -Value "Partner"
    Set-ItemProperty -Path $key -Name "DisplayVersion" -Value $Version
    Set-ItemProperty -Path $key -Name "Publisher" -Value "Partner"
    Set-ItemProperty -Path $key -Name "InstallLocation" -Value $InstallDir
    Set-ItemProperty -Path $key -Name "UninstallString" -Value $UninstallString
    Set-ItemProperty -Path $key -Name "DisplayIcon" -Value (Join-Path $InstallDir "partnerapp\PartnerApp.exe")
    Set-ItemProperty -Path $key -Name "NoModify" -Value 1 -Type DWord
    Set-ItemProperty -Path $key -Name "NoRepair" -Value 1 -Type DWord
}

function Remove-PartnerUninstallRegistry {
    if (Test-Path -Path $script:PartnerUninstallKey) {
        Remove-Item -Path $script:PartnerUninstallKey -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Write-PartnerJsonFile {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)]$Object
    )
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $json = $Object | ConvertTo-Json -Depth 8
    $tmp = $Path + ".tmp"
    [System.IO.File]::WriteAllText($tmp, $json + "`n", (New-Object System.Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $tmp -Destination $Path -Force
}
