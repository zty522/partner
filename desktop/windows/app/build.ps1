# Build PartnerApp.exe from PartnerApp.cs using the built-in .NET Framework csc.
#
# The WebView2 SDK DLLs (Microsoft.Web.WebView2.Core.dll / WinForms.dll /
# WebView2Loader.dll) and partner.ico live next to PartnerApp.cs in this folder.
# The WebView2 *Runtime* itself is a system component on Windows 11 (Edge).
param(
    [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $OutDir) { $OutDir = $here }
if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Force -Path $OutDir | Out-Null }

$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe" }
if (-not (Test-Path $csc)) {
    throw "csc.exe was not found (.NET Framework 4.x is required to build PartnerApp.exe)."
}

$compilerArgs = @(
    "/nologo",
    "/target:winexe",
    "/out:$(Join-Path $OutDir 'PartnerApp.exe')",
    "/r:$(Join-Path $here 'Microsoft.Web.WebView2.Core.dll')",
    "/r:$(Join-Path $here 'Microsoft.Web.WebView2.WinForms.dll')",
    "/r:System.Windows.Forms.dll",
    "/r:System.Drawing.dll",
    "$(Join-Path $here 'PartnerApp.cs')"
)
& $csc @compilerArgs
if ($LASTEXITCODE -ne 0) { throw "csc failed with exit code $LASTEXITCODE" }

foreach ($name in @("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll", "partner.ico")) {
    $from = Join-Path $here $name
    $to = Join-Path $OutDir $name
    if ((Test-Path $from) -and ((Resolve-Path $from).Path -ne (Join-Path $OutDir $name))) {
        if (-not (Test-Path $to)) { Copy-Item -Path $from -Destination $to -Force }
    }
}
Write-Host "[partner] built $(Join-Path $OutDir 'PartnerApp.exe')"
