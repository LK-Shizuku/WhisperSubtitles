@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "HF_HUB_OFFLINE=1"
set "TRANSFORMERS_OFFLINE=1"
set "HF_HUB_DISABLE_TELEMETRY=1"
set "TOKENIZERS_PARALLELISM=false"
set "TRANSFORMERS_NO_ADVISORY_WARNINGS=1"
set "TORCHINDUCTOR_CACHE_DIR=%ROOT%tmp\torchinductor"
if not exist "%ROOT%venv\Scripts\pythonw.exe" (
  echo [ERROR] Python environment not found. Check README.md.
  pause
  exit /b 1
)
start "" "%ROOT%venv\Scripts\pythonw.exe" "%ROOT%scripts\live_translate.py" %*
exit /b 0
