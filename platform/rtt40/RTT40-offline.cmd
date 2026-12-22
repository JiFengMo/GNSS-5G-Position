@echo off
setlocal
cd /d "%~dp0..\.."
if errorlevel 1 exit /b 1
set "PYTHONUTF8=1"
if exist ".cache\platform-night\venv\Scripts\python.exe" (
    ".cache\platform-night\venv\Scripts\python.exe" -B -X utf8 "platform\rtt40\desk.py"
) else (
    py -3 -B -X utf8 "platform\rtt40\desk.py"
)
if errorlevel 1 (
    echo RTT40 offline requires Python 3.11+, NumPy and PySide6 in this environment.
    pause
    exit /b 1
)
