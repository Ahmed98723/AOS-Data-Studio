@echo off
REM Registers this package in Windows Task Scheduler (daily).
REM Usage: schedule_daily.bat [HH:MM]      (default 02:00)
setlocal
set "RUN_AT=%~1"
if "%RUN_AT%"=="" set "RUN_AT=02:00"
schtasks /Create /SC DAILY /TN "AOS_p" /TR "\"%~dp0run_p.bat\"" /ST %RUN_AT% /F
if errorlevel 1 ( echo Failed - try running this file as Administrator. & exit /b 1 )
echo Task "AOS_p" created: daily at %RUN_AT%.
echo To remove: schtasks /Delete /TN "AOS_p" /F
