@echo off
setlocal
set "ROOT=%~dp0"
REM %~dp0 already ends with a backslash
call "%ROOT%scripts\wizard.cmd" %*
exit /b %ERRORLEVEL%
