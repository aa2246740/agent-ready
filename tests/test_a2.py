"""v2.0.0a2 (SPEC v0.8.5): the five pilot follow-ups, each with its counterexamples (prefix `a2_`).

1. F3: `FAIL:` / `ERROR:` and mocha's `N failing` before a defer code are failures; a PASS line whose case name
   happens to contain "failing" is not.
2. SPEC guard: from da71500 to the working file the SPEC may only grow (tests/spec_guard.py); without history
   it fails with how to run it.
3. F5: validate reminds when `judge.inputs` leaves some of the component's own paths uncovered.
4. unittest hint: `-t .` only when the discover start directory has `__init__.py`, else list the files.
5. ALIGN_N1: unsourced conclusions above the approval line are a status reminder, never a level or a gate.

All example sentences below are made up for these tests.
"""

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from spec_guard import BASE, PATTERN_LINES, PINNED_LINES, guard_problems, removal_problems, spec_versions
from support import PY, ROOT, base_profile, judge
from test_pilot_fixes import ADD_NEG, Base, profile_with, script
from test_status import ALIGNMENT, StatusTestCase

from agent_ready import status as status_mod
from agent_ready.claims import unsourced_claims
from agent_ready.verify import defer_blockers, unittest_hint

ALIGN_SKILL = ROOT / "skills" / "agent-ready-align" / "SKILL.md"
SPEC = ROOT / "docs" / "v2" / "SPEC.md"


# ---------------------------------------------------------------- 1. F3: more fail signs

class A2FailSignsTest(Base):
    TABLE = (
        (["PASS app/tests/run_checks.py::add_negative"], False),
        ([], False),
        (["FAIL: tests/a.py::x"], True),
        (["ERROR: tests/a.py::x"], True),
        (["FAILED tests/a.py::x"], True),
        (["1 failed"], True),
        (["2 failing"], True),
        (["  2 failing"], True),
        (["PASS tests/a.py::test_handles_failing_input"], False),
        (["0 failing"], False),
        (["note: the failing case is fixed"], False),
    )

    def test_a2_1_defer_blockers_table(self):
        empty = {"failed": {}, "errors": [], "conflicting": [], "ambiguous": [], "final_counts": {}}
        for lines, blocked in self.TABLE:
            with self.subTest(lines=lines):
                self.assertEqual(bool(defer_blockers("\n".join(lines), empty)), blocked)

    def defer_judge(self, *lines, code=75):
        self.write("app/tests/defer.py", script(*lines, code=code))
        self.write_profile(profile_with(cmd=f"{PY} app/tests/defer.py", defer_exit=[75]), commit=True)

    def assert_failed(self, receipt):
        self.assertEqual(receipt["outcome"], "failed", receipt)
        self.assertEqual(receipt["judge_status"], "exec-failed")
        self.assertTrue(any("不算延后" in f["text"] for f in receipt["findings"]), receipt["findings"])

    def test_a2_1_colon_and_failing_then_defer_are_failures(self):
        for line in ("FAIL: tests/a.py::x", "ERROR: tests/a.py::x", "2 failing"):
            with self.subTest(line=line):
                self.defer_judge(f"PASS {ADD_NEG}", line)
                self.assert_failed(self.receipts()[1][0])

    def test_a2_1_pass_line_with_failing_in_its_name_stays_deferred(self):
        self.write("app/tests/defer.py", script("COLLECTED 1", "PASS app/tests/defer.py::test_handles_failing_input",
                                                code=75) + "\n\ndef test_handles_failing_input():\n    pass\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/defer.py", defer_exit=[75]), commit=True)
        receipt = self.receipts()[1][0]
        self.assertEqual(receipt["judge_status"], "deferred", receipt)
        self.assertEqual(receipt["findings"], [])

    def test_a2_1_exit_codes_and_unittest_failure_then_defer(self):
        self.defer_judge(f"PASS {ADD_NEG}", "COLLECTED 1", code=0)
        self.assertEqual(self.receipts()[1][0]["outcome"], "ran")
        self.defer_judge(f"PASS {ADD_NEG}", "COLLECTED 1", code=1)
        self.assertEqual(self.receipts()[1][0]["outcome"], "failed")
        self.write("app/tests/test_calc.py", "import unittest\n\n\nclass T(unittest.TestCase):\n"
                   "    def test_ok(self):\n        pass\n\n    def test_bad(self):\n        self.fail('no')\n")
        self.write_profile(profile_with(cmd=f"{PY} -m unittest discover -s app/tests -v; exit 75",
                                        defer_exit=[75]), commit=True)
        self.assert_failed(self.receipts()[1][0])


# ---------------------------------------------------------------- 2. SPEC guard

class A2SpecGuardTest(unittest.TestCase):
    def versions(self):
        versions, how = spec_versions(ROOT)
        if versions is None:
            self.fail(how)
        return versions

    def test_a2_2_real_history_only_grows(self):
        self.assertEqual(guard_problems(self.versions()), [])

    def mutated(self, change):
        versions = self.versions()
        label, text = versions[-1]
        return guard_problems(versions[:-1] + [(label, change(text))])

    def test_a2_2_working_file_mutations(self):
        rule = "3. 除 `routine` 以外，对齐单批准之前，不改产品组件，也不做不可逆的动作。允许在仓库外做只读调查和一次性探针。"
        self.assertIn(rule, SPEC.read_text(encoding="utf-8"))
        self.assertTrue(self.mutated(lambda t: t.replace(rule + "\n", "", 1)), "deleting a rule line must fail")
        self.assertTrue(self.mutated(lambda t: t.replace(rule, rule.replace("不改产品组件", "可改产品组件"), 1)),
                        "changing one word of a rule line must fail")
        self.assertTrue(self.mutated(lambda t: t.replace(rule, rule.replace("不可逆", "不 可逆"), 1)))
        newer = "   - 失败迹象还包括：带冒号的 `FAIL: <名>`"  # a v0.8.5 line, newer than da71500
        self.assertIn(newer, SPEC.read_text(encoding="utf-8"))
        self.assertTrue(self.mutated(lambda t: "\n".join(line for line in t.split("\n") if not line.startswith(newer))),
                        "deleting a line added after da71500 must fail too")
        self.assertEqual(self.mutated(lambda t: t + "\n新增的一行。\n"), [])
        self.assertEqual(self.mutated(lambda t: re.sub(r"定稿（v0\.8\.\d+）", "定稿（v0.8.9）", t, count=1)), [])
        self.assertEqual(self.mutated(lambda t: t.replace("（定稿 v0.8）", "（定稿 v0.9）", 1)), [])

    def test_a2_2_whitelist_is_explained_and_exact(self):
        for pattern, reason in PATTERN_LINES:
            self.assertTrue(reason.strip(), pattern.pattern)
        for old, new, reason in PINNED_LINES:
            self.assertRegex(old, r"^[0-9a-f]{16}$")
            self.assertRegex(new, r"^[0-9a-f]{16}$")
            self.assertTrue(reason.strip())
        # A pinned line still fails when it is deleted, or rewritten in another way.
        base = dict(self.versions())[BASE]
        judge_row = next(line for line in base.split("\n") if line.startswith("| `judge` |"))
        self.assertTrue(removal_problems(base, base.replace(judge_row + "\n", "", 1)))
        self.assertTrue(removal_problems(base, base.replace(judge_row, judge_row + " 又改了", 1)))

    def test_a2_2_without_history_fails_with_how_to_run(self):
        with tempfile.TemporaryDirectory() as directory:
            versions, how = spec_versions(Path(directory))
            self.assertIsNone(versions)
            self.assertIn("完整克隆", how)
            self.assertIn("git clone", how)
            subprocess.run(["git", "-C", directory, "init", "-q"], check=True)
            versions, how = spec_versions(Path(directory))
            self.assertIsNone(versions)
            self.assertIn(f"没有提交 {BASE}", how)

    def test_a2_2_guard_test_fails_instead_of_skipping_without_history(self):
        source = (ROOT / "tests" / "test_adversarial_postblind.py").read_text(encoding="utf-8")
        body = source[source.index("def test_adv_pb_1_"):source.index("def test_adv_pb_6_")]
        self.assertIn("self.fail(", body)
        self.assertNotIn("skipTest", body)
        self.assertNotIn("unittest.skip", body)
        self.assertIn("guard_problems(versions)", body)


# ---------------------------------------------------------------- 3. F5: validate reminder

class A2InputsReminderTest(Base):
    def validate(self, inputs=None, tier_inputs=None, paths=("app/", "tools/")):
        data = base_profile()
        data["components"] = [dict(data["components"][0], paths=list(paths))] + data["components"][2:]
        if inputs is not None:
            data["components"][0]["judge"]["inputs"] = inputs
        if tier_inputs is not None:
            data["components"][0]["judge"]["tiers"] = {"full": judge(inputs=tier_inputs)}
        self.write_profile(data, commit=True)
        code, out, _ = self.cli("validate")
        return code, [line for line in out.splitlines() if "judge.inputs" in line and line.startswith("提醒")]

    def test_a2_3_uncovered_path_is_a_reminder(self):
        code, lines = self.validate(inputs=["app/"])
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("tools/", lines[0])
        self.assertNotIn("app/", lines[0].split("组件自己的路径")[1].split("：")[0])
        self.assertIn("符号链接只哈希链接本身", lines[0])

    def test_a2_3_covered_or_unregistered_is_silent(self):
        for inputs in (["app/", "tools/"], ["app", "tools/helper.py", "tools"], None):
            with self.subTest(inputs=inputs):
                code, lines = self.validate(inputs=inputs)
                self.assertEqual(code, 0)
                self.assertEqual(lines, [])

    def test_a2_3_subdirectory_inputs_and_tiers(self):
        code, lines = self.validate(inputs=["app/tests/"], paths=("app/",))
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1, lines)
        code, lines = self.validate(tier_inputs=["app/"])
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("裁判层 full", lines[0])

    def test_a2_3_symlink_note_in_docs(self):
        for path in (SPEC, ROOT / "docs" / "REFERENCE.md"):
            self.assertIn("只哈希链接本身", path.read_text(encoding="utf-8"), path)


# ---------------------------------------------------------------- 4. unittest hint by directory

UT_CALC = """import unittest

from app import calc


class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)
"""


class A2UnittestHintTest(Base):
    def run_cmd(self, cmd):
        self.write_profile(profile_with(cmd=cmd), commit=True)
        return self.receipts()[1][0]

    def hint(self, receipt):
        how = [p["how"] for p in receipt["pending"] if "对不上已跟踪的 .py 文件" in p["reason"]]
        self.assertEqual(len(how), 1, receipt["pending"])
        return how[0]

    def suggested(self, how):
        commands = re.findall(r"`([^`]+)`", how)
        self.assertEqual(len(commands), 1, how)
        return commands[0]

    def setup_tests(self, init):
        if init:
            self.write("app/tests/__init__.py", "")
        self.write("app/tests/test_calc.py", UT_CALC)
        self.write("app/other/test_calc.py", "# same module name\n")
        self.commit("unittest tests and a duplicate module name")

    def test_a2_4_with_init_suggests_t_dot_and_it_works(self):
        self.setup_tests(init=True)
        receipt = self.run_cmd(f"{PY} -m unittest discover -s app/tests -v")
        self.assertEqual(receipt["result"]["passed"], [])
        how = self.hint(receipt)
        self.assertIn("有 __init__.py", how)
        fixed = self.run_cmd(self.suggested(how))
        self.assertEqual(fixed["outcome"], "ran", fixed["pending"])
        self.assertEqual(fixed["result"]["passed"], ["app/tests/test_calc.py::TestCalc::test_add"])

    def test_a2_4_without_init_lists_files_and_it_works(self):
        self.setup_tests(init=False)
        receipt = self.run_cmd(f"{PY} -m unittest discover -s app/tests -v")
        how = self.hint(receipt)
        self.assertIn("没有 __init__.py", how)
        self.assertIn("Start directory is not importable", how)
        # The old advice really fails here: `-t .` without `__init__.py`.
        broken = self.run_cmd(f"{PY} -m unittest discover -s app/tests -v -t .")
        self.assertNotEqual(broken["outcome"], "ran")
        fixed = self.run_cmd(self.suggested(how))
        self.assertEqual(fixed["outcome"], "ran", fixed["pending"])
        self.assertEqual(fixed["result"]["passed"], ["app/tests/test_calc.py::TestCalc::test_add"])

    def test_a2_4_hint_text_without_repo(self):
        how = unittest_hint(None, None, "python3 -m unittest discover -s tests -p 'check_*.py' -v")
        self.assertIn("`python3 -m unittest -v tests/check_*.py`", how)
        # a3 item 4: a root start directory gets no file list and no `__init__.py` for `.` (see test_a3).
        how = unittest_hint(None, None, "python3 -m unittest discover -v")
        self.assertNotIn("`python3 -m unittest -v test*.py`", how)


# ---------------------------------------------------------------- 5. ALIGN_N1: unsourced conclusions

CLAIMS_DOC = """# 对齐单：导出格式升级　（任务号 {task}，难度 standard，风险 reversible）

## 主人页
1. 我理解的需求：导出要支持新格式。
2. 我的判断：能做，依据 `docs/CONSTRAINTS.md#只用标准库`。
3. 新导出器和旧文件完全兼容。
4. 新导出器和旧文件兼容，见 `docs/CONSTRAINTS.md#只用标准库`。
5. 这个改法可行，已在 3f9a2c1d 上验过。
6. 回归稳定低于 60 秒，收据 rc-20261120T101500Z-1a2b3c4d。
7. 迁移不可逆，见 https://example.invalid/migrate 。
8. 待证：两个模块相互独立（拆开各跑一遍）。
9. 估计全部用例都能在 5 分钟内跑完。
10. 预计稳定低于 60 秒；假设接口兼容；可能不可逆。
11. The new loader is always compatible with old files.
12. Migration is irreversible, see `docs/CONSTRAINTS.md#只用标准库`.

```
旧格式完全兼容（代码块里不算）
```

## 技术附页
- 验收表：| # | 条目 | 组件 | 判法 |
| 1 | 负数加法 | app | 机器：`{case}` |
| 2 | 两个模块相互独立 | app | 复审：没写出处 |

主人批准：同意（{approved}，records/approvals.md#{task}）
────────── 批准线（线下只追加交付说明）──────────

# 交付：{task}
1. 每条验收：机器判：负数加法 过，`{case}`
2. 我替你做的决定：新旧格式完全兼容。
"""


class A2ClaimsScannerTest(unittest.TestCase):
    def hits(self):
        text = CLAIMS_DOC.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z")
        return {hit["line"]: hit for hit in unsourced_claims(text)}, text.splitlines()

    def test_a2_5_table(self):
        hits, lines = self.hits()
        by_text = {lines[n - 1]: n for n in hits}
        expected = {"3. 新导出器和旧文件完全兼容。", "11. The new loader is always compatible with old files.",
                    "| 2 | 两个模块相互独立 | app | 复审：没写出处 |"}
        self.assertEqual(set(by_text), expected, hits)
        self.assertEqual(hits[by_text["3. 新导出器和旧文件完全兼容。"]]["text"], "3. 新导出器和旧文件完全兼容。")
        self.assertEqual(sorted(w.lower() for w in hits[by_text[
            "11. The new loader is always compatible with old files."]]["words"]), ["always", "compatible"])

    def test_a2_5_single_cases(self):
        for sentence, reminded in (
                ("结论：完全兼容。", True), ("结论：完全兼容，见 `docs/a.md#兼容`。", False),
                ("已在 3f9a2c1d 上证明可行。", False), ("收据 rc-20261120T101500Z-1a2b3c4d 证明可行。", False),
                ("可行，见 https://example.invalid/x 。", False), ("可行，见 [说明](docs/a.md#x)。", False),
                ("待证：可行。", False), ("估计可行。", False), ("预计稳定低于 60 秒。", False),
                ("假设兼容。", False), ("可能不可逆。", False), ("这件事不可能做完。", True),
                ("All tests are independent.", True), ("Changes are reversible (TBD).", False),
                ("已经实测，`docs/run.log` 记了耗时，稳定低于 60 秒。", False),
                ("完整 12 组回归。", True), ("完整层手动触发。", False), ("用 `all_full.json` 当输入。", False),
                ("> 引用里的完全兼容不算。", False), ("    缩进代码里的完全兼容不算。", False)):
            with self.subTest(sentence=sentence):
                self.assertEqual(bool(unsourced_claims(sentence + "\n")), reminded, unsourced_claims(sentence + "\n"))

    def test_a2_5_below_the_line_and_code_are_ignored(self):
        text = "前言。\n```\n完全兼容\n```\n主人批准：同意（2026-11-20T09:00:00Z，r.md#T1）\n" \
               "────────── 批准线 ──────────\n完全兼容。\n"
        self.assertEqual(unsourced_claims(text), [])


class A2ClaimsStatusTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.task("T1", doc=CLAIMS_DOC.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z"))
        self.verify(expect=0)

    def test_a2_5_status_text_and_json_list_the_reminders(self):
        data = self.cli_json("status")
        claims = data["alignment_claims"]
        self.assertEqual([(c["task"], c["file"], c["line"]) for c in claims],
                         [("T1", "records/T1.md", 6), ("T1", "records/T1.md", 14), ("T1", "records/T1.md", 24)])
        self.assertEqual(claims[0]["text"], "3. 新导出器和旧文件完全兼容。")
        _, out, _ = self.cli("status")
        self.assertIn("对齐单里没写出处的定论（3 条", out)
        self.assertIn("任务 T1 records/T1.md:6：3. 新导出器和旧文件完全兼容。", out)
        self.assertIn("待证：<怎么证>", out)
        report = self.base / "report.md"
        self.cli("status", "--report", str(report))
        self.assertIn("records/T1.md:6 没写出处的定论", report.read_text(encoding="utf-8"))

    def test_a2_5_reminders_never_change_levels_or_records(self):
        with_claims = self.cli_json("status")
        with mock.patch.object(status_mod, "unsourced_claims", return_value=[]):
            evaluated = status_mod.public_report(status_mod.evaluate(self.root, self.profile()))
        self.assertEqual(evaluated["alignment_claims"], [])
        for key in ("components", "shortfalls", "ledger_problems"):
            self.assertEqual(json.loads(json.dumps(evaluated[key], ensure_ascii=False)), with_claims[key], key)
        self.assertEqual(self.levels("app")["Q1"], "在用")
        self.assertEqual(self.levels("app")["Q2"], "在用")
        # `record` keeps working on a task whose record carries reminders.
        self.record("contact", "--task", "T1", "--components", "app", "--cause", "new-info", "--q", "Q2",
                    "--summary", "补问导出格式", "--evidence-ref", "records/T1.md", "--answer-source", "主人",
                    "--owner-minutes", "1", "--at", "2026-11-20T11:00:00Z")
        self.assertEqual(self.cli_json("status")["alignment_claims"], with_claims["alignment_claims"])

    def profile(self):
        from agent_ready.profile import load_profile
        return load_profile(self.root)


class A2AlignSkillTest(unittest.TestCase):
    def test_a2_5_skill_rule_and_examples(self):
        text = ALIGN_SKILL.read_text(encoding="utf-8")
        sec1 = text[text.index("## 1."):text.index("## 2.")]
        self.assertIn("知识里写“未证”的按未知对待，不当成“不行”；能靠只读研究或探针补证的，把补证列为首选，"
                      "不能据此否掉主人要的功能，也不能把出路推给风险更高的做法。", sec1)
        self.assertIn("几条路都未证时，先补证最坏后果轻的那条；主人倾向的那条风险更高时，讲清代价，列为备选，"
                      "不要跟着主人的倾向改首选。", sec1)
        self.assertIn("没有的，写成“待证：<怎么证>”。", sec1)
        before = re.search(r"改前：(.+)", sec1).group(1)
        after = re.search(r"改后：(.+)", sec1).group(1)
        self.assertTrue(unsourced_claims(before + "\n"), before)
        self.assertEqual(unsourced_claims(after + "\n"), [], after)


if __name__ == "__main__":
    unittest.main()
