"""AgentHub V1.4 project-memory module.

Deterministic project index + durable project memory + minimal context packs +
model-switch handoff + multi-project isolation.  No model calls on the hot path.

Public entry points:
    ProjectMemory.open(root, name=...)
    Registry(store_root).list_projects()
"""
from __future__ import annotations

from .api import ProjectMemory
from .registry import Registry
from . import config, context, handoff, search, tokens, model, edit

VERSION = "1.4.0-memory"

__all__ = [
    "ProjectMemory",
    "Registry",
    "VERSION",
    "config",
    "context",
    "handoff",
    "search",
    "tokens",
    "model",
    "edit",
    "open_project",
]


def open_project(root, name: str | None = None, store_root=None, goal: str | None = None) -> ProjectMemory:
    return ProjectMemory.open(root, name=name, store_root=store_root, goal=goal)
