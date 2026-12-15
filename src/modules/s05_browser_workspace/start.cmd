@echo off
rem S05 workspace launcher: starts the localhost panel and opens the workspace
rem window on the preferred display (secondary first). Nothing else is touched.
cd /d %~dp0
python -m agenthub_browser_workspace start
pause
