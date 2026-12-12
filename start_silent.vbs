Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "D:\Ahmed\Tools\AOS-Data-Studio-COMPLETE-v2.0\AOS-Data-Studio-Complete"
WshShell.Run "cmd /c .\venv\Scripts\python.exe server.py", 0, False
WScript.Sleep 1500
WshShell.Run "http://localhost:5000"
