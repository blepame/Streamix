@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Virtual environment not found. See README.md, section "Installation".
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m streamix
