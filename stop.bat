@echo off
title Stop AOS Data Studio
cd /d "%~dp0"
echo ===================================================
echo           STOPPING AOS DATA STUDIO
echo ===================================================

set FOUND=0
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :5000 ^| findstr LISTENING') do (
    echo Stopping process PID: %%a
    taskkill /F /PID %%a >nul 2>&1
    set FOUND=1
)

if "%FOUND%"=="1" (
    echo [SUCCESS] AOS Data Studio server stopped successfully.
) else (
    echo [INFO] No server was running on port 5000.
)
timeout /t 2 >nul
