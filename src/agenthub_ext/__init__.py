"""AgentHub external workers (TASK46).

Independent package for:
* project-level Codex enablement and official CLI/App-Server integration
* WorkBuddy / CodeBuddy official headless, stream-json and ACP integration
* a computer-use plane separated from ordinary code execution
* a unified capability registry served to TASK45
* a small performance harness

Nothing in this package reads credentials, bypasses permission prompts, or
purchases quota.
"""

__version__ = "1.0.0"
SCHEMA_PREFIX = "agenthub.external-workers"
