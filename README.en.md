# AgentHub v0.1.0-preview

AgentHub is an early personal preview of a local-first workspace with a Panel, projects, MCP / CLI, and deterministic Local tasks. This candidate is for personal local use; it is not a stable or public release.

This GitHub candidate removes historical account snapshots and run identifiers. The main business-flow evidence comes from the earlier J05 package.

## Get started

Use Windows with official CPython 3.12 or 3.13. The independent installation was checked with Python 3.12.10. Extract the archive and run:

```bat
install.cmd
wizard.cmd --client local --mode offline
doctor.cmd
start.cmd
```

Open `http://127.0.0.1:8765`, create a project, and use a supported deterministic Local task. A `requirements` task and its artifact verification were exercised. Local does not promise arbitrary code generation; unsupported steps can be rejected by the capability check. See [QUICKSTART.md](QUICKSTART.md).

The default installation is offline. The basic Panel and verified Local path need no online model account. `doctor.cmd` reports missing optional dependencies; see [dependency strategy](docs/DEPENDENCY_STRATEGY.md).

## Scope and limitations

- The local Panel provides projects, task status and artifact preview. The advanced DAG is collapsed by default.
- The MCP Controller exposes 18 tools. The distribution version is `0.1.0-preview`; the compatibility `serverInfo.version` remains `1.4.2`.
- Online Workers are disabled by default and online budgets are zero. Explicit authorization does not establish that an online path has been validated. Token-Saver is experimental.
- Local runs with the current user's permissions and is not an OS sandbox. Use trusted projects.
- F05 remains BLOCKED: 14 categories blocked and 17 historical suites unverified. See the [acceptance report](docs/J05_FINAL_ACCEPTANCE_REPORT.md), [limitations](docs/KNOWN_LIMITATIONS.md), and [capability matrix](docs/AGENT_CAPABILITY_MATRIX.md).

## Rights

No project license has been selected. Confirm ownership and redistribution conditions for the project and third-party material before public release. `client_integration/vendor/task27_src` is excluded; external Workers depending on it are not guaranteed to work. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
