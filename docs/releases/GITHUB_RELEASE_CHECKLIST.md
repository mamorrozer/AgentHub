# Public release gate — v0.6.1-preview (MIT)

Current candidate: build `see VERSION.json in the tested archive`, channel `preview`, product version
`0.6.1-preview-candidate`. Licence: MIT declared in the root `LICENSE`; the release guard reads
it as `LICENSE_OK`. **No official GitHub Release of this candidate has been created.** This file
describes the checks that must pass before one is created; it is not evidence that a release has
happened.

Publishable: **NO** until every item below has been executed against the same ZIP on a clean
machine and the raw evidence is kept. Historical R15 regression to check: first-run initialization failed
with `DATA_ROOT_INITIALIZATION_FAILED` / `E_VERSION_UNKNOWN` (see
[KNOWN_LIMITATIONS](../KNOWN_LIMITATIONS.md)); leave the affected item unchecked until fixed.

## 0. Preconditions

- [ ] Work tree clean; `git diff --check` passes; the exact commit to be released is recorded.
- [ ] `LICENSE` is still the MIT text and the copyright line is confirmed by the owner.
- [ ] `THIRD_PARTY_NOTICES.md` lists every bundled component (three offline wheels and
      `playwright-core` 1.64.0) and keeps their licence and notice files.
- [ ] The notices state, in their own words, that MIT does not verify third-party ownership or
      redistribution terms. Do not "fix" that sentence into a clearance claim.
- [ ] No screenshot or document claims a version, test result or release state that the current
      build cannot show.

## 1. Build and verify the ZIP

- [ ] Build into new, empty stage and archive paths (the builder refuses to overwrite):
      `python scripts/build_release.py --stage <new-stage> --zip <new>.zip --version 0.6.1-preview-candidate --build-id <id> --channel preview --edition candidate`
- [ ] `python scripts/release_guard.py --mode package --source <new-stage>` reports no blocking
      finding; `LICENSE_OK` (`MIT declared`) and `WHEELS_OK` are present.
- [ ] The archive has exactly one top-level folder; `MANIFEST.json`, `SHA256SUMS` and
      `VERSION.json` are present; every manifest entry matches its recorded SHA-256; every member
      resolves inside that folder.
- [ ] No denied path is present: client binaries, credentials, runtime state, internal reports,
      editor backups or build residue.
- [ ] `Get-FileHash <zip> -Algorithm SHA256` equals the value in `<zip>.sha256`; record both.
- [ ] Extract into a **new** directory and use that copy for every later step. Testing from the
      source tree or a reused installation does not count.

## 2. Fresh install

- [ ] Clean Windows 11 machine or a clean Windows account; official CPython 3.12.10 x64; no
      pre-existing AgentHub data root; no global Node or Python packages from the project.
- [ ] `install.cmd` exits 0 and creates `.venv`.
- [ ] The three bundled wheels install from `wheels\` with the network disabled; no PyPI access.
- [ ] `doctor.cmd --explain` reports no unresolved dependency; record OS build, Python build,
      install log and exit code.

## 3. First-run wizard on a brand-new data root

- [ ] `wizard.cmd --client local --mode offline --data-root <new-empty-directory> --yes` exits 0.
- [ ] `DATA_ROOT_INITIALIZATION_FAILED` / `E_VERSION_UNKNOWN` does not appear. This item is
      a **historical failure** (R15, 2026-12-15): record the raw error and leave it unchecked.
- [ ] `config\data_root.json` and `<data-root>\data_root.meta.json` agree with `VERSION.json`
      (`version`, `build_id`, channel); no epoch or migration file was created by hand.
- [ ] Re-running the wizard on an existing data root does not migrate silently; a missing AF05
      epoch stops with `DATA_ROOT_MIGRATION_REQUIRED`.

## 4. runtime_doctor

- [ ] `runtime_doctor.cmd --json` returns `status: OK` with an empty `issues` list.
- [ ] `source_digest` is unchanged before and after install + wizard + start/stop.
- [ ] The program root stays read-only: nothing is written there except `.venv`.

## 5. Panel

- [ ] `start.cmd` starts the console on `127.0.0.1` and the printed address opens.
- [ ] `/api/l05/health` and `/api/v040/model` return 200 with the documented schema.
- [ ] All eight navigation pages return HTML and load without a console error.
- [ ] The settings page shows the build ID from `VERSION.json`, not a hard-coded version.
- [ ] Approval stays terminal-only: browser write/approval actions under `/api/v040/*` return
      410 `MANUAL_CLI_REQUIRED` and cannot execute a draft.
- [ ] `stop.cmd` stops only this instance (pid, start time, command line, data root and instance
      token all match).

## 6. MCP

- [ ] `mcp_ping.cmd` (Controller MCP over stdio) exits 0 and writes `<data-root>\mcp_ping.json`.
- [ ] Worker MCP starts with `agenthub-mcp.cmd`; `initialize` + `tools/list` includes at least these nine
      documented tools (`ah_status`, `ah_authorize_check`, `ah_review_git_diff`,
      `ah_read_review_report`, `ah_run_local_check`, `ah_dispatch_task`, `ah_parallel_dispatch`,
      `ah_workflow_run`, `ah_task_status`). Record the names actually returned.
- [ ] The ping and tool listing make no model call, need no account and consume no online budget.

## 7. Regression and acceptance

- [ ] `run_tests.cmd` exits 0 on the installed copy; record the command and pass/skip counts.
- [ ] `python scripts/accept_candidate.py <zip> --work <new-directory> --full-tests` reaches its
      terminal state; every `BLOCKED` / `NOT_RUN` item is recorded with its raw reason.
- [ ] F05 historical `overall=BLOCKED` remains recorded as historical; do not convert it to green
      and do not drop the unverified suites from the record.
- [ ] Data-root isolation, backup/recovery and the approval path are observed on this candidate,
      not carried over from an older one.

## 8. Evidence and release decision

- [ ] Keep all raw logs, JSON reports, hashes and the extracted tree manifest under an evidence
      directory outside the installation.
- [ ] Only when every item passes: create the tag, notes and assets from the verified ZIP, then
      repeat the ZIP hash check on the uploaded asset.
- [ ] If any item fails, publish nothing; report the failing item, the build ID and the raw error.
- [ ] A checklist with unchecked or `NOT_RUN` items is not a release approval.

<details><summary>Historical v0.4.0 checklist (not current authorization)</summary>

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

</details>

<details><summary>Historical v0.4.1 / v0.4.2 records (not current authorization)</summary>

- `RELEASE_NOTES_v0.4.1-preview.md` and `RELEASE_NOTES_v0.4.2-preview.md` describe those builds.
- `docs/FINAL_ACCEPTANCE_REPORT_v0.4.2.md` and the AD02/AD04 hardening entries in `CHANGELOG.md`
  record what was observed for the 2026-12-06/07 builds. Their NO-GO items, fixes and "all green"
  statements are historical facts about those builds and must not be rewritten or reused as
  evidence for the current candidate.
- The v0.4.x material is historical; do not present any of it, or its assets, as the current
  release.

</details>
