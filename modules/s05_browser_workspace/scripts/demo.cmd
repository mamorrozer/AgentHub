@echo off
rem Headless self-check against the local synthetic site (no model, no internet).
cd /d %~dp0
python -m agenthub_browser_workspace demo --headless
pause
