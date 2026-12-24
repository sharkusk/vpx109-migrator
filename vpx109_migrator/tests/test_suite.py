"""Standard library unittest wrapper around the built-in core & Web UI self-test suites."""

from __future__ import annotations

import unittest

from .test_core import run_self_test
from .test_ui import run_ui_self_test


class MigratorSelfTestCase(unittest.TestCase):
    def test_core_self_test(self) -> None:
        self.assertEqual(run_self_test(), 0)

    def test_ui_self_test(self) -> None:
        self.assertEqual(run_ui_self_test(), 0)


if __name__ == "__main__":
    unittest.main()
