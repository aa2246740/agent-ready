"""Usability polish before the public release (SPEC §7.5): init draft, validate reminder, status state directory
and default report path, plain injection and Q5 wording, Chinese errors, the judge's program, approval examples."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from support import PY, RepoTestCase, base_profile, judge

from agent_ready import cli

from agent_ready.status import Q5_QUIZ_ONLY, SHORTFALL_TEXT
from agent_ready.state import repo_state_dir

from test_status import ALIGNMENT, StatusTestCase

ADD_NEG = "app/tests/run_checks.py::add_negative"


class InitDraftTest(RepoTestCase):
    def setUp(self):
        super().setUp()
        self.write("calc/__init__.py", "def add(a, b):\n    return a + b\n")
        self.write("tests/__init__.py", "")
        self.write("tests/test_calc.py", "import unittest\n")
        self.write("docs/guide.md", "# guide\n")
        self.git("rm", "-q", "-r", "app", "tools")  # one Python package next to tests/
        self.commit("python package with unittest tests")

    def draft(self):
        self.cli("init", expect=0)
        return json.loads((self.root / ".agent-ready/profile.json").read_text(encoding="utf-8"))

    def by_id(self, data):
        return {c["id"]: c for c in data["components"]}

    def test_tests_dir_is_merged_into_the_package_and_gets_a_unittest_judge(self):
        data = self.draft()
        components = self.by_id(data)
        self.assertEqual(components["calc"]["paths"], ["calc/", "tests/"])
        self.assertNotIn("tests", components)
        self.assertEqual(components["calc"]["judge"]["cmd"], "python3 -m unittest discover -s tests -t . -v")
        self.assertIn("TODO", components["docs"]["judge"]["cmd"])
        self.assertIn("unittest", components["docs"]["judge"]["cmd"])
        self.assertIs(components["calc"]["judge"]["safe_in_copy"], False)

    def test_todo_texts_say_what_to_write(self):
        data = self.draft()
        component = self.by_id(data)["calc"]
        self.assertIn("选 null 时删掉 judge 字段", component["type"])
        self.assertIn("必填，没有专门文档就指向 README.md", data["knowledge"]["constraints"])
        self.assertIn("仓库内的相对目录", data["alignment_records"])
        self.assertIn(".gitignore", data["alignment_records"])
        self.assertNotIn("仓库外", data["alignment_records"])

    def test_budgets_are_measured_with_headroom(self):
        self.write("README.md", "x" * 15000)
        self.commit("long readme")
        budgets = self.draft()["budgets"]
        self.assertEqual(budgets["must_read_bytes"], max(20000, 2 * (15000 + (self.root / "AGENTS.md").stat().st_size)))
        self.assertEqual(budgets["untracked_max"], 50)
        self.assertEqual(budgets["worktrees_max"], 5)
        self.assertFalse(any(isinstance(v, str) for v in budgets.values()))

    def test_two_packages_leave_tests_as_its_own_todo_component(self):
        self.write("lib/__init__.py", "")
        self.commit("second package")
        components = self.draft()["components"]
        test_entries = [c for c in components if c["paths"] == ["tests/"]]
        self.assertEqual(len(test_entries), 1)
        self.assertIn("TODO", test_entries[0]["id"])

    def test_without_tests_the_judge_stays_a_todo(self):
        self.git("rm", "-q", "-r", "tests")
        self.commit("no tests")
        for component in self.draft()["components"]:
            self.assertTrue(component["judge"]["cmd"].startswith("TODO"))


class ValidateReminderTest(RepoTestCase):
    def test_safe_in_copy_false_is_a_reminder_with_a_checklist(self):
        data = base_profile()
        data["components"][0]["judge"] = judge(safe_in_copy=False)
        self.write_profile(data, commit=True)
        code, out, _ = self.cli("validate")
        self.assertEqual(code, 0, out)
        self.assertIn("提醒：组件 app 的 judge.safe_in_copy 不是 true", out)
        self.assertIn("核对清单", out)
        self.assertIn("不联网", out)
        self.assertIn("validate: 通过", out)

    def test_no_reminder_when_confirmed(self):
        self.write_profile(commit=True)
        self.assertNotIn("safe_in_copy", self.cli("validate", expect=0)[1])


class StatusOutputTest(StatusTestCase):
    def test_text_status_shows_state_dir(self):
        self.write_profile(commit=True)
        out = self.cli("status", expect=0)[1]
        self.assertIn(f"状态目录（账本、收据、报告）：{repo_state_dir(self.root, create=False)}", out.splitlines()[1])

    def test_report_without_path_goes_to_state_dir(self):
        self.write_profile(commit=True)
        _, _, err = self.cli("status", "--report", expect=0)
        target = repo_state_dir(self.root, create=False) / "report.md"
        self.assertTrue(target.is_file())
        self.assertIn(str(target), err)

    def test_q5_shortfall_is_quiz_only_within_budget(self):
        self.write_profile(commit=True)
        self.verify(expect=0)
        items = [i for i in self.cli_json("status")["shortfalls"] if i["q"] == "Q5"]
        self.assertTrue(items)
        self.assertEqual(items[0]["what"], Q5_QUIZ_ONLY[0])
        data = base_profile()
        data["budgets"]["must_read_bytes"] = 1
        self.write_profile(data, commit=True)
        self.verify()
        items = [i for i in self.cli_json("status")["shortfalls"] if i["q"] == "Q5"]
        self.assertTrue(items)
        self.assertEqual(items[0]["what"], SHORTFALL_TEXT["Q5"][0])

    def test_injection_note_separates_blocked_not_blocked_and_not_run(self):
        self.write_profile(commit=True)
        self.task("T1")
        self.record("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                    "--fix", "switch:ARV2_NEVER", "--regression", ADD_NEG, "--at", "2026-11-20T11:30:00Z")
        self.verify(expect=0)
        notes = " ".join(self.status_report()["app"]["questions"]["Q4"]["notes"])
        self.assertIn("注入取 1 个：拦住 0、没拦住 0、未做 1", notes)

    def test_missing_approval_line_prints_the_line_to_copy(self):
        self.write_profile(commit=True)
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            "主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）\n", "")
        self.task("T1", doc=doc)
        notes = " ".join(self.status_report()["app"]["questions"]["Q2"]["notes"])
        self.assertIn("应该写成这样：对齐单里一行 `主人批准：同意（", notes)
        self.assertIn("`- T1 ", notes)

    def test_wrong_record_line_prints_the_line_to_copy(self):
        self.write_profile(commit=True)
        self.task("T1")
        approvals = self.root / "records/approvals.md"
        approvals.write_text(approvals.read_text(encoding="utf-8").replace("决定：同意", "决定：再想想"), encoding="utf-8")
        notes = " ".join(self.status_report()["app"]["questions"]["Q2"]["notes"])
        self.assertIn("`- T1 2026-11-20T09:00Z 决定：同意`", notes)


class ChineseErrorsTest(RepoTestCase):
    def test_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as outside:
            buffer = io.StringIO()
            with contextlib.redirect_stderr(buffer):
                code = cli.main(["status", "--repo", outside])
            self.assertEqual(code, 2)
            self.assertIn("不在 Git 仓库里", buffer.getvalue())
            self.assertIn("--repo", buffer.getvalue())
            with contextlib.redirect_stderr(io.StringIO()) as missing:
                code = cli.main(["status", "--repo", str(Path(outside) / "nope")])
            self.assertEqual(code, 2)
            self.assertIn("仓库路径不存在", missing.getvalue())

    def test_usage_errors_are_chinese(self):
        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer), self.assertRaises(SystemExit) as caught:
            cli.main(["record", "defect", "--task", "T1"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("错误：缺少参数：", buffer.getvalue())
        self.assertNotIn("the following arguments are required", buffer.getvalue())


class JudgeProgramTest(RepoTestCase):
    def test_verify_prints_the_program_the_judge_runs(self):
        self.write_profile(commit=True)
        out = self.verify(expect=0)[1]
        self.assertIn(f"裁判用的程序：{PY} → {PY}", out)
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd="python3 app/tests/run_checks.py")
        self.write_profile(data, commit=True)
        out = self.verify()[1]
        self.assertRegex(out, r"裁判用的程序：python3 → (/\S+python3|在裁判的 PATH 里找不到)")

    def test_program_lookup_skips_assignments_and_wrappers(self):
        from agent_ready.verify import judge_programs
        found = judge_programs(judge(cmd="FOO=1 nice -n 15 /usr/bin/env true && python3 x.py"))
        self.assertEqual(list(found), ["/usr/bin/env", "python3"])
        self.assertEqual(found["/usr/bin/env"], "/usr/bin/env")
        self.assertEqual(list(judge_programs(judge(cmd="cd app && make test"))), [])


if __name__ == "__main__":
    unittest.main()
