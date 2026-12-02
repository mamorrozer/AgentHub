@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%" neq "\" set "ROOT=%ROOT%\"
REM G06 clean doctor = venv provenance + dependency + first-run checks + shipped doctor.
call "%ROOT%scripts\doctor_clean.cmd" %*
exit /b %ERRORLEVEL%
