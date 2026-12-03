@echo off
setlocal
cd /d "%~dp0.."
node demo\run_demo.mjs %*
endlocal
