AOS Data Studio - Built Package
================================
Project : Scheduler Build (v1.0.0)
Jobs    : 2 (run in order, stop on first failure)
Built   : 2026-11-15T09:17:42.512097 UTC

Run now
  run_scheduler_build.bat
  Optional overrides:   run_scheduler_build.bat --context Full_Load=1 --context Time_Zone=3
  Single job:           run_scheduler_build.bat --job "<job name>"
  Keep going on errors: run_scheduler_build.bat --continue-on-error

Daily schedule (like a Talend scheduled job)
  schedule_daily.bat 02:00          <- creates Windows Task Scheduler task "AOS_scheduler_build_dc36e18b"
  or in Task Scheduler:  Program = run_scheduler_build.bat   Start in = this folder

Logs   : logs\ (last 30 runs kept).  Exit code: 0 ok, 1 job failed, 2 setup error, 3 already running.

Requirements: AOS Data Studio installed at
  D:\Ahmed\Tools\AOS-Data-Studio-COMPLETE-v2.0\AOS-Data-Studio-Complete
(the .bat files call it; set AOS_EXE to override, e.g. on another machine).
Task Scheduler GUI: Action = Start a program -> Program/script = run_scheduler_build.bat
  Start in = this folder.  Tip: choose 'Run whether user is logged on or not'.

SECURITY: package.json contains the database credentials of the connections
used by these jobs - keep this folder private.
