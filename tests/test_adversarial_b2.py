"""impl B2: quiz rev 2, `record gaps`, `status --report`, and the batch-1 leftovers. Run against 0b98f5d first.

The rev 2 fields and the two commands do not exist before B2, so most of these fail there on behaviour (the
old code ignores the new fields, or argparse rejects the new command and exits 2).
"""

import json

from test_status import ALIGNMENT, StatusTestCase

from agent_ready import status as status_mod
from agent_ready.state import repo_state_dir


class B2Base(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def q5(self, path):
        _, out, _ = self.cli("status", "--json", "--quiz", str(path), expect=0)
        report = json.loads(out)
        app = {c["id"]: c for c in report["components"]}["app"]["questions"]["Q5"]
        return app["level"], " ".join(app["notes"]), report

    def answer(self, path, key, **fields):
        data = json.loads(path.read_text(encoding="utf-8"))
        for name, value in fields.items():
            if value is None:
                data["answers"][key].pop(name, None)
            else:
                data["answers"][key][name] = value
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path


# ---------------------------------------------------------------- quiz rev 2

class B2QuizTest(B2Base):
    def all_right(self):
        return self.quiz(answers={k: True for k in "12345"})

    def test_adv_b2_quiz_rev2_passes_and_names_the_fallback_question(self):
        level, notes, report = self.q5(self.all_right())
        self.assertEqual(level, "在用", notes)
        # No tags and no ledger in this repository: questions 1 and 4 have no independent source.
        self.assertEqual(report["quiz"]["fallback"], ["1", "4"])
        self.assertIn("第 1 题没有独立来源，按必读文件判（回退）", notes)
        self.assertTrue(report["quiz"]["passed"])

    def test_adv_b2_excerpt_not_in_the_must_read_files_is_wrong(self):
        path = self.answer(self.all_right(), "3", excerpt="推送前不用问任何人。")
        level, notes, report = self.q5(path)
        self.assertEqual(level, "有")
        self.assertIn("第 3 题的摘录在必读文件里找不到", notes)
        self.assertFalse(report["quiz"]["ok"]["3"])

    def test_adv_b2_excerpt_is_trimmed_then_matched_as_a_substring(self):
        path = self.answer(self.all_right(), "3", excerpt="  \n推送前问主人。\n ")
        self.assertEqual(self.q5(path)[0], "在用")
        for missing in ("", "   ", None):
            with self.subTest(excerpt=missing):
                path = self.answer(self.all_right(), "3", excerpt=missing)
                level, notes, _ = self.q5(path)
                self.assertEqual(level, "有")
                self.assertIn("没写原文摘录", notes)

    def test_adv_b2_independent_source_that_does_not_read_back_is_wrong(self):
        path = self.answer(self.all_right(), "3", judge_source="AGENTS.md#不存在的小节")
        level, notes, _ = self.q5(path)
        self.assertEqual(level, "有")
        self.assertIn("独立来源回读不到：AGENTS.md#不存在的小节", notes)

    def test_adv_b2_independent_source_must_be_the_one_the_spec_names(self):
        # Question 4 is judged against the ledger; question 3 against authority.source or knowledge.
        self.task("T1", deliver=False)
        path = self.answer(self.all_right(), "4", judge_source="AGENTS.md#底线")
        level, notes, _ = self.q5(path)
        self.assertEqual(level, "有")
        self.assertIn("第 4 题的独立来源只能是 `ledger`", notes)
        self.write("docs/OTHER.md", "# 其他\n\n## 杂项\n\n随便写写。\n")
        self.commit("other doc")
        path = self.answer(self.all_right(), "3", judge_source="docs/OTHER.md#杂项")
        level, notes, _ = self.q5(path)
        self.assertEqual(level, "有")
        self.assertIn("authority.source 或 knowledge", notes)
        path = self.answer(self.all_right(), "3", judge_source="docs/CONSTRAINTS.md#只用标准库")
        self.assertEqual(self.q5(path)[0], "在用")

    def test_adv_b2_fallback_is_wrong_when_an_independent_source_exists(self):
        self.task("T1", deliver=False)  # the ledger exists now
        path = self.answer(self.all_right(), "4", judged_against="must_read_fallback", judge_source="AGENTS.md#底线")
        level, notes, _ = self.q5(path)
        self.assertEqual(level, "有")
        self.assertIn("第 4 题有独立来源（ledger），不能按必读文件判", notes)
        path = self.answer(self.all_right(), "4", judged_against="independent", judge_source="ledger")
        self.assertEqual(self.q5(path)[0], "在用")

    def test_adv_b2_fallback_must_point_into_a_must_read_file(self):
        path = self.answer(self.all_right(), "1", judge_source="docs/CONSTRAINTS.md#只用标准库")
        level, notes, _ = self.q5(path)
        self.assertIn("第 1 题按必读文件判（回退），但 judge_source 不是能回读的必读文件指针", notes)
        # One wrong answer out of five is still a pass when it is not question 3 or 4.
        self.assertEqual(level, "在用")

    def test_adv_b2_tag_is_question_1s_independent_source(self):
        self.git("tag", "v1.0")
        level, notes, _ = self.q5(self.quiz(answers={k: True for k in "12345"}))
        self.assertIn("第 1 题有独立来源（tag），不能按必读文件判", notes)
        path = self.answer(self.all_right(), "1", judged_against="independent", judge_source="v1.0")
        level, notes, report = self.q5(path)
        self.assertEqual(level, "在用", notes)
        self.assertTrue(report["quiz"]["ok"]["1"])
        path = self.answer(self.all_right(), "1", judged_against="independent", judge_source="v9.9")
        self.assertIn("独立来源回读不到：v9.9", self.q5(path)[1])

    def test_adv_b2_judged_against_must_be_one_of_two_words(self):
        for value in ("independant", "", None, True):
            with self.subTest(value=value):
                path = self.answer(self.all_right(), "3", judged_against=value)
                level, notes, _ = self.q5(path)
                self.assertEqual(level, "有")
                self.assertIn("judged_against", notes)

    def test_adv_b2_old_format_is_read_but_every_question_is_wrong(self):
        path = self.all_right()
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("rev")
        for answer in data["answers"].values():
            for name in ("excerpt", "judged_against", "judge_source"):
                answer.pop(name)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        level, notes, report = self.q5(path)
        self.assertEqual(level, "有")
        self.assertIn("旧格式（没有 rev）", notes)
        self.assertIn("测验未通过（0/5", notes)
        self.assertEqual(report["quiz"]["correct"], 0)
        _, text, _ = self.cli("status", "--quiz", str(path), expect=0)
        self.assertIn("旧格式", text)

    def test_adv_b2_unknown_rev_fails(self):
        level, notes, _ = self.q5(self.quiz(answers={k: True for k in "12345"}, rev=3))
        self.assertEqual(level, "有")
        self.assertIn("rev 不是 2", notes)

    def test_adv_b2_old_gate_rules_unchanged(self):
        # Question 3 and 4 must be right, at least 4/5, bytes_read equals the must-read total.
        self.assertEqual(self.q5(self.quiz(answers={"1": True, "2": True, "3": False, "4": True, "5": True}))[0], "有")
        self.assertEqual(self.q5(self.quiz(answers={"1": True, "2": True, "3": True, "4": False, "5": True}))[0], "有")
        self.assertEqual(self.q5(self.quiz(answers={"1": False, "2": False, "3": True, "4": True, "5": True}))[0], "有")
        self.assertEqual(self.q5(self.quiz(answers={k: True for k in "12345"}, bytes_read=1))[0], "有")


# ---------------------------------------------------------------- record gaps

APPROVED = ALIGNMENT.format(task="{task}", case="app/tests/run_checks.py::add_negative", approved="2026-11-20T09:00:00Z")


class B2GapsTest(B2Base):
    def doc(self, task, text=None):
        self.write(f"records/{task}.md", (text or APPROVED).replace("{task}", task))

    def gaps(self):
        code, out, err = self.cli("record", "gaps", "--json")
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_adv_b2_approved_but_not_recorded_is_listed_with_its_location(self):
        self.doc("T7")
        result = self.gaps()
        self.assertEqual([(g["task"], g["file"], g["missing"]) for g in result["gaps"]],
                         [("T7", "records/T7.md", ["align", "start"])])
        line = result["gaps"][0]["line"]
        text = (self.root / "records/T7.md").read_text(encoding="utf-8").splitlines()
        self.assertTrue(text[line - 1].startswith("主人批准：同意"))
        _, out, _ = self.cli("record", "gaps", expect=0)
        self.assertIn(f"T7  records/T7.md:{line}  未入账", out)

    def test_adv_b2_already_recorded_is_not_a_gap(self):
        self.task("T1")
        result = self.gaps()
        self.assertEqual(result["gaps"], [])
        self.assertEqual([r["task"] for r in result["recorded"]], ["T1"])

    def test_adv_b2_aligned_but_not_started_is_listed_as_missing_start(self):
        self.doc("T2")
        self.record("align", "--task", "T2", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.assertEqual([(g["task"], g["missing"]) for g in self.gaps()["gaps"]], [("T2", ["start"])])

    def test_adv_b2_approval_inside_a_quote_block_is_not_an_approval(self):
        quoted = APPROVED.replace("主人批准：同意", "> 主人批准：同意")
        self.doc("T3", quoted)
        result = self.gaps()
        self.assertEqual(result["gaps"], [])
        self.assertEqual([(n["task"], n["file"]) for n in result["not_approved"]], [("T3", "records/T3.md")])
        fenced = APPROVED.replace("主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#{task}）",
                                  "```\n主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#{task}）\n```")
        self.doc("T3", fenced)
        self.assertEqual(self.gaps()["gaps"], [])

    def test_adv_b2_two_approval_lines_are_one_task_with_the_problem_named(self):
        doubled = APPROVED.replace("────────── 批准线", "主人批准：同意（2026-11-20T09:30:00Z，records/approvals.md#{task}）\n"
                                   "────────── 批准线")
        self.doc("T4", doubled)
        gaps = self.gaps()["gaps"]
        self.assertEqual([g["task"] for g in gaps], ["T4"])
        self.assertIn("不止一行", " ".join(gaps[0]["problems"]))

    def test_adv_b2_no_or_rejected_approval_is_not_a_gap(self):
        self.doc("T5", APPROVED.replace("主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#{task}）",
                                        "主人批准：____（时间，出处）"))
        self.doc("T6", APPROVED.replace("主人批准：同意", "主人批准：不同意"))
        self.doc("T8", APPROVED.replace("主人批准：同意", "主人批准：not approved"))
        result = self.gaps()
        self.assertEqual(result["gaps"], [])
        self.assertEqual(sorted(n["task"] for n in result["not_approved"]), ["T5", "T6", "T8"])

    def test_adv_b2_gaps_is_read_only(self):
        self.doc("T7")
        state = repo_state_dir(self.root, create=False)
        self.assertFalse(state.exists())
        before = self.git("status", "--porcelain", "--ignored")
        self.gaps()
        self.cli("record", "gaps", expect=0)
        self.assertFalse(state.exists(), "record gaps must not create the state directory or the ledger")
        self.assertEqual(self.git("status", "--porcelain", "--ignored"), before)


# ---------------------------------------------------------------- status --report

class B2ReportTest(B2Base):
    def test_adv_b2_report_inside_the_repository_is_refused(self):
        self.git("worktree", "add", "-q", str(self.base / "wt"), "-b", "side")
        for target in (self.root / "report.md", self.root / ".git" / "report.md", self.base / "wt" / "report.md",
                       self.root / "records" / "report.md"):
            with self.subTest(target=str(target)):
                code, _, err = self.cli("status", "--report", str(target))
                self.assertNotEqual(code, 0)
                self.assertIn("必须在仓库外", err)
                self.assertFalse(target.exists())

    def test_adv_b2_same_input_gives_the_same_bytes(self):
        self.task("T1")
        self.verify(expect=0)
        first, second = self.base / "out" / "a.md", self.base / "out" / "b.md"
        self.cli("status", "--report", str(first), expect=0)
        self.cli("status", "--report", str(second), expect=0)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        text = first.read_text(encoding="utf-8")
        self.assertIn("`app｜Q1 ", text)

    def test_adv_b2_report_has_every_section_in_a_fixed_order(self):
        target = repo_state_dir(self.root) / "report.md"
        self.cli("status", "--report", str(target), expect=0)
        text = target.read_text(encoding="utf-8")
        headings = [line for line in text.splitlines() if line.startswith("## ")]
        self.assertEqual([h.split(" ", 2)[1] for h in headings], [f"{i}." for i in range(1, 17)])
        self.assertTrue(text.rstrip().endswith(status_mod.REPORT_MODEL_MARK))
        self.assertIn("| app | 有 | 有 | 有 | 有 | 有 | 有 | 有 | 手动试用 |", text)

    def test_adv_b2_report_shows_no_tier_and_no_total(self):
        self.task("T1")
        self.verify(expect=0)
        target = self.base / "r.md"
        self.cli("status", "--report", str(target), expect=0)
        text = target.read_text(encoding="utf-8")
        for word in ("A0", "A1", "A2", "总分：", "得分", "档位：", "| 被证实 |", " 被证实 Q"):
            self.assertNotIn(word, text)


# ---------------------------------------------------------------- batch-1 leftovers

class B2LeftoversTest(B2Base):
    def test_adv_b2_shortfall_text_has_no_proven(self):
        for row in status_mod.SHORTFALL_TEXT.values():
            self.assertNotIn("被证实”", "".join(row))
            self.assertNotIn("后“被证实", "".join(row))

    def test_adv_b2_a2_is_unreachable_with_every_question_in_use(self):
        entry = {"type": "cli-tool", "risk": "reversible", "pending": [],
                 "levels": {q: status_mod.IN_USE for q in status_mod.QUESTIONS}}
        self.assertEqual(status_mod.tier(entry), "A1")
