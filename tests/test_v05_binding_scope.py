"""An independent install must not inspect an unrelated ancestor's MCP config."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_runtime import bindings


class BindingScopeTests(unittest.TestCase):
    def test_default_discovery_is_confined_to_this_installation(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            app = parent / 'install'
            app.mkdir()
            local = app / '.mcp.json'
            local.write_text(json.dumps({'mcpServers': {}}))
            (parent / '.mcp.json').write_text('synthetic unrelated config: must not be parsed')
            with patch.dict(os.environ, {'AGENTHUB_MCP_CONFIGS': ''}):
                self.assertEqual(bindings.candidate_configs(app), [local])
                self.assertEqual(bindings.scan(app)['issues'], [])

    def test_external_config_still_requires_explicit_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            app = parent / 'install'
            app.mkdir()
            extra = parent / 'selected.mcp.json'
            extra.write_text(json.dumps({'mcpServers': {}}))
            with patch.dict(os.environ, {'AGENTHUB_MCP_CONFIGS': str(extra)}):
                self.assertEqual(bindings.candidate_configs(app), [extra])
                self.assertEqual(bindings.scan(app)['scanned'], 1)


if __name__ == '__main__':
    unittest.main()
