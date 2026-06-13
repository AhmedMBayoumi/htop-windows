@echo off
REM Double-click to uninstall "Htop for Windows".
REM (Keeps your settings; to also delete them, run with:  Uninstall.bat /purge )
setlocal
set PURGE=
if /I "%~1"=="/purge" set PURGE=-PurgeSettings
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Uninstall-HtopWindows.ps1" %PURGE%
echo.
pause
