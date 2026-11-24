"""impl r11 (r10 narrow check): a patch conflict must really be one, conclusions are re-derived from the
evidence on every read, and the manual way forward is never replaced. Run against c91f609 first.
"""

import hashlib
import json
import os
import shutil
from pathlib import Path
from unittest import mock

from support import CALC_BUGGY, CALC_FIXED, PY, RepoTestCase, base_profile, judge
from test_normal_use import REPLAY16

from agent_ready import verify
from agent_ready.state import repo_state_dir

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
ADD_NEG = "app/tests/run_checks.py::add_negative"
# Real git 2.54.0 output (REPORT §1).
CONFLICT = "error: patch failed: helper.py:1\nerror: helper.py: patch does not apply\n"
WHITESPACE = "<stdin>:7: trailing whitespace.\n    return a - b   \nerror: 1 line adds whitespace errors.\n"
CORRUPT = "error: corrupt patch at <stdin>:6\n"
MISSING = "error: helper.py: No such file or directory\n"


class R11Base(RepoTestCase):
    def start(self):
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")

    def defect(self, fix, case, at):
        return self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                "--fix", f"commit:{fix}", "--regression", case, "--at", at)

    def inject(self, defect, *extra):
        _, out, err = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json", *extra)
        return json.loads(out) if out.strip() else {"outcome": None, "reason": err}

    def receipt_path(self, receipt):
        return repo_state_dir(self.root) / "receipts" / f"{receipt['id']}.json"

    def rewrite(self, receipt, change):
        path = self.receipt_path(receipt)
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- item 1: a patch conflict must be one

class R11ConflictTest(R11Base):
    def test_adv_r11_1_whitespace_check_in_the_user_config_is_not_a_conflict(self):
        # The reverse patch restores trailing spaces; `apply.whitespace=error` in the user's config must not
        # turn that into a "patch conflict". With isolated config the revert applies and the case is blocked.
        self.write_profile()
        self.write("app/calc.py", "def add(a, b):\n    return a + b if a >= 0 else a - b   \n")
        self.commit("buggy, with trailing spaces")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        self.start()
        defect = self.defect(fix, ADD_NEG, "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        home = self.base / "home"
        home.mkdir()
        (home / ".gitconfig").write_text("[apply]\n\twhitespace = error\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            receipt = self.inject(defect)
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))

    def test_adv_r11_1_other_git_failures_are_pending_with_the_manual_hint(self):
        # The fix's file was deleted later: git says "No such file or directory", not a mismatch.
        self.write_profile()
        self.write("app/helper.py", "LIMIT = 1\n")
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/helper.py", "LIMIT = 2\n")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        (self.root / "app/helper.py").unlink()
        self.commit("drop the helper")
        self.start()
        defect = self.defect(fix, ADD_NEG, "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        receipt = self.inject(defect)
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertIn("不是补丁对不上", receipt["reason"])
        how = " ".join(p.get("how", "") for p in receipt.get("pending") or [])
        for words in ("--not-applicable", "--evidence", "--by", "换一条缺陷样本"):
            self.assertIn(words, how)

    def test_adv_r11_1_classifier_on_real_git_output(self):
        kind = verify.apply_failure_kind
        self.assertEqual(kind(1, CONFLICT), "conflict")
        for code, text in ((128, WHITESPACE), (128, CORRUPT), (1, MISSING), (1, CONFLICT + MISSING), (None, "补丁是空的"),
                           (128, CONFLICT)):
            with self.subTest(text=text, code=code):
                self.assertEqual(kind(code, text), "other")


# ---------------------------------------------------------------- item 2: conclusions re-derived on read

class R11ReReadTest(R11Base):
    def two_samples(self):
        """normal_use 16's repository: the newer sample is pending (interface change), the older one blocks."""
        replay = self.root / "app/tests/replay"
        replay.mkdir(parents=True)
        for name in ("api_fixture_import_rA", "negative_fail_rA", "combo_pass_rA"):
            shutil.copyfile(FIXTURES / f"{name}.txt", replay / f"{name}.txt")
        self.write("app/tests/replay.py", REPLAY16)
        self.write("app/tests/test_calc.py", (FIXTURES / "source_test_calc.py.txt").read_text(encoding="utf-8"))
        self.write("app/tests/test_api_fixture.py",
                   (FIXTURES / "source_test_api_fixture.py.txt").read_text(encoding="utf-8"))
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd=f"{PY} app/tests/replay.py")
        self.write_profile(data)
        self.write("app/calc.py", CALC_BUGGY)
        self.write("app/api.py", "def old_name(x):\n    return x + 1\n")
        self.commit("before both fixes")
        self.write("app/calc.py", CALC_FIXED)
        fix_old = self.commit("fix negative addition")
        self.write("app/api.py", "def newer(x):\n    return x + 1\n")
        fix_new = self.commit("new interface")
        self.start()
        older = self.defect(fix_old, "app/tests/test_calc.py::test_negative", "2026-11-20T11:00:00Z")
        newer = self.defect(fix_new, "app/tests/test_api_fixture.py::test_api_newer", "2026-11-20T12:00:00Z")
        self.verify(expect=0)
        return older, newer

    def q4(self):
        return self.status_report()["app"]["questions"]["Q4"]

    def test_adv_r11_2_forged_tool_not_applicable_is_void(self):
        older, newer = self.two_samples()
        pending = self.inject(newer)
        self.assertEqual(pending["outcome"], "pending")

        def forge(data):
            data.update({"outcome": "not-applicable", "na_kind": "tool", "na_evidence": data["prefix"]["run"]})
            data["construction"].update({"outcome": "not-applicable", "evidence_log": data["prefix"]["run"]})
            data["pending"] = []
        self.rewrite(pending, forge)
        self.assertEqual(self.inject(older)["outcome"], "blocked")
        q4 = self.q4()
        self.assertNotEqual(q4["level"], "被证实")
        self.assertIn(newer["id"], " ".join(q4["notes"]))

    def test_adv_r11_2_forged_apply_log_is_re_classified(self):
        older, newer = self.two_samples()
        pending = self.inject(newer)
        log = Path(pending["prefix"]["run"]["log"]).with_name(f"{pending['id']}-prefix.apply.log")
        command = ["-c", "apply.whitespace=nowarn", "apply", "--binary", "--whitespace=nowarn", "-R", "-"]
        data = json.dumps({"command": command, "exit_code": 128, "stderr": WHITESPACE}).encode() + b"\n"
        log.write_bytes(data)
        forged = {"log": str(log), "log_sha256": hashlib.sha256(data).hexdigest()}

        def forge(receipt):
            receipt.update({"outcome": "not-applicable", "na_kind": "tool", "na_evidence": forged, "pending": []})
            receipt["construction"].update({"outcome": "not-applicable", "evidence_log": forged})
        self.rewrite(pending, forge)
        self.assertEqual(self.inject(older)["outcome"], "blocked")
        self.assertNotEqual(self.q4()["level"], "被证实")

    def test_adv_r11_2_blocked_receipt_with_a_conclusion_field_changed_is_void(self):
        older, newer = self.two_samples()
        notes = self.base / "interface.md"
        notes.write_text("# 依据\n\n## 接口\n\n`app.api.newer` 是新加的接口。\n", encoding="utf-8")
        self.inject(newer, "--not-applicable", "接口签名变了", "--evidence", f"{notes}#接口", "--by", "主人")
        blocked = self.inject(older)
        self.assertEqual(blocked["outcome"], "blocked")
        self.assertEqual(self.q4()["level"], "在用")  # r14: no 被证实 level; the injection shows in its own section
        self.assertEqual(self.injection(), {older["id"]: "blocked", newer["id"]: "not-applicable:manual"})
        original = self.receipt_path(blocked).read_text(encoding="utf-8")
        for label, change in (("construction.outcome", lambda d: d["construction"].update(outcome="not-applicable")),
                              ("na_kind", lambda d: d.update(na_kind="tool"))):
            with self.subTest(label):
                self.rewrite(blocked, change)
                self.assertNotEqual(self.q4()["level"], "被证实")
                self.assertNotEqual(self.injection().get(older["id"]), "blocked")
                self.receipt_path(blocked).write_text(original, encoding="utf-8")


# ---------------------------------------------------------------- item 3: the manual hint stays

class R11HintTest(R11Base):
    def test_adv_r11_3_setup_diagnostic_keeps_the_manual_hint(self):
        setup = f'{PY} -c "print(\'Optional local config not found, using defaults\'); from app.api import newer"'
        data = base_profile()
        data["components"][0]["judge"] = judge(setup_cmd=setup)
        self.write_profile(data)
        self.write("app/api.py", "def old_name(x):\n    return x + 1\n")
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("before")
        self.write("app/api.py", "def newer(x):\n    return x + 1\n")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix with a new interface")
        self.start()
        defect = self.defect(fix, ADD_NEG, "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        receipt = self.inject(defect)
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        how = " ".join(p.get("how", "") for p in receipt.get("pending") or [])
        for words in ("--not-applicable", "--evidence", "--by", "换一条缺陷样本", "环境"):
            self.assertIn(words, how)
