@echo off
REM ================================================================
REM  AOS Data Studio - built package: Scheduler Build
REM  Jobs: Main Job, Child Job
REM  Built (UTC): 2026-12-08T13:56:22.545704
REM  Run manually or from Windows Task Scheduler.
REM  Extra args are passed through, e.g.:  run.bat --context Full_Load=1
REM ================================================================
setlocal
set "AOS_HOME=D:\Ahmed\Tools\AOS-Data-Studio-COMPLETE-v2.0\AOS-Data-Studio-Complete"
if not defined AOS_PYTHON set "AOS_PYTHON=D:\Ahmed\Tools\AOS-Data-Studio-COMPLETE-v2.0\AOS-Data-Studio-Complete\venv\Scripts\python.exe"
cd /d "%~dp0"
"%AOS_PYTHON%" "%AOS_HOME%\aos_cli.py" --package "%~dp0package.json" %*
set "AOS_EXIT=%ERRORLEVEL%"
echo AOS finished with exit code %AOS_EXIT%
exit /b %AOS_EXIT%
