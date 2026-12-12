AOS Data Studio - Built Package
================================
Project : P (v1)
Jobs    : 3 (run in order, stop on first failure)
Built   : 2026-11-10T13:15:36.939034 UTC

Run now
  run_m2.bat
  Optional overrides:   run_m2.bat --context Full_Load=1 --context Time_Zone=3
  Single job:           run_m2.bat --job "<job name>"
  Keep going on errors: run_m2.bat --continue-on-error

Daily schedule (like a Talend scheduled job)
  schedule_daily.bat 02:00          <- creates Windows Task Scheduler task "AOS_m2"
  or in Task Scheduler:  Program = run_m2.bat   Start in = this folder

Logs   : logs\ (last 30 runs kept).  Exit code: 0 ok, 1 job failed, 2 setup error, 3 already running.

Requirements: AOS Data Studio installed at
  D:\Ahmed\Tools\AOS-Data-Studio-COMPLETE-v2.0\AOS-Data-Studio-Complete
(the .bat files call it; set AOS_EXE to override, e.g. on another machine).
Task Scheduler GUI: Action = Start a program -> Program/script = run_m2.bat
  Start in = this folder.  Tip: choose 'Run whether user is logged on or not'.

SECURITY: package.json contains the database credentials of the connections
used by these jobs - keep this folder private.
