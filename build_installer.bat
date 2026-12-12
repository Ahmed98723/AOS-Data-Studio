@echo off
setlocal
cd /d "%~dp0"
if not exist "dist\AOS Studio\AOS Studio.exe" call build_desktop.bat
set ISCC=
for %%P in ("%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe" "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe") do if exist %%P set ISCC=%%~P
if "%ISCC%"=="" (
  echo Inno Setup 6 not found. Install it from https://jrsoftware.org/isdl.php or: winget install JRSoftware.InnoSetup
  exit /b 1
)
"%ISCC%" installer.iss
echo.
echo Installer: installer_output\AOS-Studio-Setup-2.0.exe
endlocal
