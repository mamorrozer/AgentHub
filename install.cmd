@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "BASEPY="
set "CHECKONLY=0"
set "PYPATH="

:scan
if "%~1"=="" goto scanned
if /i "%~1"=="--help" goto usage
if /i "%~1"=="-h" goto usage
if /i "%~1"=="/?" goto usage
if /i "%~1"=="--check" (
  set "CHECKONLY=1"
  shift
  goto scan
)
if /i "%~1"=="--python" (
  if not "%~2"=="" set "PYPATH=%~2"
  shift
  shift
  goto scan
)
shift
goto scan
:scanned

rem ---- locate an official interpreter before any install work --------------
if defined AGENTHUB_PYTHON set "BASEPY=%AGENTHUB_PYTHON%"
if defined PYPATH set "BASEPY=%PYPATH%"
if not defined BASEPY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "BASEPY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined BASEPY for /f "delims=" %%i in ('py -3.12 -c "import sys;print(sys.executable)" 2^>nul') do if not defined BASEPY set "BASEPY=%%i"
if not defined BASEPY for /f "delims=" %%i in ('where python 2^>nul') do if not defined BASEPY set "BASEPY=%%i"
if not defined BASEPY (
  echo [STOP] E_PYTHON_MISSING  No official Python found.
  echo [FIX ] Install CPython 3.12.x from python.org with "Add python.exe to PATH",
  echo         or run: install.cmd --python "C:\Path\To\python.exe"
  exit /b 1
)
if not exist "%BASEPY%" (
  echo [STOP] E_PYTHON_MISSING  Interpreter not found: %BASEPY%
  echo [FIX ] Check the path you passed to --python, or install CPython 3.12.x.
  exit /b 1
)
set "PYTHONPATH=%ROOT%;%ROOT%src"

if "%CHECKONLY%"=="1" (
  "%BASEPY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" preflight --python "%BASEPY%"
  exit /b %ERRORLEVEL%
)

echo AgentHub install (AF04)  root=%ROOT%
echo base interpreter: %BASEPY%
if defined PYPATH (
  rem --python was given: pass only the interpreter (its path may contain spaces).
  "%BASEPY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" install --python "%PYPATH%"
) else (
  "%BASEPY%" -B -X utf8 -m agenthub_onboarding --root "%ROOT:~0,-1%" install %*
)
set "RC=!ERRORLEVEL!"
if not "!RC!"=="0" (
  echo.
  echo [STOP] install returned !RC!.
  echo [HINT] After fixing the reason above: install.cmd --resume
  echo [HINT] Redacted bundle: diagnose.cmd --copy
)
exit /b !RC!

:usage
echo AgentHub install.cmd  (v0.4.2 AF04 bounded installer)
echo.
echo   install.cmd                    Offline install from bundled wheels (bounded, resumable).
echo   install.cmd --check            Read-only preflight: interpreter, paths, port, deps.
echo   install.cmd --check --python "C:\Path\python.exe"   Preflight a specific interpreter.
echo   install.cmd --resume           Continue after a failure (completed steps are skipped).
echo   install.cmd --fresh            Ignore the checkpoint and rebuild .venv from scratch.
echo   install.cmd --timeout 300      Per-step timeout in seconds (pip gets at least 600).
echo   install.cmd --with-deps        Also resolve pins from a package index (network required).
echo   install.cmd --python "C:\Path\python.exe"          Install with a specific interpreter.
echo   install.cmd --allow-unverified-python  Explicitly try 3.13 (UNVERIFIED, not supported).
echo   install.cmd --help             This text; it never creates .venv or writes anything.
echo.
echo Support matrix: CPython 3.12 = VERIFIED. 3.13 = UNVERIFIED and refused by default.
echo On timeout only the child tree started by this installer is terminated.
exit /b 0
