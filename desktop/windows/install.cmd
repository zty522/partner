@echo off
rem Double-click wrapper for install.ps1 (per-user install; no admin required).
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
exit /b %ERRORLEVEL%
