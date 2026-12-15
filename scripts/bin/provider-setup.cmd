@echo off
setlocal
chcp 65001 >nul
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
set "PYTHONPATH=%ROOT%;%ROOT%src;%ROOT%adapters\client_integration\src;%ROOT%adapters\antigravity\src"
set "PYEXE=%ROOT%.venv\Scripts\python.exe"
if exist "%PYEXE%" goto use_venv
py -3.12 -B -X utf8 -m agenthub_workers.provider_cli %*
exit /b %ERRORLEVEL%

:use_venv
"%PYEXE%" -B -X utf8 -m agenthub_workers.provider_cli %*
exit /b %ERRORLEVEL%
