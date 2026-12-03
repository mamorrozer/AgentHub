@echo off
setlocal
set "ROOT=%~dp0"
if not exist "%ROOT%src\agenthub_install\__init__.py" if exist "%ROOT%..\src\agenthub_install\__init__.py" set "ROOT=%ROOT%.."
if "%ROOT:~-1%" neq "\" set "ROOT=%ROOT%\"
cd /d "%ROOT%"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set "PYTHONPATH=%ROOT%src"
"%PY%" -B -X utf8 -m agenthub_install.cli doctor --root "%ROOT:~0,-1%"
exit /b %ERRORLEVEL%

