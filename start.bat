@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv || goto fail
)
set "PY=.venv\Scripts\python.exe"
"%PY%" -c "import sys;sys.exit(sys.version_info < (3,11))" || goto fail
fc /b requirements.txt .venv\installed.txt >nul 2>&1
if errorlevel 1 (
  "%PY%" -m pip install -r requirements.txt || goto fail
  copy /y requirements.txt .venv\installed.txt >nul
)
"%PY%" -m app.main %*
if errorlevel 1 goto fail
exit /b 0
:fail
echo Check Python 3.11+, requirements.txt and .env. See README.md.
pause
exit /b 1
