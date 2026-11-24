import json
import os
import unittest

from support import CALC_BUGGY, CALC_FIXED, PY, RepoTestCase, base_profile, judge

from agent_ready.verify import is_test_path

ADD_NEG = "app/tests/run_checks.py::add_negative"
ADD_BASIC = "app/tests/run_checks.py::add_basic"


def profile_with_judge(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


class VerifyTest(RepoTestCase):
    def receipts(self):
        _, out, _ = self.verify("--json")
        return json.loads(out)

    def test_full_run_in_detached_copy(self):
        self.write_profile(commit=True)
        head = self.git("rev-parse", "HEAD")
        receipt = self.receipts()[0]
        self.assertEqual(receipt["outcome"], "ran")
        self.assertEqual(receipt["commit"], head)
        self.assertEqual(receipt["component"], "app")
        self.assertEqual(receipt["entry"], f"{PY} app/tests/run_checks.py")
        self.assertEqual(sorted(receipt["result"]["passed"]), [ADD_BASIC, ADD_NEG])
        self.assertEqual(receipt["evidence"], {"ok": True, "problems": []})
        self.assertIn("elapsed_s", receipt["run"])
        self.assertTrue(os.path.isfile(receipt["run"]["log"]))
        self.assertNotIn(str(self.root), receipt["run"]["log"])
        # The copy is gone and Git no longer lists it.
        self.assertEqual(self.worktree_paths(), [str(self.root)])
        self.assertEqual(list(self.copies.iterdir()), [])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_refuses_when_copy_safety_unconfirmed(self):
        self.write_profile(profile_with_judge(safe_in_copy=False), commit=True)
        code, out, _ = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("待证：未确认副本安全", out)
        self.assertFalse(self.copies.exists() and any(self.copies.iterdir()))
        self.assertEqual(self.worktree_paths(), [str(self.root)])
        data = profile_with_judge()
        del data["components"][0]["judge"]["safe_in_copy"]
        self.write_profile(data, commit=True)
        self.assertIn("未确认副本安全", self.verify()[1])
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertEqual(report["pending"][0]["reason"], "未确认副本安全")

    def test_only_declared_env_is_passed(self):
        script = ("import os\n"
                  "print('COLLECTED 1')\n"
                  "print('PASS app/tests/env_probe.py::probe' if os.environ.get('ARV2_DECLARED') == 'yes' "
                  "and 'ARV2_SECRET' not in os.environ else 'FAIL app/tests/env_probe.py::probe')\n")
        self.write("app/tests/env_probe.py", script)
        self.write_profile(profile_with_judge(cmd=f"{PY} app/tests/env_probe.py", env=["ARV2_DECLARED"]),
                           commit=True)
        os.environ.update({"ARV2_DECLARED": "yes", "ARV2_SECRET": "token"})
        self.addCleanup(os.environ.pop, "ARV2_DECLARED", None)
        self.addCleanup(os.environ.pop, "ARV2_SECRET", None)
        receipt = self.receipts()[0]
        self.assertEqual(receipt["result"]["passed"], ["app/tests/env_probe.py::probe"])
        self.assertEqual(receipt["environment"]["names"], ["ARV2_DECLARED", "HOME", "LANG", "PATH", "TMPDIR"])
        self.assertNotIn("yes", json.dumps(receipt["environment"]))

    def test_missing_declared_env_is_pending(self):
        self.write_profile(profile_with_judge(env=["ARV2_NOT_SET_ANYWHERE"]), commit=True)
        os.environ.pop("ARV2_NOT_SET_ANYWHERE", None)
        receipt = self.receipts()[0]
        self.assertEqual(receipt["outcome"], "pending")
        self.assertIn("缺环境变量 ARV2_NOT_SET_ANYWHERE", receipt["pending"][0]["reason"])

    def test_setup_runs_in_copy_and_timeout_is_pending(self):
        self.write("app/tests/needs_setup.py", "import os\n# setup\nprint('COLLECTED 1')\n"
                   "print('PASS app/tests/needs_setup.py::setup' if os.path.exists('.ready') "
                   "else 'FAIL app/tests/needs_setup.py::setup')\n")
        self.write_profile(profile_with_judge(cmd=f"{PY} app/tests/needs_setup.py", setup_cmd="touch .ready"),
                           commit=True)
        receipt = self.receipts()[0]
        self.assertEqual(receipt["result"]["passed"], ["app/tests/needs_setup.py::setup"])
        self.assertFalse((self.root / ".ready").exists())
        self.write_profile(profile_with_judge(cmd="sleep 5", timeout_s=1), commit=True)
        receipt = self.receipts()[0]
        self.assertEqual(receipt["outcome"], "pending")
        self.assertTrue(receipt["run"]["timed_out"])
        self.assertTrue(any("裁判超时" in f["text"] for f in receipt["findings"]))
        self.assertEqual(self.worktree_paths(), [str(self.root)])

    def test_test_path_rule(self):
        for path in ("tests/a.py", "app/tests/run_checks.py", "src/foo_test.go", "web/a.spec.ts", "conftest.py"):
            self.assertTrue(is_test_path(path), path)
        for path in ("app/calc.py", "README.md", "src/testing_utils_impl.py"):
            self.assertFalse(is_test_path(path), path)


class InjectionTest(RepoTestCase):
    """Manual injection flow: pre-fix product + current tests (SPEC §2.5)."""

    def setUp(self):
        super().setUp()
        self.write_profile()
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy add")
        self.git("tag", "v-buggy")
        self.write("app/calc.py", CALC_FIXED)
        self.fix = self.commit("fix negative add")
        self.write("README.md", "docs\n")
        self.docs_commit = self.commit("docs only")
        self.write("app/tests/extra_check.txt", "note\n")
        self.tests_only = self.commit("tests only")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard",
                    "--risk", "reversible", "--owner-minutes", "3", "--outcome", "started",
                    "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")

    def defect(self, fix, at, case=ADD_NEG):
        return self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                "--fix", fix, "--regression", case, "--at", at)

    def inject(self, defect_id, *extra):
        _, out, _ = self.cli("verify", "--inject", defect_id, "--copy-root", str(self.copies), "--json", *extra)
        return json.loads(out)

    def test_blocked_by_reverting_fix_commit(self):
        defect = self.defect(f"commit:{self.fix}", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q4"], "在用")
        receipt = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))
        self.assertEqual(receipt["construction"]["paths"], ["app/calc.py"])
        self.assertEqual(receipt["summary"]["taken"], 1)
        self.assertEqual(receipt["summary"]["blocked"], 1)
        self.assertEqual(receipt["summary"]["proven_paths"], ["负数加法"])
        self.assertEqual(self.worktree_paths(), [str(self.root)])
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q4"]["level"], "在用")  # r14: no 被证实 level; the injection shows in its own section
        self.assertEqual(report["questions"]["Q3"]["level"], "在用")
        self.assertEqual(self.injection()[defect["id"]], "blocked")
        self.assertEqual(self.cli_json("status")["injection"]["components"]["app"]["blocked_paths"], ["负数加法"])

    def test_blocked_by_pre_fix_tag(self):
        defect = self.defect("tag:v-buggy", "2026-11-20T11:00:00Z")
        # No verify receipt yet: the current version is run first, in its own log.
        receipt = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))
        self.assertEqual(receipt["construction"]["method"], "checkout-pre-fix-tag")
        current_log = receipt["current_run"]["run"]["log"]
        prefix_log = receipt["prefix"]["run"]["log"]
        self.assertNotEqual(current_log, prefix_log)
        with open(current_log, encoding="utf-8") as stream:
            self.assertIn("PASS " + ADD_NEG, stream.read())
        with open(prefix_log, encoding="utf-8") as stream:
            self.assertIn("FAIL " + ADD_NEG, stream.read())

    def test_failed_injection_keeps_prior_state(self):
        good = self.defect(f"commit:{self.fix}", "2026-11-20T11:00:00Z")
        weak = self.defect(f"commit:{self.docs_commit}", "2026-11-20T12:00:00Z")
        self.verify(expect=0)
        self.assertEqual(self.inject(good["id"])["outcome"], "blocked")
        receipt = self.inject(weak["id"])
        self.assertEqual(receipt["outcome"], "not-blocked")
        self.assertIn("仍然通过", receipt["reason"])
        self.assertEqual(receipt["summary"]["taken"], 2)
        self.assertEqual(receipt["summary"]["blocked"], 1)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q4"]["level"], "在用")
        self.assertEqual(report["questions"]["Q3"]["level"], "在用")
        self.assertTrue(any("注入未拦住" in f["text"] for f in report["findings"]))

    def test_sampling_takes_latest_two_and_skips_not_applicable(self):
        oldest = self.defect(f"commit:{self.fix}", "2026-11-20T11:00:00Z")
        middle = self.defect(f"commit:{self.fix}", "2026-11-20T12:00:00Z")
        newest = self.defect(f"commit:{self.tests_only}", "2026-11-20T13:00:00Z")
        _, _, err = self.cli("verify", "--inject", oldest["id"], "--copy-root", str(self.copies), expect=2)
        self.assertIn("取样不挑", err)
        # A tests-only fix cannot build a pre-fix product: pending, and the sample does not move on.
        receipt = self.inject(newest["id"])
        self.assertEqual(receipt["outcome"], "pending")
        self.assertIn("没有产品（非测试）路径", receipt["reason"])
        _, _, err = self.cli("verify", "--inject", oldest["id"], "--copy-root", str(self.copies), expect=2)
        self.assertIn("取样不挑", err)
        # Only an evidenced not-applicable mark moves the sample on to the oldest.
        evidence = self.base / "na-evidence.txt"
        evidence.write_text("修复只改了测试，产品接口已重写，见提交说明\n", encoding="utf-8")
        self.assertEqual(self.inject(newest["id"], "--not-applicable", "只改了测试", "--evidence",
                                     str(evidence), "--by", "复审员")["outcome"], "not-applicable")
        self.assertEqual(self.inject(oldest["id"])["outcome"], "blocked")
        receipt = self.inject(middle["id"])
        self.assertEqual(receipt["summary"]["not_applicable"], [newest["id"]])
        self.assertEqual(receipt["summary"]["taken"], 2)

    def test_same_time_defects_use_ledger_order(self):
        first = self.defect(f"commit:{self.fix}", "2026-11-20T11:00:00Z")
        self.defect(f"commit:{self.fix}", "2026-11-20T11:00:00Z")
        self.defect(f"commit:{self.fix}", "2026-11-20T11:00:00Z")
        _, _, err = self.cli("verify", "--inject", first["id"], "--copy-root", str(self.copies), expect=2)
        self.assertIn("取样不挑", err)

    def test_manual_not_applicable_and_unsafe_copy(self):
        defect = self.defect(f"commit:{self.fix}", "2026-11-20T11:00:00Z")
        _, _, err = self.cli("verify", "--inject", defect["id"], "--not-applicable", "接口签名变了", expect=2)
        self.assertIn("--evidence", err)
        evidence = self.base / "na-evidence.txt"
        evidence.write_text("构建日志：接口不兼容\n", encoding="utf-8")
        receipt = self.inject(defect["id"], "--not-applicable", "接口签名变了", "--evidence", str(evidence),
                              "--by", "复审员")
        self.assertEqual(receipt["outcome"], "not-applicable")
        self.assertEqual(receipt["evidence"]["path"], str(evidence.resolve()))
        data = base_profile()
        data["components"][0]["judge"]["safe_in_copy"] = False
        self.write_profile(data)
        other = self.defect(f"commit:{self.fix}", "2026-11-20T12:00:00Z")
        receipt = self.inject(other["id"])
        self.assertEqual(receipt["outcome"], "pending")
        self.assertEqual(receipt["pending"][0]["reason"], "未确认副本安全")

    def test_human_residual_defect_cannot_be_injected(self):
        defect = self.record_json("defect", "--task", "T1", "--path", "手感", "--from", "hitl", "--q", "Q3",
                                  "--fix", f"commit:{self.fix}", "--regression", "手动试用", "--human-residual")
        _, _, err = self.cli("verify", "--inject", defect["id"], expect=2)
        self.assertIn("人判残余缺陷没有机器回归", err)


if __name__ == "__main__":
    unittest.main()
