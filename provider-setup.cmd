@echo off
setlocal
chcp 65001 >nul
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%;%ROOT%src;%ROOT%client_integration\src;%ROOT%antigravity\src"
set "PYEXE=%ROOT%.venv\Scripts\python.exe"
if not exist "%PYEXE%" set "PYEXE=py -3.12"
%PYEXE% -B -X utf8 -m agenthub_workers.provider_cli %*
exit /b %ERRORLEVEL%
