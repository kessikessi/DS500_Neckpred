@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run 00_Installation.bat first.
  pause
  exit /b 1
)
echo This evaluates the frozen winner on the final test period.
choice /C JN /M "Proceed with final evaluation?"
if errorlevel 2 exit /b 0
".venv\Scripts\python.exe" run_project.py final
if errorlevel 1 echo ERROR - see output above.
pause
