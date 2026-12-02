# -*- coding: utf-8 -*-
"""F04 · read-only config lint and temporary-copy migration proposal.

The linter never prints secret values and never writes the input file.  Any
migration is previewed on an in-memory/temporary copy and written only to a
new path explicitly provided by the caller.
"""

from .lint import lint_file, lint_document
from .migrate import migrate_document, preview_migration

__all__ = ["lint_file", "lint_document", "migrate_document", "preview_migration"]
