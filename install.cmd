@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%" neq "\" set "ROOT=%ROOT%\"
REM G06 clean install: official Python venv, provenance, no copied developer venv.
call "%ROOT%scripts\install_clean.cmd" %*
exit /b %ERRORLEVEL%
