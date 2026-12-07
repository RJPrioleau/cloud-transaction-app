@echo off
setlocal
cd /d "%~dp0"
pwsh.exe -NoProfile -File ".\start_app.ps1" -RestartIfStale
if errorlevel 1 (
    echo.
    echo The app could not start. See the message above.
    pause
    exit /b 1
)
start "" "http://127.0.0.1:5000/"
