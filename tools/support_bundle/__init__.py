# -*- coding: utf-8 -*-
"""F01 · 脱敏诊断支持包。

Collects facts *about* an installation, never its content: no prompt body,
no credential, no account, no real session id, no project source.  Everything
goes through one redactor before it can enter the zip.
"""

from .bundle import build_bundle, preview_manifest
from .collect import collect as collect_facts
from .redact import redact_text

__all__ = ["build_bundle", "preview_manifest", "collect_facts", "redact_text"]
