# GitHub Release checklist — v0.4.0-preview

## Assets

- `AgentHub_v0.4.0-preview.zip`
- `AgentHub_v0.4.0-preview.zip.sha256`
- `RELEASE_NOTES_v0.4.0-preview.md`

## Before publishing

1. Confirm remote `main` is unchanged and `v0.4.0-preview` does not exist.
2. Verify `MANIFEST.json`, `SHA256SUMS`, the ZIP asset checksum, and ZIP members against the frozen staging tree.
3. Confirm online Worker dispatch remains closed, online budgets are zero, and the X04 file security module is present.
4. Install from the ZIP, run the offline wizard and doctor, verify Local and MCP entry points, then stop the console.
5. Keep Issue #1 open for the reporter's validation.

## Release

- Tag: `v0.4.0-preview`
- Title: `AgentHub v0.4.0-preview`
- Mark as a pre-release.
- Attach the ZIP and its `.sha256` sidecar.
- Use `RELEASE_NOTES_v0.4.0-preview.md` as the release description.
