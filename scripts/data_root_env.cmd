@echo off
rem Resolve the single data root into AGENTHUB_DATA_DIR for a launcher.
rem Never invents a directory: if nothing is declared the variable stays unset.
setlocal EnableDelayedExpansion
if defined AGENTHUB_DATA_DIR ( endlocal & exit /b 0 )
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set "DR="
for /f "usebackq delims=" %%i in (`"%PY%" -B "%~dp0data_root_cli.py" --print 2^>nul`) do set "DR=%%i"
endlocal & if not "%DR%"=="" set "AGENTHUB_DATA_DIR=%DR%"
exit /b 0
