@echo off
rem Stops only the panel/bridges recorded under this workspace's var\ folder.
cd /d %~dp0..
python -m agenthub_browser_workspace stop
pause
