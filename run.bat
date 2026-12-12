@echo off
title AOS Data Studio ETL Server
cd /d "%~dp0"

echo ===================================================
echo           AOS DATA STUDIO - ETL SERVER
echo ===================================================
echo [INFO] Working Directory: %CD%

if not exist ".\venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment not found at .\venv\Scripts\python.exe
    pause
    exit /b 1
)

:: Launch browser in background after 2 seconds
start "" cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:5000"

:loop
echo [%date% %time%] Starting AOS Data Studio on http://localhost:5000 ...
.\venv\Scripts\python.exe server.py
echo [%date% %time%] [WARNING] Server stopped. Auto-restarting in 3 seconds...
timeout /t 3 /nobreak >nul
goto loop
