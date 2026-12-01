@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run 00_Installation.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" run_project.py cv --jobs 4
if errorlevel 1 echo ERROR - see output above.
pause
