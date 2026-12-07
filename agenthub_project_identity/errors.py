# -*- coding: utf-8 -*-
"""Stable error codes for project identity and path resolution.

Every failure that crosses an MCP / Panel / CLI boundary carries a machine
readable ``code`` plus a ``detail`` payload, so the caller can disambiguate
without parsing prose.  Nothing here is a security boundary: the codes exist
so that "not found", "ambiguous" and "not registered" never collapse into one
another.
"""
from __future__ import annotations

from typing import Any


class IdentityError(Exception):
    """Base error for the identity layer."""

    default_code = "E_PROJECT_IDENTITY"

    def __init__(self, message: str, code: str | None = None, **detail: Any):
        super().__init__(message)
        self.code = code or self.default_code
        self.detail = detail

    def payload(self) -> dict:
        return {"ok": False, "error": str(self), "code": self.code,
                "detail": self.detail}


class BadQuery(IdentityError):
    default_code = "E_BAD_QUERY"


class MissingArgument(IdentityError):
    """A required argument was absent; keep it distinct from a crash."""

    default_code = "E_MISSING_ARGUMENT"


class NotFound(IdentityError):
    default_code = "E_PROJECT_NOT_FOUND"


class Ambiguous(IdentityError):
    default_code = "E_PROJECT_AMBIGUOUS"


class NotRegistered(IdentityError):
    default_code = "E_PROJECT_NOT_REGISTERED"


class AuthorizationRequired(IdentityError):
    default_code = "E_AUTHORIZATION_REQUIRED"


class PathInvalid(IdentityError):
    default_code = "E_PATH_INVALID"


class ReparseRejected(IdentityError):
    default_code = "E_REPARSE_NOT_ALLOWED"


class DuplicateName(IdentityError):
    default_code = "E_DUPLICATE_NAME"


class RegistryError(IdentityError):
    default_code = "E_REGISTRY_UNAVAILABLE"


class RegistryBusy(RegistryError):
    """A retryable resource conflict: another process holds the registry file.

    Never reported as success and never collapsed into ``E_INIT_FAILED``: the
    caller can retry once the foreign reader/writer releases the file.
    """

    default_code = "E_REGISTRY_BUSY"


class IdentityConflict(RegistryError):
    """Two project ids claim one state root (must be resolved by a person)."""

    default_code = "E_IDENTITY_CONFLICT"


class IdentityBusy(IdentityError):
    """The per-state-root identity lock timed out; retryable, holder reported."""

    default_code = "E_IDENTITY_BUSY"


class InitFailed(IdentityError):
    default_code = "E_INIT_FAILED"


class MigrationError(IdentityError):
    default_code = "E_MIGRATION_NOT_ALLOWED"


__all__ = [
    "IdentityError", "BadQuery", "MissingArgument", "NotFound", "Ambiguous",
    "NotRegistered", "AuthorizationRequired", "PathInvalid", "ReparseRejected",
    "DuplicateName", "RegistryError", "RegistryBusy", "IdentityConflict",
    "IdentityBusy", "InitFailed", "MigrationError",
]
