@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"

REM --- Portable Python resolution -----------------------------------------
REM Order: bundled .venv interpreter -> python on PATH -> 'py -3' launcher.
REM No build-machine absolute path is ever hardcoded here.
set "PY="
if exist "%ROOT%.venv\Scripts\python.exe" (
  set "PY=%ROOT%.venv\Scripts\python.exe"
) else (
  where python >nul 2>nul
  if not errorlevel 1 (
    set "PY=python"
  ) else (
    for /f "delims=" %%i in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%i"
  )
)
if not defined PY (
  echo [ERROR] Python not found; run install.cmd first ^(official Python 3.12/3.13^).
  exit /b 1
)
REM --- End portable Python resolution -------------------------------------

set "STATE=%ROOT%scripts\state"
if not exist "%STATE%" mkdir "%STATE%"
set "LOG=%STATE%\tests.log"

echo ===== personal core tests ===== > "%LOG%"
echo Command: "%PY%" -B -X utf8 -m unittest discover -s tests -v >> "%LOG%"
echo. >> "%LOG%"
"%PY%" -B -X utf8 -m unittest discover -s tests -v >> "%LOG%" 2>&1
set "RC1=%ERRORLEVEL%"
echo ===== Antigravity native adapter tests ===== >> "%LOG%"
echo Command: "%PY%" -B -X utf8 -m unittest discover -s antigravity\tests -v >> "%LOG%"
echo. >> "%LOG%"
"%PY%" -B -X utf8 -m unittest discover -s antigravity\tests -v >> "%LOG%" 2>&1
set "RC2=%ERRORLEVEL%"
type "%LOG%" | findstr /C:"Ran " /C:"OK" /C:"FAILED" /C:"ERROR"
echo [INFO] Full log: %LOG%
echo [INFO] personal exit=%RC1% antigravity exit=%RC2%
if not "%RC1%"=="0" exit /b %RC1%
exit /b %RC2%
