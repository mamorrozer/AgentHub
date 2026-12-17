@echo off
setlocal
chcp 65001 >nul
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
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
  echo [ERROR] Python not found; run install.cmd first ^(official Python 3.12^).
  exit /b 1
)
REM --- End portable Python resolution -------------------------------------

REM Test logs and test state MUST run in isolated temp directories (never touch production data_root).
set "LOG_ROOT=%TEMP%\agenthub_test_logs\run_%RANDOM%_%RANDOM%"
set "STATE=%LOG_ROOT%\logs\tests"
if not exist "%STATE%" mkdir "%STATE%"
set "LOG=%STATE%\tests.log"

set "TEST_ROOT=%TEMP%\agenthub_test_root_%RANDOM%_%RANDOM%"
mkdir "%TEST_ROOT%" >nul 2>nul
set "AGENTHUB_DATA_ROOT_MODE=test"
set "AGENTHUB_TEST_DATA_ROOT=%TEST_ROOT%"
set "AGENTHUB_DATA_DIR="
REM A12 Git fixtures need short paths: the installed tree plus in-tree evidence
REM exceeds the Windows MAX_PATH limit and makes git init/add fail with 128.
set "A12_EVIDENCE_ROOT=%TEMP%\agenthub_a12_runs"
mkdir "%A12_EVIDENCE_ROOT%" >nul 2>nul
REM Declare the layer so source-repository-only layout assertions stay in the
REM source suite; the release ZIP intentionally excludes .github/.
set "AGENTHUB_TEST_LAYER=installed"
set "PYTHONPATH=%ROOT%;%ROOT%src"

echo ===== personal core + closure tests ===== > "%LOG%"
echo Command: "%PY%" -B -X utf8 -m unittest discover -s tests -t . -v >> "%LOG%"
echo. >> "%LOG%"
"%PY%" -B -X utf8 -m unittest discover -s tests -t . -v >> "%LOG%" 2>&1
set "RC1=%ERRORLEVEL%"

echo ===== Antigravity native adapter tests ===== >> "%LOG%"
echo Command: "%PY%" -B -X utf8 adapters\antigravity\tests\run_tests.py >> "%LOG%"
echo. >> "%LOG%"
"%PY%" -B -X utf8 adapters\antigravity\tests\run_tests.py >> "%LOG%" 2>&1
set "RC2=%ERRORLEVEL%"

echo ===== AF05 migration and bypass tests ===== >> "%LOG%"
pushd "%ROOT%tools\af05_migration"
set "PYTHONPATH="
"%PY%" -B -X utf8 tests\recovery_tests.py >> "%LOG%" 2>&1
set "RC3=%ERRORLEVEL%"
"%PY%" -B -X utf8 tests\product_integration.py --product "%ROOT:~0,-1%" >> "%LOG%" 2>&1
set "RC4=%ERRORLEVEL%"
"%PY%" -B -X utf8 tests\bypass_tests.py --product "%ROOT:~0,-1%" >> "%LOG%" 2>&1
set "RC5=%ERRORLEVEL%"
popd

rmdir /s /q "%TEST_ROOT%" >nul 2>nul
type "%LOG%" | findstr /C:"Ran " /C:"OK" /C:"FAILED" /C:"ERROR" /C:"Total "
echo [INFO] Full log: %LOG%
echo [INFO] personal=%RC1% antigravity=%RC2% af05_recovery=%RC3% af05_integ=%RC4% af05_bypass=%RC5%
if not "%RC1%"=="0" exit /b %RC1%
if not "%RC2%"=="0" exit /b %RC2%
if not "%RC3%"=="0" exit /b %RC3%
if not "%RC4%"=="0" exit /b %RC4%
exit /b %RC5%
