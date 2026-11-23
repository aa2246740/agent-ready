"""Regression tests for the r8 narrow check (Sol, impl_r8_review_sol), impl r9.

Written and run against f075fd8 first, real pytest 9.1.1 output. Since r10 the tool never decides an
interface change from logs: every one of these is pending (the r9 target-error parser was removed).
"""

import json
import shutil
from pathlib import Path

from support import CALC_BUGGY, CALC_FIXED, PY, RepoTestCase, base_profile, judge
from test_adversarial_r8 import REPLAY

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
READER = "app/tests/test_reader.py::test_reader"
WITH_READER = CALC_FIXED + "\n\ndef faster_reader(text):\n    return text\n"


class R9InjectionTest(RepoTestCase):
    def prepare(self, mode, fixtures, sources, before, after, case, setup_cmd=""):
        replay = self.root / "app/tests/replay"
        replay.mkdir(parents=True)
        for name in fixtures:
            shutil.copyfile(FIXTURES / f"{name}.txt", replay / f"{name}.txt")
        (replay / "mode.txt").write_text(mode + "\n", encoding="utf-8")
        self.write("app/tests/replay.py", REPLAY)
        for source, target in sources:
            self.write(target, (FIXTURES / source).read_text(encoding="utf-8"))
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd=f"{PY} app/tests/replay.py", setup_cmd=setup_cmd)
        self.write_profile(data)
        self.write("app/calc.py", before)
        self.commit("before")
        self.write("app/calc.py", after)
        fix = self.commit("fix")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")
        defect = self.record_json("defect", "--task", "T1", "--path", "读入", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", case, "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        _, out, err = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json")
        return json.loads(out) if out.strip() else {"outcome": None, "reason": err}

    def reader(self, prefix_fixture):
        return self.prepare(f"app/calc.py|def faster_reader|absent|{prefix_fixture}|1|reader_pass_rA|reader_pass_rA",
                            (prefix_fixture, "reader_pass_rA"),
                            (("source_test_reader.py.txt", "app/tests/test_reader.py"),),
                            CALC_FIXED, WITH_READER, READER)

    def assertPendingAndNotProven(self, receipt):
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        levels = self.levels("app")
        self.assertNotEqual(levels["Q3"], "被证实")
        self.assertNotEqual(levels["Q4"], "被证实")

    def test_adv_r9_1_printed_import_error_then_runtime_error_rA(self):
        self.assertPendingAndNotProven(self.reader("reader_fallback_rA"))

    def test_adv_r9_1_printed_import_error_then_runtime_error_v(self):
        self.assertPendingAndNotProven(self.reader("reader_fallback_v"))

    def test_adv_r9_1_printed_import_error_then_runtime_error_without_capture(self):
        self.assertPendingAndNotProven(self.reader("reader_fallback_nocap_rA"))

    def test_adv_r9_1_import_error_printed_by_a_passing_setup_is_not_read(self):
        receipt = self.prepare("app/calc.py|a - b|present|negative_fixture_error_rA|1|negative_pass_rA|calc_rA",
                               ("negative_fixture_error_rA", "negative_pass_rA", "calc_rA"),
                               (("source_test_calc.py.txt", "app/tests/test_calc.py"),),
                               CALC_BUGGY, CALC_FIXED, "app/tests/test_calc.py::test_negative",
                               setup_cmd="echo \"ImportError: cannot import name 'faster_reader' (probe)\"")
        self.assertPendingAndNotProven(receipt)

    def test_adv_r9_1_real_fixture_import_failure_with_v_is_pending_with_the_manual_hint(self):
        # The fixture really fails on the missing name (`-v` output). Since r10: pending, marked by hand.
        receipt = self.prepare("app/calc.py|def newer|absent|newer_fixture_import_v|1|newer_pass_rA|newer_pass_rA",
                               ("newer_fixture_import_v", "newer_pass_rA"),
                               (("source_test_newer.py.txt", "app/tests/test_newer.py"),),
                               CALC_FIXED, CALC_FIXED + "\n\ndef newer(x):\n    return x + 1\n",
                               "app/tests/test_newer.py::test_newer")
        # Since r10 the tool never decides an interface change itself: pending, with the manual way forward.
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertIn("工具不自动认定接口变化", receipt["reason"])
        how = " ".join(p.get("how", "") for p in receipt.get("pending") or [])
        for words in ("--not-applicable", "--evidence", "--by", "换一条缺陷样本"):
            self.assertIn(words, how)

    def test_adv_r9_2_plain_exception_names_its_type(self):
        receipt = self.reader("reader_exception_rA")
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertIn("错误类型 Exception", receipt["reason"])
        self.assertNotIn("未知", receipt["reason"])
