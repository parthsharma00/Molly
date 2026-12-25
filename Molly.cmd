@echo off
rem Starts Molly without a console window. Problems are logged to data\logs\molly.log.
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Molly is not set up yet. Running setup.cmd first.
  call "%~dp0setup.cmd" || exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m molly
