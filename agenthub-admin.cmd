@echo off
setlocal
cd /d "%~dp0"
rem v0.4.0: same program root and external data root as start.cmd
if not defined AGENTHUB_DATA_DIR call "%~dp0scripts\data_root_env.cmd"
if not defined AGENTHUB_DATA_DIR (
  echo [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root ^<absolute path^>.
  exit /b 5
)
set "AGENTHUB_APP_ROOT=%~dp0"
rem AD01 fix (BUG-AA02-01 follow-up): this entry resolves the data root but did
rem not derive the paths start.cmd derives, so task-scan/task-list looked for
rem <program root>\config\n02.json and exited CONFIG_MISSING.  Same rule as
rem agenthub.cmd / runtime_doctor.cmd; nothing outside the data root is used.
if not defined AGENTHUB_N02_CONFIG set "AGENTHUB_N02_CONFIG=%AGENTHUB_DATA_DIR%\config\n02.json"
if not defined AGENTHUB_ENGINEERING_ROOT set "AGENTHUB_ENGINEERING_ROOT=%AGENTHUB_DATA_DIR%\engineering"
if not defined L05_DATA_DIR set "L05_DATA_DIR=%AGENTHUB_DATA_DIR%"
rem B5/B7 (AD01): same selector-directory contract as start.cmd, so admin
rem commands do not invent a second pointer layout.
if not defined AGENTHUB_RUNTIME_SELECTOR set "AGENTHUB_RUNTIME_SELECTOR=%AGENTHUB_DATA_DIR%\runtime"
set "PYTHONPATH=%~dp0;%~dp0src"
set "AH_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%AH_PY%" (
  echo [agenthub-admin] .venv is missing. Run install.cmd first.
  exit /b 2
)
"%AH_PY%" -X utf8 -B "%~dp0scripts\agenthub_admin.py" %*
exit /b %ERRORLEVEL%
