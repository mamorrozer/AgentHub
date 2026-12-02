@echo off
setlocal EnableDelayedExpansion
set "ROOT=%~dp0"
if not exist "%ROOT%src\agenthub_install\__init__.py" if exist "%ROOT%..\src\agenthub_install\__init__.py" set "ROOT=%ROOT%.."
cd /d "%ROOT%"
set "ROOT=%CD%\"

REM ==========================================================================
REM G06/J03 clean install: independent official Python venv, no WorkBuddy
REM fallback, no copied developer venv. No admin, no PATH/registry/service changes.
REM   install_clean.cmd [--python <exe>] [--with-deps] [--reuse-venv]
REM                     [--allow-bundled-python]   (simulation only)
REM
REM Interpreter order: --python > AGENTHUB_PYTHON > py -3.13 > py -3.12 > py -3
REM                    > every python.exe on PATH (bundled/sandbox/dev skipped)
REM ==========================================================================

set "PYARG="
set "ALLOW=0"
set "MODE=offline"
set "REUSE=0"
:parse
if "%~1"=="" goto parsed
if /i "%~1"=="--python" (set "PYARG=%~2" & shift & shift & goto parse)
if /i "%~1"=="--allow-bundled-python" (set "ALLOW=1" & shift & goto parse)
if /i "%~1"=="--with-deps" (set "MODE=online" & shift & goto parse)
if /i "%~1"=="--reuse-venv" (set "REUSE=1" & shift & goto parse)
shift
goto parse
:parsed

set "BASE="
set "PREFERRED="

if defined PYARG (
  call :accept "!PYARG!"
  if not defined BASE (
    echo [ERROR] --python is not a usable official interpreter: !PYARG!
    echo         Need official Python 3.12 or 3.13, not WorkBuddy/sandbox/dev.
    exit /b 1
  )
  goto base_selected
)
if defined AGENTHUB_PYTHON (
  call :accept "!AGENTHUB_PYTHON!"
  if not defined BASE (
    echo [ERROR] AGENTHUB_PYTHON is not a usable official interpreter: !AGENTHUB_PYTHON!
    exit /b 1
  )
  goto base_selected
)

where py >nul 2>nul
if not errorlevel 1 (
  for %%s in ("-3.13" "-3.12" "-3") do (
    if not defined PREFERRED (
      for /f "delims=" %%i in ('py %%s -c "import sys;print(sys.executable)" 2^>nul') do (
        if not defined PREFERRED call :accept "%%i"
      )
    )
  )
)
if not defined PREFERRED (
  for /f "delims=" %%i in ('where python 2^>nul') do (
    if not defined PREFERRED call :accept "%%i"
  )
)
if not defined BASE (
  echo [ERROR] No usable official Python 3.12 or 3.13 found.
  echo.
  echo   Fix it with one of these:
  echo   1^) Install Python 3.12 or 3.13 from https://www.python.org/downloads/windows/
  echo      and tick "Add python.exe to PATH", then run install.cmd again.
  echo   2^) Already installed outside PATH:
  echo      install.cmd --python "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  echo   3^) Or point AGENTHUB_PYTHON at python.exe and run install.cmd again.
  exit /b 1
)

:base_selected
echo [1/5] Base Python: %BASE%
"%BASE%" -V

echo %BASE% | findstr /i "workbuddy .workbuddy" >nul
if not errorlevel 1 if "%ALLOW%"=="0" (
  echo [ERROR] Refusing the WorkBuddy-bundled interpreter:
  echo         %BASE%
  echo         Install official Python 3.12/3.13, or pass --allow-bundled-python for simulation only.
  exit /b 4
)

set "VENV=%ROOT%.venv"
set "VPY=%VENV%\Scripts\python.exe"
if "%REUSE%"=="1" if exist "%VPY%" goto venv_ready
if exist "%VENV%\" (
  set "OLD=%VENV%.previous-%RANDOM%%RANDOM%"
  echo [2/5] Quarantining old venv -^> !OLD!
  move "%VENV%" "!OLD!" >nul
)
echo [2/5] Creating clean venv from the local interpreter ...
"%BASE%" -m venv "%VENV%"
if errorlevel 1 (
  echo [ERROR] python -m venv failed. No admin is required; try a local writable disk.
  echo         Check that antivirus did not lock the folder, then run install.cmd again.
  exit /b 2
)

set "WAIT=0"
:wait_python
if exist "%VPY%" goto venv_ready
set /a WAIT+=1
if %WAIT% GEQ 30 (
  echo [ERROR] venv interpreter missing after waiting: %VPY%
  exit /b 2
)
ping -n 1 -w 500 127.0.0.1 >nul 2>&1
goto wait_python
:venv_ready

echo [3/5] Recording provenance and sanitizing pyvenv.cfg ...
set "PYTHONPATH=%ROOT%src"
set "ALLOWFLAG="
if "%ALLOW%"=="1" set "ALLOWFLAG=--allow-bundled-python"
"%ROOT%.venv\Scripts\python.exe" -B -X utf8 "%ROOT%scripts\install_bootstrap.py" --root "%ROOT:~0,-1%" --base "%BASE%" %ALLOWFLAG%
if errorlevel 1 (
  echo [ERROR] install bootstrap failed; venv exists but its provenance is not safe to use.
  echo         Remove .venv and rerun install.cmd with an official Python 3.12/3.13.
  exit /b 3
)

if "%MODE%"=="online" (
  echo [4/5] Installing locked requirements ...
  if not defined AGENTHUB_PIP_INDEX set "AGENTHUB_PIP_INDEX=https://pypi.org/simple"
  "%VPY%" -m pip install --index-url "!AGENTHUB_PIP_INDEX!" -r "%ROOT%requirements.lock"
  if errorlevel 1 echo [WARN] pip install failed; offline panel still runs, engine signature checks need cryptography.
) else (
  echo [4/5] Offline-safe mode: skipped pip. Use --with-deps when engine signatures are needed.
)

echo [5/5] Clean-env doctor ...
call "%ROOT%scripts\doctor_clean.cmd"
set "DOCRC=%ERRORLEVEL%"
echo.
echo [DONE] AgentHub installed at %ROOT%
echo [NEXT] 1^) wizard.cmd   - create config.json ^(client/mode^)
echo [NEXT] 2^) start.cmd    - open http://127.0.0.1:8765
exit /b %DOCRC%

REM --------------------------------------------------------------------------
REM :accept <path>  keep the first usable candidate, prefer 3.12/3.13
REM --------------------------------------------------------------------------
:accept
set "CAND=%~1"
if "%CAND%"=="" goto :eof
echo "%CAND%" | findstr /i /c:"workbuddy" /c:"sandbox_runtime" >nul
if not errorlevel 1 (
  echo [WARN] skipped bundled/sandbox interpreter: %CAND%
  goto :eof
)
echo "%CAND%" | findstr /i /c:"agent_mode\workspace" /c:"\lab\agenthub" /c:"\product\candidate" >nul
if not errorlevel 1 (
  echo [WARN] skipped developer-workspace interpreter: %CAND%
  goto :eof
)
if not exist "%CAND%" goto :eof
"%CAND%" -c "import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 3)" >nul 2>nul
if errorlevel 1 goto :eof

set "CVER="
for %%d in ("%CAND%") do (
  pushd "%%~dpd"
  for /f "delims=" %%v in ('%%~nxd -V 2^>nul') do set "CVER=%%v"
  popd
)
echo !CVER! | findstr /r /c:"3\.12\." /c:"3\.13\." >nul
if not errorlevel 1 (
  if not defined PREFERRED (
    set "BASE=%CAND%"
    set "PREFERRED=1"
  )
  goto :eof
)
if not defined BASE set "BASE=%CAND%"
goto :eof
