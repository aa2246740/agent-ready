"""unittest -v as a judge protocol (SPEC §7.5): both bracket forms, failures, skips, subtests, crashes, module
mapping. The sample outputs below were captured from Python 3.9.6 and 3.14.7 running the same test file."""

import json
import unittest

from support import PY, RepoTestCase, base_profile, judge

from agent_ready.passlist import parse_output

PY39 = 'test_x (sub.test_b.U) ... ok\ntest_doc (test_a.T)\nDocstring line. ... ok\ntest_err (test_a.T) ... ERROR\ntest_fail (test_a.T) ... FAIL\ntest_ok (test_a.T) ... ok\ntest_print (test_a.T) ... ok\ntest_skip (test_a.T) ... skipped \'why\'\ntest_sub (test_a.T) ... test_subok (test_a.T) ... ok\ntest_xf (test_a.T) ... expected failure\ntest_xpass (test_a.T) ... unexpected success\n\n======================================================================\nERROR: test_err (test_a.T)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 7, in test_err\n    def test_err(self): raise RuntimeError("x")\nRuntimeError: x\n\n======================================================================\nFAIL: test_fail (test_a.T)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 6, in test_fail\n    def test_fail(self): self.assertEqual(1, 2)\nAssertionError: 1 != 2\n\n======================================================================\nFAIL: test_sub (test_a.T) (i=1)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 17, in test_sub\n    self.assertNotEqual(i, 1)\nAssertionError: 1 == 1\n\n----------------------------------------------------------------------\nRan 11 tests in 0.001s\n\nFAILED (failures=2, errors=1, skipped=1, expected failures=1, unexpected successes=1)\nhello from test\n'

PY314 = 'test_x (sub.test_b.U.test_x) ... ok\ntest_doc (test_a.T.test_doc)\nDocstring line. ... ok\ntest_err (test_a.T.test_err) ... ERROR\ntest_fail (test_a.T.test_fail) ... FAIL\ntest_ok (test_a.T.test_ok) ... ok\ntest_print (test_a.T.test_print) ... ok\ntest_skip (test_a.T.test_skip) ... skipped \'why\'\ntest_sub (test_a.T.test_sub) ... \n  test_sub (test_a.T.test_sub) (i=1) ... FAIL\ntest_subok (test_a.T.test_subok) ... ok\ntest_xf (test_a.T.test_xf) ... expected failure\ntest_xpass (test_a.T.test_xpass) ... unexpected success\n\n======================================================================\nERROR: test_err (test_a.T.test_err)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 7, in test_err\n    def test_err(self): raise RuntimeError("x")\n                        ^^^^^^^^^^^^^^^^^^^^^^^\nRuntimeError: x\n\n======================================================================\nFAIL: test_fail (test_a.T.test_fail)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 6, in test_fail\n    def test_fail(self): self.assertEqual(1, 2)\n                         ~~~~~~~~~~~~~~~~^^^^^^\nAssertionError: 1 != 2\n\n======================================================================\nFAIL: test_sub (test_a.T.test_sub) (i=1)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 17, in test_sub\n    self.assertNotEqual(i, 1)\n    ~~~~~~~~~~~~~~~~~~~^^^^^^\nAssertionError: 1 == 1\n\n======================================================================\nUNEXPECTED SUCCESS: test_xpass (test_a.T.test_xpass)\n----------------------------------------------------------------------\nRan 11 tests in 0.002s\n\nFAILED (failures=2, errors=1, skipped=1, expected failures=1, unexpected successes=1)\nhello from test\n'

CRASH = "test_x (sub.test_b.U.test_x) ... ok\ntest_doc (test_a.T.test_doc)\nDocstring line. ... ok\ntest_err (test_a.T.test_err) ... ERROR\ntest_fail (test_a.T.test_fail) ... FAIL\ntest_ok (test_a.T.test_ok) ... ok\ntest_print (test_a.T.test_print) ... ok\ntest_skip (test_a.T.test_skip) ... skipped 'why'\ntest_sub (test_a.T.test_sub) ... \n  test_sub (test_a.T.test_sub) (i=1) ... FAIL\ntest_subok (test_a.T.test_subok) ... ok\ntest_xf (test_a.T.test_xf) ... expected failure\ntest_xpass (test_a.T.test_xpass) ... unexpected success\ntest_a (test_crash.C.test_a) ... ok\ntest_b (test_crash.C.test_b) ... "

DOTS = '..EF..sF.xu\n======================================================================\nERROR: test_err (test_a.T.test_err)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 7, in test_err\n    def test_err(self): raise RuntimeError("x")\n                        ^^^^^^^^^^^^^^^^^^^^^^^\nRuntimeError: x\n\n======================================================================\nFAIL: test_fail (test_a.T.test_fail)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 6, in test_fail\n    def test_fail(self): self.assertEqual(1, 2)\n                         ~~~~~~~~~~~~~~~~^^^^^^\nAssertionError: 1 != 2\n\n======================================================================\nFAIL: test_sub (test_a.T.test_sub) (i=1)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File "tests/test_a.py", line 17, in test_sub\n    self.assertNotEqual(i, 1)\n    ~~~~~~~~~~~~~~~~~~~^^^^^^\nAssertionError: 1 == 1\n\n======================================================================\nUNEXPECTED SUCCESS: test_xpass (test_a.T.test_xpass)\n----------------------------------------------------------------------\nRan 11 tests in 0.001s\n\nFAILED (failures=2, errors=1, skipped=1, expected failures=1, unexpected successes=1)\nhello from test\n'

INTERLEAVED = 'test_print (test_a.T.test_print) ... ok\ntest_p (test_flush.F.test_p) ... hello from test\nnoise\nok\n\n----------------------------------------------------------------------\nRan 2 tests in 0.000s\n\nOK\n'

EXPECTED = {
    "passed": ["sub.test_b.U.test_x", "test_a.T.test_doc", "test_a.T.test_ok", "test_a.T.test_print",
               "test_a.T.test_subok"],
    "failed": ["test_a.T.test_fail", "test_a.T.test_sub"],
    "errors": ["test_a.T.test_err"],
    "skipped": ["test_a.T.test_skip"],
    "other": ["test_a.T.test_xf", "test_a.T.test_xpass"],
}


def parsed(text):
    return parse_output(text).as_dict()


class ParseUnittestTest(unittest.TestCase):
    def test_both_bracket_forms_give_the_same_result(self):
        for label, text in (("3.9", PY39), ("3.14", PY314)):
            with self.subTest(python=label):
                result = parsed(text)
                self.assertEqual(result["protocol"], "unittest")
                self.assertEqual(sorted(result["passed"]), EXPECTED["passed"])
                self.assertEqual(sorted(result["failed"]), EXPECTED["failed"])
                self.assertEqual(result["errors"], EXPECTED["errors"])
                self.assertEqual(result["skipped"], EXPECTED["skipped"])
                self.assertEqual(result["other"], EXPECTED["other"])
                self.assertEqual(result["collected"]["count"], 11)
                self.assertEqual(result["conflicting"], [])
                self.assertEqual(result["problems"], [])
                self.assertEqual(result["parse_errors"], [])

    def test_failing_subtest_never_passes(self):
        for text in (PY39, PY314):
            self.assertNotIn("test_a.T.test_sub", parsed(text)["passed"])

    def test_crash_before_ran_line_is_a_parse_failure(self):
        result = parsed(CRASH)
        self.assertEqual(result["protocol"], "unittest")
        self.assertIsNone(result["collected"]["count"])
        self.assertIn("Ran N tests", result["parse_errors"][0]["reason"])
        self.assertNotIn("test_crash.C.test_b", result["passed"])

    def test_missing_summary_after_ran_is_a_parse_failure(self):
        text = PY314.split("\nFAILED (")[0] + "\n"
        self.assertIn("汇总行", parsed(text)["parse_errors"][0]["reason"])

    def test_dots_only_means_names_missing(self):
        result = parsed(DOTS)
        self.assertTrue(result["names_missing"])
        self.assertEqual(result["passed"], [])

    def test_output_of_tests_between_name_and_result(self):
        result = parsed(INTERLEAVED)
        self.assertEqual(sorted(result["passed"]), ["test_a.T.test_print", "test_flush.F.test_p"])
        self.assertEqual(result["problems"], [])

    def test_ok_summary_with_a_failure_title_voids(self):
        text = ("test_a (m.T) ... ok\n\n" + "=" * 70 + "\nFAIL: test_a (m.T)\n" + "-" * 70
                + "\nRan 1 test in 0.001s\n\nOK\n")
        result = parsed(text)
        self.assertEqual(result["passed"], [])
        self.assertTrue(result["problems"], result)

    def test_result_lines_must_match_ran_count(self):
        text = "test_a (m.T) ... ok\n" + "-" * 70 + "\nRan 2 tests in 0.001s\n\nOK\n"
        self.assertIn("和 `Ran 2 tests` 不一致", " ".join(parsed(text)["problems"]))

    def test_unknown_result_word_is_neither_pass_nor_fail(self):
        text = "test_a (m.T) ... maybe\n" + "-" * 70 + "\nRan 1 test in 0.001s\n\nOK\n"
        result = parsed(text)
        self.assertEqual(result["passed"], [])
        self.assertEqual([a["line"] for a in result["ambiguous"]], ["m.T.test_a"])

    def test_pass_lines_protocol_is_unchanged(self):
        text = "COLLECTED 1\nPASS a.py::t\nRan 3 tests in 0.1s\nOK\n"
        self.assertEqual(parsed(text)["protocol"], "pass-lines")


UT_CALC = """import unittest

from app import calc


class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)

    def test_negative(self):
        self.assertEqual(calc.add(-1, -1), -2)
"""

UT_CMD = f"{PY} -m unittest discover -s app/tests -t . -v"
ADD = "app/tests/test_calc.py::TestCalc::test_add"
NEG = "app/tests/test_calc.py::TestCalc::test_negative"


class UnittestJudgeTest(RepoTestCase):
    def setUp(self):
        super().setUp()
        self.write("app/tests/__init__.py", "")
        self.write("app/tests/test_calc.py", UT_CALC)
        self.commit("unittest tests")

    def profile(self, cmd=UT_CMD):
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd=cmd)
        return data

    def receipt(self):
        _, out, _ = self.verify("--json")
        return json.loads(out)[0]

    def test_plain_unittest_gets_a_valid_receipt(self):
        for cmd in (UT_CMD, f"{PY} -m unittest discover -s app/tests -v"):
            with self.subTest(cmd=cmd):
                self.write_profile(self.profile(cmd), commit=True)
                receipt = self.receipt()
                self.assertEqual(receipt["outcome"], "ran", receipt.get("pending"))
                self.assertEqual(receipt["pending"], [])
                self.assertEqual(receipt["result"]["protocol"], "unittest")
                self.assertEqual(sorted(receipt["result"]["passed"]), [ADD, NEG])
                self.assertEqual(self.levels("app")["Q3"], "在用")

    def test_failure_is_failure(self):
        self.write("app/calc.py", "def add(a, b):\n    return a + b if a >= 0 else a - b\n")
        self.write_profile(self.profile(), commit=True)
        receipt = self.receipt()
        self.assertEqual(receipt["outcome"], "failed")
        self.assertEqual(receipt["result"]["passed"], [ADD])
        self.assertIn(NEG, receipt["result"]["failed"])
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_skip_does_not_pass(self):
        self.write("app/tests/test_calc.py",
                   UT_CALC.replace("    def test_negative", "    @unittest.skip('later')\n    def test_negative"))
        self.write_profile(self.profile(), commit=True)
        result = self.receipt()["result"]
        self.assertEqual(result["skipped"], [NEG])
        self.assertNotIn(NEG, result["passed"])

    def test_crash_mid_run_does_not_pass(self):
        self.write("app/tests/test_calc.py",
                   UT_CALC + "\n    def test_zz_crash(self):\n        import os\n        os._exit(0)\n")
        self.write_profile(self.profile(), commit=True)
        receipt = self.receipt()
        self.assertNotEqual(receipt["outcome"], "ran")
        self.assertEqual(receipt["judge_status"], "parse-failed")
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_module_that_matches_two_files_is_pending(self):
        self.write("app/other/test_calc.py", "# same module name\n")
        self.commit("duplicate module name")
        self.write_profile(self.profile(f"{PY} -m unittest discover -s app/tests -v"), commit=True)
        receipt = self.receipt()
        self.assertEqual(receipt["result"]["passed"], [])
        reasons = " ".join(p["reason"] for p in receipt["pending"])
        self.assertIn("unittest 的模块 test_calc 对不上已跟踪的 .py 文件（找到 2 个）", reasons)
        self.assertFalse([f for f in receipt["findings"] if f.get("blacklist")])
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_without_v_is_pending(self):
        self.write_profile(self.profile(f"{PY} -m unittest discover -s app/tests -t ."), commit=True)
        reasons = " ".join(p["reason"] for p in self.receipt()["pending"])
        self.assertIn("需要 -v", reasons)


if __name__ == "__main__":
    unittest.main()
