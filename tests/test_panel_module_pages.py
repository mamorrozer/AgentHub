import unittest

from agenthub_integration import panel_modules


class PanelModulePageTests(unittest.TestCase):
    def test_every_registered_page_resolves_to_a_packaged_file(self):
        for name in panel_modules.PAGES:
            with self.subTest(page=name):
                self.assertIsNotNone(panel_modules.page(name))


if __name__ == "__main__":
    unittest.main()
