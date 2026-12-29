@echo off
setlocal
cd /d "%~dp0"

echo [SuiSheng] Building standalone SuiSheng.exe with PyInstaller...
if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else if exist "..\.venv\Scripts\python.exe" (
    set "PY=..\.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

"%PY%" -m pip install pyinstaller mss
if errorlevel 1 (
    echo [ERROR] Failed to install PyInstaller / mss. Check your network or Python installation.
    exit /b 1
)

set "ICON_ARG="
if exist "assets\SuiSheng.ico" set "ICON_ARG=--icon=assets\SuiSheng.ico"
if not defined ICON_ARG if exist "..\assets\SuiSheng.ico" set "ICON_ARG=--icon=..\assets\SuiSheng.ico"

if exist "windows\miniskydive_win.py" (
    set "ENTRY=windows\miniskydive_win.py"
) else (
    set "ENTRY=miniskydive_win.py"
)

"%PY%" -m PyInstaller --noconfirm --clean --noconsole --onefile --name SuiSheng %ICON_ARG% "%ENTRY%"
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed. See the log above for details.
    exit /b 1
)

if not exist "dist\SuiSheng.exe" (
    echo [ERROR] PyInstaller finished but dist\SuiSheng.exe was not produced.
    exit /b 1
)
echo [OK] Standalone executable ready at "%CD%\dist\SuiSheng.exe"
