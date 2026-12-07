# Contributing to AgentHub

Use Windows with CPython 3.12 x64 and Node.js 22. Install the pinned Browser MCP dependency for builds and browser checks.

```powershell
npm ci --prefix tools/browser --ignore-scripts --no-audit --no-fund
$env:AGENTHUB_PLAYWRIGHT = Join-Path $PWD "tools/browser/node_modules/playwright-core"
node --test tests/panel_browser.test.cjs
```

Build and check one local candidate. Choose fresh staging and acceptance directories outside the repository.

```powershell
python scripts/build_release.py --stage ..\agenthub-stage --zip ..\agenthub-preview-candidate.zip --version 0.4.2-preview-candidate --build-id dev-preview --channel preview --edition candidate
python scripts/accept_candidate.py ..\agenthub-preview-candidate.zip --work ..\agenthub-acceptance --full-tests
```

For a change to data access, approvals or execution, include the observed result from an isolated fixture. Document any checks that need a real user, account or device. Keep local runtime files, secrets and raw user logs out of commits. A maintainer must resolve the project license before an official distribution.
