@echo off
setlocal EnableDelayedExpansion
set "ROOT=%~dp0"
cd /d "%ROOT%"

set "PY="
if defined AGENTHUB_PYTHON set "PY=%AGENTHUB_PYTHON%"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY for /f "delims=" %%i in ('py -3.12 -c "import sys;print(sys.executable)" 2^>nul') do if not defined PY set "PY=%%i"
if not defined PY for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
if not defined PY (
  echo [ERROR] No official Python 3.12 found.
  echo         Install Python 3.12 or set AGENTHUB_PYTHON to python.exe.
  exit /b 1
)
"%PY%" -c "import sys;raise SystemExit(0 if sys.version_info[:2]==(3,12) else 3)" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.12 is required: %PY%
  exit /b 1
)
echo [1/4] Base Python: %PY%
"%PY%" -V

set "VENV=%ROOT%.venv"
if exist "%VENV%\" (
  set "OLD=%VENV%.previous-%RANDOM%%RANDOM%"
  echo [2/4] Quarantining old venv -^> !OLD!
  move "%VENV%" "!OLD!" >nul
)
echo [2/4] Creating clean venv ...
"%PY%" -m venv "%VENV%"
if errorlevel 1 exit /b 2
if not exist "%VENV%\Scripts\python.exe" (
  echo [ERROR] venv interpreter missing.
  exit /b 2
)

echo [3/4] Recording provenance ...
set "PYTHONPATH=%ROOT%src"
"%VENV%\Scripts\python.exe" -B -X utf8 "%ROOT%scripts\install_bootstrap.py" --root "%ROOT:~0,-1%" --base "%PY%"
if errorlevel 1 exit /b 3

set "WHEELS=%ROOT%wheels"
echo [4/4] Installing locked requirements from bundled wheels (offline) ...
if exist "%WHEELS%\*.whl" (
  "%VENV%\Scripts\python.exe" -m pip install --no-index --find-links "%WHEELS%" -r "%ROOT%requirements.lock"
  if errorlevel 1 echo [WARN] Bundled wheel install failed; run install.cmd --with-deps.
) else (
  echo [WARN] Bundled wheels missing; run install.cmd --with-deps.
)
if /i "%~1"=="--with-deps" (
  echo [4/4] Re-checking pins against the package index ...
  "%VENV%\Scripts\python.exe" -m pip install -r "%ROOT%requirements.lock"
  if errorlevel 1 echo [WARN] Index install failed; bundled wheels kept.
)

call "%ROOT%scripts\doctor_clean.cmd"

echo [NEXT] Select the external data root (one per installation):
echo        wizard.cmd --data-root ^<absolute path^>
echo        default suggestion: %%LOCALAPPDATA%%\AgentHub\data\v0.4.0-preview
echo.
echo [DONE] AgentHub installed at %ROOT%
echo [NEXT] wizard.cmd, then start.cmd
exit /b 0
