@echo off
rem AD05: single source of truth for the displayed version. Reads VERSION.json
rem through scripts\version_string.py so banners cannot drift from the package
rem identity. Prefers the installed venv, falls back to AGENTHUB_PYTHON.
setlocal
set "ROOT=%~dp0.."
set "AHV_PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%AHV_PY%" (
  if defined AGENTHUB_PYTHON set "AHV_PY=%AGENTHUB_PYTHON%"
)
if not exist "%AHV_PY%" (
  echo unknown
  exit /b 0
)
if not exist "%ROOT%\scripts\version_string.py" (
  echo unknown
  exit /b 0
)
for /f "delims=" %%v in ('""%AHV_PY%" -B -X utf8 "%ROOT%\scripts\version_string.py""') do (
  echo %%v
  exit /b 0
)
echo unknown
