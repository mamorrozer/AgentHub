"""AgentHub independent browser workspace (S05).

A management layer in front of the K06 browser adapter: one isolated browser
profile per project/task, a live workspace page, display placement for Windows
dual-screen, task control, on-demand DOM/AX/screenshot retrieval and a unified
archive.

Public surface:
    Config, WorkspaceManager, WorkspaceError
"""

from .config import Config, load_config
from .errors import WorkspaceError, ErrorCode
from .manager import WorkspaceManager

__all__ = ["Config", "load_config", "WorkspaceError", "ErrorCode", "WorkspaceManager"]
__version__ = "0.1.0"
