# Windows native CLI · 2026-12-16

[Issue 2](https://github.com/mamorrozer/AgentHub/issues/2) described intermittent
failure on 2.39.1. Local testing used Windows, Doubao CLI 2.38.2, Kotlin 2.3.0
and JetBrains Runtime 25.0.3. Prior to the change, replaying exit 3 with no
events and exit 2 with invalid_arguments produced identical generic failures.

The new runner drains stdout and stderr on separate threads while sending
stdin. It discards stderr in 64 KiB chunks, parses stdout line by line and
fails closed above 1 MiB per event. Failure metadata includes exit code,
recognized event count, allowlisted subtype and error code. Unknown labels
are replaced with other. A timeout, empty stream, invalid CLI arguments and
a successful CLI without edits have distinct outcomes. A tool request is not
evidence of actual command execution.

The real synthetic meal edit used one native launch with external verification.
The result in kotlin.json passed Kotlin/JVM compilation, eight public checks
and 2420 private combinations. The latter use ten timestamps, eleven nullable
lower and upper bounds and two joined states. A separate Python process resumed
the run without altering attempts.json. No Bash request was observed.
The public reproduction uses independently written fixtures. No claim is made
about causality, long-run failure rates, upstream identity or actual charges.

From this checkout, put src on PYTHONPATH and use Python 3.12. Run
`python -m unittest discover -s tests -p test_lean_cli.py` for local child-process
checks. Run `python scripts/verify_native_meal.py --java JAVA --compiler-cp CP --stdlib JAR`
for the offline reference control. CP is the semicolon-separated JVM classpath
for the Kotlin compiler, stdlib, script runtime, reflect, coroutines and
annotations. Adding --live requests one real DS Flash edit and verifies resume.
