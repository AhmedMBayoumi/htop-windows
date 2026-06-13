@echo off
REM ===========================================================================
REM  Build a standalone HtopWindows.exe (no Python needed on the target PC)
REM  Requires: pip install pyinstaller
REM  Output:   dist\HtopWindows.exe
REM ===========================================================================
setlocal
cd /d "%~dp0"

echo Installing build/runtime dependencies...
python -m pip install --upgrade pyinstaller psutil

echo.
echo Building HtopWindows.exe ...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name HtopWindows ^
    --collect-submodules psutil ^
    --add-data "fonts;fonts" ^
    htop_windows.py

echo.
if exist "dist\HtopWindows.exe" (
    echo BUILD OK  ->  dist\HtopWindows.exe
) else (
    echo BUILD FAILED
)
endlocal
