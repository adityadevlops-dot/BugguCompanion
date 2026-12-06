@echo off
REM Launch Buggu from wherever this .bat lives, so the project can be moved
REM (e.g. out of OneDrive into C:\dev\buggu) without editing this file.
setlocal
cd /d "%~dp0"

if not exist "venv\Scripts\python.exe" (
    echo Virtual environment not found.
    echo Create it first:  powershell -ExecutionPolicy Bypass -File scripts\setup_venv.ps1
    echo See docs\MIGRATION.md for the full sequence.
    if errorlevel 0 pause
    exit /b 1
)

set "PYTHONPATH=%~dp0"
"%~dp0venv\Scripts\python.exe" main.py
if errorlevel 1 pause
endlocal
