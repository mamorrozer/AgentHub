@echo off
rem Full acceptance: localhost site, headed browser, profile isolation, dual screen,
rem archive. Produces evidence\acceptance-<stamp>\results.json and report.md.
cd /d %~dp0..
python -m agenthub_browser_workspace acceptance
pause
