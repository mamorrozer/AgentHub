import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.l05 import l05_paths


class CorePathTests(unittest.TestCase):
    def test_core_dir_resolves_packaged_src_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src" / "personal").mkdir(parents=True)
            (root / "src" / "personal" / "workbench.py").write_text("", encoding="utf-8")
            with patch.object(l05_paths, "_DEFAULT_CORE", root), \
                    patch.object(l05_paths, "_config", return_value={}), \
                    patch.dict("os.environ", {"L05_CORE_DIR": ""}):
                self.assertEqual(l05_paths.core_dir(), root / "src")

    def test_core_dir_keeps_legacy_top_level_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "personal").mkdir()
            (root / "personal" / "workbench.py").write_text("", encoding="utf-8")
            with patch.object(l05_paths, "_DEFAULT_CORE", root), \
                    patch.object(l05_paths, "_config", return_value={}), \
                    patch.dict("os.environ", {"L05_CORE_DIR": ""}):
                self.assertEqual(l05_paths.core_dir(), root)


if __name__ == "__main__":
    unittest.main()
