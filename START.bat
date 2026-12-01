@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  call 00_Installation.bat
  if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" run_project.py prepare
if errorlevel 1 goto failed
".venv\Scripts\python.exe" run_project.py cv --jobs 4
if errorlevel 1 goto failed
echo CV finished. See out\official_bimodal_v8\leaderboard.csv
 echo Final test is NOT started automatically. Use 03_Final_Kalibrieren_Test.bat after selection.
pause
exit /b 0
:failed
echo ERROR - see output above.
pause
exit /b 1
