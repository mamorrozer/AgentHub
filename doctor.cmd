@echo off
setlocal
set "ROOT=%~dp0"
REM %~dp0 already ends with a backslash
REM G06 clean doctor = venv provenance + dependency + first-run checks + shipped doctor.
call "%ROOT%scripts\doctor_clean.cmd" %*
exit /b %ERRORLEVEL%
