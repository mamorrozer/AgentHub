@echo off
rem Unit tests only: config, profile isolation, policy mirror, archive manifest, ops feed.
cd /d %~dp0..
python -m unittest discover -s tests -v
pause
