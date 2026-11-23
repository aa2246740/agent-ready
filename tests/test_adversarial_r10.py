"""impl r10: the tool's only automatic not-applicable is a patch conflict (SPEC §9: v2.0 injection is the
manual flow). Every other pre-fix error is pending with the way forward, however its log reads.

The r9 narrow check's two reproductions (a child pytest error printed into the capture, a multi-line
exception message) and its high hardening item (a failing setup_cmd that printed an ImportError) are here;
the r8 check's two are in test_adversarial_r9.py. Real pytest 9.1.1 output. Run against 87ae7b3 first.
"""

import json
import shutil
from pathlib import Path

from support import CALC_BUGGY, CALC_FIXED, PY, RepoTestCase, base_profile, judge
from test_adversarial_r8 import REPLAY

from agent_ready import passlist, verify

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
DIAG = "app/tests/test_diag.py::test_reader_with_a_rather_long_name_that_fills_the_line"
WITH_READER = CALC_FIXED + "\n\ndef faster_reader(text):\n    return text\n"
SETUP_CHECK = '''import sys

sys.path.insert(0, ".")
import app.calc as calc  # noqa: E402

if not hasattr(calc, "faster_reader"):
    print("ImportError: cannot import name 'faster_reader' (optional reader not built)")
    raise RuntimeError("setup input timed out")
'''


class R10InjectionTest(RepoTestCase):
    def prepare(self, prefix_fixture, setup_cmd="", extra=()):
        replay = self.root / "app/tests/replay"
        replay.mkdir(parents=True)
        for name in (prefix_fixture, "diag_pass_rA"):
            shutil.copyfile(FIXTURES / f"{name}.txt", replay / f"{name}.txt")
        (replay / "mode.txt").write_text(f"app/calc.py|def faster_reader|absent|{prefix_fixture}|1|diag_pass_rA|diag_pass_rA\n",
                                         encoding="utf-8")
        self.write("app/tests/replay.py", REPLAY)
        self.write("app/tests/test_diag.py", (FIXTURES / "source_test_diag.py.txt").read_text(encoding="utf-8"))
        for path, content in extra:
            self.write(path, content)
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd=f"{PY} app/tests/replay.py", setup_cmd=setup_cmd)
        self.write_profile(data)
        self.write("app/calc.py", CALC_FIXED)
        self.commit("before")
        self.write("app/calc.py", WITH_READER)
        fix = self.commit("fix")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")
        defect = self.record_json("defect", "--task", "T1", "--path", "读入", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", DIAG, "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        _, out, err = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json")
        return json.loads(out) if out.strip() else {"outcome": None, "reason": err}

    def assertManualPending(self, receipt):
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertIn("工具不自动认定接口变化", receipt["reason"])
        how = " ".join(p.get("how", "") for p in receipt.get("pending") or [])
        for words in ("verify --inject", "--not-applicable", "--evidence", "--by", "换一条缺陷样本"):
            self.assertIn(words, how)
        levels = self.levels("app")
        self.assertNotEqual(levels["Q3"], "被证实")
        self.assertNotEqual(levels["Q4"], "被证实")

    def test_adv_r10_1_child_pytest_error_in_the_capture_rA(self):
        receipt = self.prepare("diag_child_rA")
        self.assertManualPending(receipt)
        self.assertIn("错误类型 未取到", receipt["reason"])  # the summary line carries only the node id

    def test_adv_r10_1_child_pytest_error_in_the_capture_v(self):
        self.assertManualPending(self.prepare("diag_child_v"))

    def test_adv_r10_1_multi_line_exception_message(self):
        self.assertManualPending(self.prepare("diag_multiline_rA"))

    def test_adv_r10_1_failing_setup_that_printed_an_import_error(self):
        receipt = self.prepare("diag_child_rA", setup_cmd=f"{PY} app/tests/setup_check.py",
                               extra=(("app/tests/setup_check.py", SETUP_CHECK),))
        self.assertManualPending(receipt)
        self.assertIn("setup_cmd 阶段", receipt["reason"])


class R10PatchConflictTest(RepoTestCase):
    def test_adv_r10_1_patch_conflict_is_still_the_tool_not_applicable(self):
        # normal use must pass: the one deterministic case stays automatic
        self.write_profile()
        self.write("app/helper.py", "LIMIT = 1\n")
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/helper.py", "LIMIT = 2\n")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        self.write("app/helper.py", "LIMIT = 3  # rewritten later\n")
        self.commit("rewrite")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")
        defect = self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", "app/tests/run_checks.py::add_negative",
                                  "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        _, out, _ = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json")
        receipt = json.loads(out)
        self.assertEqual((receipt["outcome"], receipt["na_kind"]), ("not-applicable", "tool"))
        self.assertIn("补丁冲突", receipt["reason"])


class R10RemovedParserTest(RepoTestCase):
    def test_adv_r10_2_import_error_parsing_is_gone(self):
        self.assertFalse(hasattr(passlist, "target_error"))
        self.assertFalse(hasattr(verify, "_interface_error"))
        self.assertFalse(hasattr(verify, "_CANNOT_IMPORT"))
