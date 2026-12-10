# v0.5 usability and durable task workflow

This is the original execution plan; actual results are in [V05_DELIVERY_STATUS.md](V05_DELIVERY_STATUS.md). Pending real human actions remain explicit there.

Base: `67f6fe11315812b96a676fc81032583ec70ae683`. Work only on the v0.5 branch; final8 files and raw evidence remain unchanged.

## Design and decisions

Separate three lifetimes: the installed task ledger, a resumable acceptance session, and destructive recovery tests. A poll deadline ends observation, never authorization. Product approval expiry, task content binding and restore revocation remain authoritative. An approval recorded in another data root cannot be imported.

The selected approach checkpoints the existing installation and task, stops the service on pause, and resumes the same installation after verifying the ZIP, installed identity and epochs. Destructive restore runs against a stopped disposable copy. Extending the old polling deadline only postpones the bug; removing restore revocation would weaken authorization, so neither is used.

Product views show observed authorization availability and recovery guidance; the execution backend still revalidates. Installer and wizard fixes address reproducible cancellation, dependency-resume and read-only preflight defects. Gemini owns production Provider integration; this branch does not enable or claim real Provider execution.

## Implementation and validation

- [ ] Re-run the unchanged baseline with Python 3.12 and offline vendored dependencies; retain raw logs.
- [ ] Add failing regressions for session timeout, resume identity, invalid epochs and isolated recovery; implement session checkpoints and exclusive runner locking.
- [ ] Verify pending tasks survive pause/restart; no approval injection, no copied approval across roots, no timeout-triggered restore of live data.
- [ ] Add product lifecycle status and CLI context regressions, retaining existing TTY and backend guards.
- [ ] Fix first-install cancellation, safe preflight and dependency restart, with red/green evidence.
- [ ] Run the full Python and all specialist suites; compare the existing 487 passes and five known skips without new skips.
- [ ] Document installation, everyday task flow, backup/restore reapproval and exact continuation procedure.
- [ ] Freeze one candidate after code/tests; verify inventory/SHA-256 and independently install it.
- [ ] Prepare a real TTY approval session for that exact candidate with a double-click launcher, retaining NOT_RUN until observed.
- [ ] Review staged content, commit and deliver only the independent v0.5 branch. License unresolved means publishable=false.

## Acceptance boundaries

Synthetic Worker E2E exercises the business contract; it is never real Provider evidence. No unattended approval, credential inspection, account-eligibility bypass or authorization epoch restoration is allowed. Pending human steps and external Provider blocks remain explicit in the report. Installation reproducibility means versioned sources, offline dependencies and a verified candidate; byte-identical ZIP reproduction is not promised by timestamp-bearing manifests.
