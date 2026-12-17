@echo off
rem Data-retaining uninstall by default; pass -PurgeData to remove user data.
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1" %*
exit /b %ERRORLEVEL%
