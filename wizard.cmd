@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%" neq "\" set "ROOT=%ROOT%\"
call "%ROOT%scripts\wizard.cmd" %*
exit /b %ERRORLEVEL%
