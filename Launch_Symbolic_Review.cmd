@echo off
setlocal
cd /d "%~dp0"
set "TEMP=%~dp0results\tmp"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
set "PYTHONDONTWRITEBYTECODE=1"
if not exist "%TEMP%\" mkdir "%TEMP%"
if not exist "%TEMP%\" exit /b 1
if not exist ".venv\Scripts\pythonw.exe" (
    echo The project Python environment is missing.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -c "from PyQt6.QtWidgets import QApplication" || (
    echo Install the GUI dependencies with .venv\Scripts\python -m pip install -r symbolic_reasoning\desktop\requirements.txt
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "symbolic_review.py" %*
