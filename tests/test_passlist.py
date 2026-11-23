"""Pass-list parsing against real pytest output (tests/fixtures/pytest) and the PASS line protocol."""

import unittest
from pathlib import Path

import support  # noqa: F401  (puts the checkout on sys.path)

from agent_ready.passlist import function_of, parse_output, split_nodeid

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
SAMPLE = "tests/test_sample.py::"
PASSED = sorted(SAMPLE + name for name in ("test_ok", "test_param[a b]", "test_param[x::y]", "test_param[plain]",
                                           "TestGroup::test_inner", "test_prints"))
FAILED = sorted([SAMPLE + "test_fail", SAMPLE + "test_param[p - q]"])


def fixture(name):
    return parse_output((FIXTURES / f"{name}.txt").read_text(encoding="utf-8")).as_dict()


class RealPytestTest(unittest.TestCase):
    def test_all_report_styles_give_the_same_lists(self):
        for name in ("q_rA", "rA", "v", "v_rA_color"):
            with self.subTest(name):
                result = fixture(name)
                self.assertEqual(result["protocol"], "pytest")
                self.assertEqual(sorted(result["passed"]), PASSED)
                self.assertEqual(sorted(result["failed"]), FAILED)
                self.assertEqual(result["skipped_count"], 1)
                self.assertEqual(result["conflicting"], [])
                self.assertEqual(result["problems"], [])
                self.assertEqual(result["collected"]["count"], 10)

    def test_captured_output_never_counts(self):
        for name in ("q_rA", "rA", "v_rA_color"):
            result = fixture(name)
            self.assertNotIn(SAMPLE + "injected", result["passed"])
            self.assertNotIn(SAMPLE + "also_injected", result["passed"])

    def test_params_with_space_colons_and_dash(self):
        result = fixture("q_rA")
        self.assertIn(SAMPLE + "test_param[a b]", result["passed"])
        self.assertIn(SAMPLE + "test_param[x::y]", result["passed"])
        # The failure message after " - " must not cut the node ID.
        self.assertIn(SAMPLE + "test_param[p - q]", result["failed"])
        self.assertEqual(result["failed"][SAMPLE + "test_param[p - q]"]["kind"], "assertion")

    def test_skip_and_xfail_are_not_passes(self):
        result = fixture("v")
        self.assertIn(SAMPLE + "TestGroup::test_skipped", result["skipped"])
        self.assertIn(SAMPLE + "TestGroup::test_known", result["other"])
        self.assertNotIn(SAMPLE + "TestGroup::test_known", result["passed"])

    def test_verbose_names_are_the_collection(self):
        result = fixture("v")
        self.assertEqual(len(result["collected"]["names"]), 10)

    def test_quiet_without_rA_cannot_prove_passes(self):
        # Since impl r4: plain -q has no pass names; that is "names missing" (pending), not a contradiction.
        result = fixture("q")
        self.assertEqual(result["passed"], [])
        self.assertTrue(result["names_missing"])
        self.assertEqual(result["problems"], [])

    def test_deselected_run(self):
        result = fixture("q_rA_deselect")
        self.assertEqual(sorted(result["passed"]), [SAMPLE + "TestGroup::test_inner", SAMPLE + "test_ok"])
        self.assertEqual(result["deselected_count"], 8)
        self.assertEqual(result["problems"], [])

    def test_single_node_run(self):
        result = fixture("q_rA_node")
        self.assertEqual(list(result["failed"]), [SAMPLE + "test_param[p - q]"])
        self.assertEqual(result["passed"], [])

    def test_split_nodeid(self):
        self.assertEqual(split_nodeid("a.py::T::t[p - q] - assert x"), ("a.py::T::t[p - q]", " - assert x"))
        self.assertEqual(split_nodeid("a.py::t[x::y] PASSED   [ 40%]")[0], "a.py::t[x::y]")
        self.assertEqual(split_nodeid("tests/test_b.py - ImportError: x")[0], "tests/test_b.py")
        self.assertEqual(function_of("a.py::T::t[p - q]"), "t")


class LineProtocolTest(unittest.TestCase):
    def test_line_protocol(self):
        result = parse_output("build ok\nCOLLECTED 3\nPASS boot_menu\nFAIL save_recipe\nSKIP flash\n").as_dict()
        self.assertEqual(result["protocol"], "pass-lines")
        self.assertEqual(result["passed"], ["boot_menu"])
        self.assertEqual(result["failed"]["save_recipe"]["kind"], "assertion")
        self.assertEqual(result["skipped"], ["flash"])
        self.assertEqual(result["collected"]["count"], 3)
        self.assertEqual(result["problems"], [])

    def test_collected_count_mismatch_is_a_problem(self):
        result = parse_output("COLLECTED 1\nPASS a\nPASS b\n").as_dict()
        self.assertTrue(result["problems"])

    def test_no_collection_declaration(self):
        result = parse_output("PASS a\n").as_dict()
        self.assertIsNone(result["collected"]["count"])

    def test_unrecognised_output(self):
        self.assertEqual(parse_output("all good\n3 tests ok\n").protocol, "unknown")

    def test_exact_lines_only(self):
        result = parse_output("XPASS a\nNO PASS c\nPASS\nPASSING d\n  PASS e\nCOLLECTED 0\n").as_dict()
        self.assertEqual(result["passed"], [])

    def test_ansi_is_stripped(self):
        result = parse_output("\x1b[32mPASS\x1b[0m a\nCOLLECTED 1\n").as_dict()
        self.assertEqual(result["passed"], ["a"])


if __name__ == "__main__":
    unittest.main()
