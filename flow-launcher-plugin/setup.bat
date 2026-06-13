@echo off
REM ===========================================================================
REM  Installs the plugin's Python dependency (psutil) into the local lib\
REM  folder so Flow Launcher's bundled Python can import it.
REM  Run this once after copying the plugin into Flow Launcher's Plugins folder.
REM ===========================================================================
setlocal
cd /d "%~dp0"
echo Installing psutil into .\lib ...
python -m pip install -r requirements.txt --target ".\lib" --upgrade
echo.
if exist "lib\psutil" (
    echo OK - psutil installed into lib\
) else (
    echo NOTE: if this failed, ensure Python is installed and on PATH.
)
echo Now restart Flow Launcher (or run the command: Restart Flow Launcher).
endlocal
