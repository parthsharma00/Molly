@echo off
rem Optional: installs the custom voice model (Qwen3-TTS 0.6B) into .venv-voice.
rem Needs an NVIDIA graphics card and about 9 GB of disk space. Safe to run again.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run setup.cmd first.
  goto failed
)
where nvidia-smi >nul 2>nul || (
  echo The custom voice needs an NVIDIA graphics card, and none was found.
  goto failed
)
if not exist ".venv-voice\Scripts\python.exe" ".venv\Scripts\python.exe" -m venv .venv-voice || goto failed
del ".venv-voice\molly-engine.txt" 2>nul
echo Installing packages, about 3 GB to download...
set INDEX=https://download.pytorch.org/whl/cu132
where uv >nul 2>nul && goto with_uv
".venv-voice\Scripts\python.exe" -m pip install --disable-pip-version-check torch==2.16.0 torchaudio==2.11.1 --index-url %INDEX% || goto failed
".venv-voice\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements-voice.txt || goto failed
goto model
:with_uv
uv pip install -p .venv-voice torch==2.16.0 torchaudio==2.11.1 --index-url %INDEX% || goto failed
uv pip install -p .venv-voice -r requirements-voice.txt || goto failed
:model
echo Downloading the voice model, about 2.5 GB the first time...
".venv-voice\Scripts\python.exe" -c "from huggingface_hub import snapshot_download as d; d('Qwen/Qwen3-TTS-12Hz-0.6B-Base')" || goto failed
".venv-voice\Scripts\python.exe" -c "import torch, faster_qwen3_tts; assert torch.cuda.is_available(), 'PyTorch cannot use the graphics card. Update the NVIDIA driver.'" || goto failed
>".venv-voice\molly-engine.txt" echo qwen
echo.
echo Done. In Molly, open Settings, then Voice, and choose a recording.
exit /b 0
:failed
echo.
echo The custom voice was not installed. Molly keeps using her ordinary voice.
pause
exit /b 1
