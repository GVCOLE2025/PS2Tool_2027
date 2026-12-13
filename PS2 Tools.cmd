@echo off
setlocal
set "APP=%~dp0"
if not exist "%APP%.venv\Scripts\python.exe" (
    python -m venv "%APP%.venv" || goto :err
    "%APP%.venv\Scripts\pip.exe" install -r "%APP%requirements.txt" || goto :err
)
start "" "%APP%.venv\Scripts\pythonw.exe" "%APP%ps2_tools_gui.py"
exit /b 0
:err
echo Failed to set up the Python virtual environment. Ensure Python 3.10+ is installed and on PATH.
pause
exit /b 1
