@echo off
rem Partner desktop launcher wrapper (debug / portable fallback).
rem The Start Menu shortcut invokes pythonw.exe -m partner.desktop.launcher
rem directly with explicit --home/--workspace; this wrapper is for portable
rem use or troubleshooting from a console.
setlocal EnableExtensions
set "PARTNER_INSTALL=%~dp0"
if "%PARTNER_INSTALL:~-1%"=="\" set "PARTNER_INSTALL=%PARTNER_INSTALL:~0,-1%"
set "PARTNER_ROOT=%PARTNER_INSTALL%\app"
set "PYTHONPATH=%PARTNER_INSTALL%\app"
set "PARTNER_DESKTOP_HOME="
if exist "%PARTNER_INSTALL%\data-dir.txt" (
  set /p PARTNER_DESKTOP_HOME=<"%PARTNER_INSTALL%\data-dir.txt"
)
if not defined PARTNER_DESKTOP_HOME if exist "%PARTNER_INSTALL%\data" set "PARTNER_DESKTOP_HOME=%PARTNER_INSTALL%\data"
set "PARTNER_PYTHON=%PARTNER_INSTALL%\runtime\python\pythonw.exe"
if not exist "%PARTNER_PYTHON%" set "PARTNER_PYTHON=%PARTNER_INSTALL%\runtime\python\python.exe"
if not exist "%PARTNER_PYTHON%" (
  echo Partner runtime not found under "%PARTNER_INSTALL%\runtime\python". Reinstall Partner.
  exit /b 1
)
if not exist "%PARTNER_INSTALL%\partnerapp\PartnerApp.exe" (
  echo PartnerApp.exe not found under "%PARTNER_INSTALL%\partnerapp". Reinstall Partner.
  exit /b 1
)
cd /d "%PARTNER_INSTALL%\app"
start "" "%PARTNER_PYTHON%" -m partner.desktop.launcher --app-exe "%PARTNER_INSTALL%\partnerapp\PartnerApp.exe" --exit-with-app
endlocal
exit /b 0
