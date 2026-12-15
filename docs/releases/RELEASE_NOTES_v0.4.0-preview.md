# AgentHub v0.4.0-preview

AgentHub v0.4.0-preview brings the unified local workbench, project management, task center, MCP entry points, Local execution, project memory, independent browser workspace, and software testing tools into one installable package.

## Fixed

- Fixes Issue #1 by resolving and registering project identities consistently across MCP, the panel, and CLI. The issue remains open for the reporter to verify.
- Adds X04 filesystem protections and makes the online Worker launch boundary fail closed in this preview. Online Worker budgets remain zero.
- Aligns the installer, runtime, MCP, panel, and package version identity on `0.4.0-preview`.

## Known limits

- The X03.1 per-project identity lock was not merged. Registry writes use a cross-process file lock, but concurrent first-time registration of the same external project can still race; avoid parallel first initialization until that follow-up lands.
- Real VM operation and live online browser sessions were not validated.
