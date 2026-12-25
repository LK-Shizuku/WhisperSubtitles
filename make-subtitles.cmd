@echo off
chcp 65001 >nul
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
if not exist "%ROOT%venv\Scripts\python.exe" (
  echo [ERROR] Python environment not found. Reinstall or check README.md.
  pause
  exit /b 1
)
"%ROOT%venv\Scripts\python.exe" "%ROOT%scripts\make_subtitles.py" %*
set "CODE=%ERRORLEVEL%"
echo.
if not "%CODE%"=="0" echo [ERROR] exit code %CODE%
pause
exit /b %CODE%
