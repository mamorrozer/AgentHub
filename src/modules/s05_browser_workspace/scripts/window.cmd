@echo off
rem Opens the workspace window on the preferred display, verifies its rectangle,
rem photographs it, then closes it. Writes evidence\ui-window-smoke.json.
cd /d %~dp0..
python scripts\window_smoke.py
pause
