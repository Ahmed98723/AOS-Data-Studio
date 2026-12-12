@echo off
setlocal
cd /d "%~dp0"

if not exist ".\venv\Scripts\python.exe" (
    echo Virtual environment not found.
    exit /b 1
)

echo Installing desktop build dependencies...
.\venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
if errorlevel 1 exit /b 1

echo Building AOS Studio Desktop...
.\venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath dist --workpath "%TEMP%\aos_pyi_build" --windowed --onedir --name "AOS Studio" --icon app.ico --add-data "index.html;." --add-data "assets;assets" --add-data "app.ico;." --add-data "instantclient_19_24;instantclient_19_24" --hidden-import aos_cli --hidden-import talend_import --hidden-import project_tools --hidden-import etl_steps desktop_app.py

echo.
echo Desktop application created at: dist\AOS Studio\AOS Studio.exe
endlocal


