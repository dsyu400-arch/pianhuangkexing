@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -File "%~dp0setup-startup.ps1" -Mode Review
if errorlevel 1 (
 echo Installation failed. See the message above.
 pause
 exit /b 1
)
echo Review worker is running. You can close this window.
pause
