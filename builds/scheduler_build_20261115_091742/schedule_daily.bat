@echo off
REM Registers this package in Windows Task Scheduler (daily).
REM Usage: schedule_daily.bat [HH:MM]      (default 02:00)
setlocal
set "RUN_AT=%~1"
if "%RUN_AT%"=="" set "RUN_AT=02:00"
schtasks /Create /SC DAILY /TN "AOS_scheduler_build_dc36e18b" /TR "\"%~dp0run_scheduler_build.bat\"" /ST %RUN_AT% /F
if errorlevel 1 ( echo Failed - try running this file as Administrator. & exit /b 1 )
echo Task "AOS_scheduler_build_dc36e18b" created: daily at %RUN_AT%.
echo To remove: schtasks /Delete /TN "AOS_scheduler_build_dc36e18b" /F
