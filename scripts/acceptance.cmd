@echo off
setlocal
set "ROOT=%~dp0"
if not exist "%ROOT%src\agenthub_install\__init__.py" if exist "%ROOT%..\src\agenthub_install\__init__.py" set "ROOT=%ROOT%.."
if "%ROOT:~-1%" neq "\" set "ROOT=%ROOT%\"
cd /d "%ROOT%"
set "PY=%AGENTHUB_PYTHON%"
if not defined PY (
  for /f "delims=" %%i in ('python -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%i"
)
if not defined PY (
  echo [ERROR] No Python found. Set AGENTHUB_PYTHON or install Python 3.13.
  exit /b 1
)
set "PYTHONPATH=%ROOT%src"
if not exist "%ROOT%evidence" mkdir "%ROOT%evidence"
echo [G06] Simulated clean-environment acceptance using %PY%
"%PY%" -B -X utf8 -m agenthub_install.cli acceptance --python "%PY%" --out "%ROOT%evidence\acceptance_report.json" %*
set "RC=%ERRORLEVEL%"
echo [G06] report: %ROOT%evidence\acceptance_report.json
exit /b %RC%

