@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m scheduler
if errorlevel 1 pause
