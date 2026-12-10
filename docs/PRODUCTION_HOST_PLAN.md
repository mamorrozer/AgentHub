# Production Host implementation and verification plan

The user's implementation request authorizes reversible work in an independent
branch. No system deployment or provider invocation is authorized here.

1. Freeze baseline identity; create separate worktree and run the 38-test key
   regression. Record the uninstalled onboarding doctor separately.
2. Write failing native CNG tests, then implement non-exportable key handles,
   production signatures, pinned trust records, role separation and revocation.
3. Write failing Grant/replay tests, then implement strict request/Grant checks
   and transactional replay persistence including concurrent consumption and
   restart uncertainty. Use only synthetic content and disposable native keys.
4. Write failing Windows measurement tests, then implement read-only token/SCM
   and Job capability checks. Missing AppContainer launcher explicitly blocks.
5. Implement lifecycle-shaped fail-closed integration and read-only CLI. Keep
   the preview port unchanged. Test that configuration cannot claim READY and
   no denied call spawns a process or erases replay/audit evidence.
6. Run targeted tests and the repository acceptance runner in disposable roots.
   Review changes independently; preserve command output, exit codes and hashes.
7. Document real primitive results separately from synthetic tests and all
   NOT_RUN production criteria. Commit source, public raw evidence and report;
   do not rebuild R1, modify main, or touch Provider Adapters.

Primary verification commands (Python 3.12.10):

```powershell
& <python312> -B -X utf8 -m unittest tests.test_production_keys tests.test_production_protocol tests.test_production_windows tests.test_production_broker -v
& <python312> -B -X utf8 scripts/run_acceptance_tests.py --work <new-disposable-work> --external-work
& <python312> -B -X utf8 -m agenthub_host doctor
```

Expected production doctor exit is nonzero while any real requirement is absent.
No test success overrides that result.
