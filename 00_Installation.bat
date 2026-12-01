@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3.13 -m venv .venv
  if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install -r requirements-moe.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" run_project.py smoke
if errorlevel 1 goto failed
echo Setup and smoke tests completed.
pause
exit /b 0
:failed
echo Setup failed. See the error above. Install Python 3.12 if needed.
pause
exit /b 1
