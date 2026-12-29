@echo off
cd /d "%~dp0"
if exist "..\..\pyproject.toml" cd /d "..\.."
".venv\Scripts\python.exe" -m scheduler
if errorlevel 1 pause
