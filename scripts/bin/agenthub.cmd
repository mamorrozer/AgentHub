@echo off
setlocal
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
set "ROOT=%ROOT:~0,-1%"
set "PYTHONPATH=%ROOT%;%ROOT%\src"
if not defined AGENTHUB_DATA_DIR call "%ROOT%scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root ^<absolute path^>.
  exit /b 5
)
if not defined AGENTHUB_PANEL_PORT set "AGENTHUB_PANEL_PORT=8765"
if not defined AGENTHUB_N02_CONFIG set "AGENTHUB_N02_CONFIG=%AGENTHUB_DATA_DIR%\config\n02.json"
if not defined AGENTHUB_ENGINEERING_ROOT set "AGENTHUB_ENGINEERING_ROOT=%AGENTHUB_DATA_DIR%\engineering"
if not defined L05_DATA_DIR set "L05_DATA_DIR=%AGENTHUB_DATA_DIR%"
rem B5 (AD01): selector env is a directory; switch.py appends ACTIVE_BASELINE.json.
if not defined AGENTHUB_RUNTIME_SELECTOR set "AGENTHUB_RUNTIME_SELECTOR=%AGENTHUB_DATA_DIR%\runtime"
set "PYTHONIOENCODING=utf-8"
set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set "NOARGS="
if "%~1"=="" set "NOARGS=1"
pushd "%ROOT%"
if defined NOARGS (
  "%PY%" -B -X utf8 -m agenthub_ux start
) else (
  "%PY%" -B -X utf8 -m agenthub_ux %*
)
set "RC=%ERRORLEVEL%"
popd
if not "%RC%"=="0" if defined NOARGS pause
endlocal & exit /b %RC%