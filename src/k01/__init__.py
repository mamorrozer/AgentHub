"""K01 DeepSeek Worker Adapter (Claude Code CLI transport, DeepSeek model profile).

This package is a plug-in around the frozen AgentHub core in
``v142_rc12_parallel/integration/final_worktree``.  It deliberately does not
copy or modify that core: :mod:`k01.bootstrap` puts the core on ``sys.path``
and everything else is additive.
"""

__all__ = ["__version__"]
__version__ = "1.0.0"
