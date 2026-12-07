# -*- coding: utf-8 -*-
"""AgentHub unified project identity (v0.4.0 / GitHub Issue #1).

Public entry points:

    from agenthub_identity import resolve, init_project, register, list_projects

``resolve`` returns a record with ``project_id``, ``display_name``,
``state_root`` and ``workspace_root`` no matter whether the caller passed a
short name, an alias, a registered path or a project id.
"""
from __future__ import annotations

from .errors import (Ambiguous, AuthorizationRequired, BadQuery, DuplicateName,
                     IdentityBusy, IdentityConflict, IdentityError, InitFailed,
                     MigrationError, MissingArgument, NotFound, NotRegistered,
                     PathInvalid, RegistryBusy, RegistryError, ReparseRejected)
from .migration import Migrator
from .registry import IDENTITY_SCHEMA, MARKER_NAME, Registry
from .resolver import (Resolver, default_data_root, init_project, list_projects,
                       read_state_identity, register, resolve)

VERSION = "0.4.0-u07"
CONTRACT = "agenthub.project-identity/1"

__all__ = [
    "VERSION", "CONTRACT", "Resolver", "Registry", "Migrator",
    "resolve", "init_project", "register", "list_projects", "default_data_root",
    "read_state_identity", "IDENTITY_SCHEMA", "MARKER_NAME",
    "IdentityError", "BadQuery", "MissingArgument", "NotFound", "Ambiguous",
    "NotRegistered",
    "AuthorizationRequired", "PathInvalid", "ReparseRejected", "DuplicateName",
    "RegistryError", "RegistryBusy", "IdentityConflict", "IdentityBusy",
    "InitFailed", "MigrationError",
]
