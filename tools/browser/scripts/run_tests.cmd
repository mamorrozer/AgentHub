@echo off
setlocal
cd /d "%~dp0.."
node --test --test-concurrency=1 tests\adapter.test.mjs tests\mcp.test.mjs
endlocal
