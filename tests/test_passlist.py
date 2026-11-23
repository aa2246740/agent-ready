import unittest

import support  # noqa: F401  (puts the checkout on sys.path)

from agent_ready.passlist import parse_output

PYTEST = """\
============================= test session starts ==============================
platform darwin -- Python 3.9.6, pytest-8.4.2
collected 6 items

tests/test_a.py .F.sx                                                    [100%]

==================================== PASSES ====================================
_________________________________ test_prints __________________________________
----------------------------- Captured stdout call -----------------------------
PASS tests/test_a.py::injected_by_output
PASSED tests/test_a.py::also_injected
=================================== FAILURES ===================================
=========================== short test summary info ============================
PASSED tests/test_a.py::test_one
PASSED tests/test_a.py::test_prints
PASSED tests/test_a.py::test_PASSED_in_name
FAILED tests/test_a.py::test_two - assert 1 == 2
FAILED tests/test_a.py::test_PASSED_but_failed - AssertionError: boom
SKIPPED [2] tests/test_a.py:30: needs hardware
XFAIL tests/test_a.py::test_known - bug 12
XPASS tests/test_a.py::test_lucky
ERROR tests/test_b.py - ImportError: no module named x
============= 2 failed, 3 passed, 2 skipped, 1 xfailed, 1 xpassed, 1 error in 0.12s =============
"""


class PassListTest(unittest.TestCase):
    def test_line_protocol(self):
        result = parse_output("build ok\nPASS boot_menu\nFAIL save_recipe\nSKIP flash\nPASS  spaced name\n")
        self.assertEqual(result.protocol, "pass-lines")
        # Exactly one space after the keyword; anything else is not the protocol.
        self.assertEqual(result.passed, ["boot_menu"])
        self.assertNotIn("save_recipe", result.passed)
        self.assertEqual(result.failed["save_recipe"]["kind"], "assertion")
        self.assertEqual(result.skipped, 1)

    def test_pytest_passed_lines_only_from_summary(self):
        result = parse_output(PYTEST)
        self.assertEqual(result.protocol, "pytest")
        self.assertEqual(result.passed, ["tests/test_a.py::test_one", "tests/test_a.py::test_prints",
                                         "tests/test_a.py::test_PASSED_in_name"])
        # Captured output that looks like a pass is not a pass.
        self.assertNotIn("tests/test_a.py::injected_by_output", result.passed)
        self.assertNotIn("tests/test_a.py::also_injected", result.passed)

    def test_skip_xfail_xpass_are_not_passes(self):
        result = parse_output(PYTEST)
        for name in ("tests/test_a.py::test_known", "tests/test_a.py::test_lucky"):
            self.assertNotIn(name, result.passed)
        self.assertEqual(result.skipped, 2)

    def test_substring_traps(self):
        result = parse_output(PYTEST)
        # PASSED inside a failing test name does not make it pass.
        self.assertNotIn("tests/test_a.py::test_PASSED_but_failed", result.passed)
        self.assertEqual(result.failed["tests/test_a.py::test_PASSED_but_failed"]["kind"], "assertion")
        lines = parse_output("XPASS a\nPASSED b\nNO PASS c\nPASS\nPASSING d\n  PASS e\n")
        self.assertEqual(lines.passed, [])

    def test_failure_kinds(self):
        result = parse_output(PYTEST)
        self.assertEqual(result.failed["tests/test_a.py::test_two"]["kind"], "assertion")
        self.assertEqual(result.failed["tests/test_b.py"]["kind"], "error")

    def test_conflicting_reports_do_not_pass(self):
        result = parse_output("PASS a\nFAIL a\nPASS b\n")
        self.assertEqual(result.passed, ["b"])
        self.assertEqual(result.as_dict()["conflicting"], ["a"])

    def test_skip_count_from_groups_without_final_line(self):
        text = "\n".join(line for line in PYTEST.splitlines() if " in 0.12s " not in line)
        self.assertEqual(parse_output(text).skipped, 2)


if __name__ == "__main__":
    unittest.main()
