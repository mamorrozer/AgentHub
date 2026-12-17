# Contributing to AgentHub

Use Windows with CPython 3.12 x64 and Node.js 22. Install the pinned Browser MCP dependency for builds and browser checks.

```powershell
npm ci --prefix tools/browser --ignore-scripts --no-audit --no-fund
$env:AGENTHUB_PLAYWRIGHT = Join-Path $PWD "tools/browser/node_modules/playwright-core"
node --test tests/panel_browser.test.cjs
```

Build and check one local candidate. Choose fresh staging and acceptance directories outside the repository.

```powershell
python scripts/build_release.py --stage ..\agenthub-stage --zip ..\agenthub-preview-candidate.zip --version 0.6.1-preview-candidate --build-id dev-preview --channel preview --edition candidate
python scripts/accept_candidate.py ..\agenthub-preview-candidate.zip --work ..\agenthub-acceptance --full-tests
```

For a change to data access, approvals or execution, include the observed result from an isolated fixture. Document any checks that need a real user, account or device. Keep local runtime files, secrets and raw user logs out of commits.

## Licence and third-party material

AgentHub is released under the **MIT License** (`LICENSE`). By opening a pull request you agree
that your contribution is licensed under the same terms and that you have the right to submit
it. Keep the existing copyright notice in `LICENSE`.

MIT covers this project's own code. It is not a clearance of third-party material:

- If you add a dependency, vendored file, generated bundle or asset, record it in
  `docs/THIRD_PARTY_NOTICES.md` with its version, upstream licence and where its licence text lives.
- Do not copy code, images, fonts or screenshots from another project unless its licence allows
  redistribution and the notice is kept. When in doubt, leave it out.
- Do not describe the MIT licence as proof that all third-party ownership or redistribution
  terms have been reviewed.

## Documentation assets

`docs/assets` holds three images: a vector layout mockup (`agenthub-console-preview.svg`) and two
historical JPG captures from the v0.4.2-preview period. If you add or replace a screenshot, take
it from a build you actually ran, update the caption to say which version it shows, remove
personal paths and account names, and note the change in `docs/THIRD_PARTY_NOTICES.md`. Do not present
an old capture as the current UI.

An official distribution additionally requires a clean-machine install, first-run wizard,
`runtime_doctor`, Panel, MCP and regression checks from the same ZIP, as listed in
`docs/releases/GITHUB_RELEASE_CHECKLIST.md`. A passing local build is not a release.
