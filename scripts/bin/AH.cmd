@echo off
setlocal
set "ROOT=%~dp0..\.."
if not exist "%ROOT%\.venv\Scripts\python.exe" (
  echo AgentHub: run install.cmd first. 1>&2
  exit /b 1
)
"%ROOT%\.venv\Scripts\python.exe" -I -B -X utf8 "%ROOT%\scripts\lean_entry.py" %*
exit /b %errorlevel%
