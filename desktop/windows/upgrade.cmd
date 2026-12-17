@echo off
rem Run from the NEW package directory to upgrade/repair an existing install.
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0upgrade.ps1" %*
exit /b %ERRORLEVEL%
