@echo off
setlocal
chcp 65001 >nul
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%;%ROOT%src;%ROOT%client_integration\src;%ROOT%antigravity\src"
set "PYEXE=%ROOT%.venv\Scripts\python.exe"
if exist "%PYEXE%" goto use_venv
py -3.12 -B -X utf8 -m agenthub_workers.provider_cli %*
exit /b %ERRORLEVEL%

:use_venv
"%PYEXE%" -B -X utf8 -m agenthub_workers.provider_cli %*
exit /b %ERRORLEVEL%
