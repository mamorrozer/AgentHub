@echo off
setlocal
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI\"
cd /d "%ROOT%"

set "CLI=%ROOT%tools\browser\node_modules\playwright-core\cli.js"
if not exist "%CLI%" (
  echo [ERROR] Bundled playwright-core is missing from tools\browser\node_modules.
  echo         Re-extract the release ZIP; do not run npm install against a different version.
  exit /b 1
)

where node >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Node.js 22 is required for Browser MCP.
  echo         Install it with: winget install OpenJS.NodeJS.LTS
  echo         Then reopen this terminal and run install-browser.cmd again.
  exit /b 2
)

node -e "const v=process.versions.node.split('.').map(Number); process.exit(v[0]>=20?0:3)"
if errorlevel 1 (
  echo [ERROR] Node.js 20 or newer is required; Node.js 22 LTS is recommended.
  exit /b 3
)

echo [INFO] Playwright Chromium install (playwright-core 1.64.0)
echo [INFO] Download source is controlled by PLAYWRIGHT_DOWNLOAD_HOST if set.
node "%CLI%" install chromium
if errorlevel 1 (
  echo [ERROR] Chromium install failed. Check the network/proxy or set PLAYWRIGHT_DOWNLOAD_HOST.
  exit /b 4
)

node -e "const fs=require('fs'); const p=require('./tools/browser/node_modules/playwright-core').chromium.executablePath(); if(!p||!fs.existsSync(p)){console.error('Chromium executable not found:',p||'(null)');process.exit(5)} console.log('[OK] Chromium:',p)"
if errorlevel 1 (
  echo [ERROR] Chromium is not ready. Run tools\browser\scripts\health.mjs for details.
  exit /b 5
)

echo [OK] Browser dependencies ready. Run start.cmd, then use the Workspace/Browser MCP tools.
exit /b 0
