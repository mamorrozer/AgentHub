@echo off
rem AF04: resolve the single data root into AGENTHUB_DATA_DIR for a launcher.
rem Never invents a directory: if nothing is declared the variable stays unset.
rem UTF-8 fix: the resolver is forced to UTF-8 and the console code page is
rem 65001 before the temp file is read, otherwise a CJK data root is read back
rem as mojibake and later conflicts with the path stored in config.
setlocal EnableDelayedExpansion
if defined AGENTHUB_DATA_DIR ( endlocal & exit /b 0 )
chcp 65001 >nul 2>nul
set "PYTHONIOENCODING=utf-8"
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set "DR="
rem AD01 fix (BUG-AA02-01): cmd.exe parses a quoted executable inside a
rem for /f command as one file name ("C:\...\python.exe" -B ... is never
rem executed), so the resolver output was always empty.  Capture the
rem resolver's stdout through a per-run temp file instead of for /f.
set "DR_TMP=%TEMP%\agenthub_data_root.%RANDOM%%RANDOM%%RANDOM%.tmp"
if exist "%DR_TMP%" del "%DR_TMP%" >nul 2>nul
"%PY%" -B -X utf8 "%~dp0data_root_cli.py" --print > "%DR_TMP%" 2>nul
if exist "%DR_TMP%" (
  set /p DR=<"%DR_TMP%"
  del "%DR_TMP%" >nul 2>nul
)
endlocal & if not "%DR%"=="" set "AGENTHUB_DATA_DIR=%DR%"
exit /b 0
