@echo off
setlocal EnableDelayedExpansion
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
cd /d "%ROOT%"

echo [WARNING] This removes ONLY these generated items:
echo   %ROOT%.venv              ^(independent Python environment^)
echo   %ROOT%.venv.previous-*   ^(quarantined old environments^)
echo   %ROOT%scripts\state      ^(panel pid/log^)
echo.
echo KEPT on purpose:
echo   config.json, projects\, demo\, logs\, and every file you created.
echo   If you used AGENTHUB_DATA_DIR or runtime.conf.json, delete that data
echo   folder yourself after moving any project you want to keep.
echo.

set "CONFIRM1="
set /p "CONFIRM1=Step 1/2 - type REMOVE to continue: "
if /i not "!CONFIRM1!"=="REMOVE" (
  echo [ABORT] Nothing was deleted.
  exit /b 0
)

set "CONFIRM2="
set /p "CONFIRM2=Step 2/2 - type YES to confirm: "
if /i not "!CONFIRM2!"=="YES" (
  echo [ABORT] Nothing was deleted.
  exit /b 0
)

if exist "%ROOT%.venv\" (
  rmdir /s /q "%ROOT%.venv"
  if errorlevel 1 (
    echo [WARN] Could not remove .venv completely. Close any running panel first.
  ) else (
    echo [OK] Removed .venv
  )
) else (
  echo [INFO] .venv not present.
)

for /d %%D in ("%ROOT%.venv.previous-*") do (
  rmdir /s /q "%%~fD"
  if errorlevel 1 (
    echo [WARN] Could not remove %%~nxD
  ) else (
    echo [OK] Removed %%~nxD
  )
)

if exist "%ROOT%scripts\state\" (
  rmdir /s /q "%ROOT%scripts\state"
  if errorlevel 1 (
    echo [WARN] Could not remove scripts\state completely.
  ) else (
    echo [OK] Removed scripts\state
  )
) else (
  echo [INFO] scripts\state not present.
)

echo [DONE] Personal-edition uninstall finished. Your projects are untouched.
exit /b 0
