@echo off
rem Installs Molly into .venv and downloads the speech models. Safe to run again.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
py -3.13 -m venv .venv 2>nul || py -3 -m venv .venv 2>nul || python -m venv .venv
if errorlevel 1 (
  echo Python 3.11 or newer is needed. Get it from https://www.python.org/downloads/
  goto failed
)
:install
echo Installing packages...
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r requirements.txt || goto failed
echo Downloading the voice, about 60 MB...
if not exist "data\models\piper" mkdir "data\models\piper"
".venv\Scripts\python.exe" -m piper_tts.download_voices en_GB-cori-medium --data-dir data\models\piper || echo The voice was not downloaded. Molly will use the Windows voice.
echo Downloading speech recognition, about 460 MB the first time...
".venv\Scripts\python.exe" -c "from molly.config import Config; from molly.voice.stt import Transcriber; Transcriber(Config.load()).load()" || echo Speech recognition was not downloaded. Typing still works.
where ollama >nul 2>nul || echo Ollama was not found. Install it from https://ollama.com, then run: ollama pull qwen3:8b
echo.
".venv\Scripts\python.exe" -m molly --check || goto failed
echo.
echo Setup finished. Start Molly with Molly.cmd
exit /b 0
:failed
echo.
echo Setup did not finish. Fix the problem above and run setup.cmd again.
pause
exit /b 1
