@echo off
setlocal
cd /d "%~dp0"
if exist "..\..\pyproject.toml" cd /d "..\.."
if exist ".venv\Scripts\python.exe" goto configure
py -3.12 -V >nul 2>&1
if not errorlevel 1 goto create
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" goto direct
winget install --exact --id Python.Python.3.12 --scope user --source winget
if errorlevel 1 goto fail
:direct
"%LocalAppData%\Programs\Python\Python312\python.exe" -m venv .venv
if errorlevel 1 goto fail
goto configure
:create
py -3.12 -m venv .venv
if errorlevel 1 goto fail
:configure
if exist pyproject.toml ".venv\Scripts\python.exe" -m pip install --no-deps -e .
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m scripts.configure_worker
if errorlevel 1 goto fail
echo Ready. Double-click Start-Enling.cmd to run.
pause
exit /b 0
:fail
echo Installation incomplete. Check Python 3.12, winget and network.
pause
exit /b 1
