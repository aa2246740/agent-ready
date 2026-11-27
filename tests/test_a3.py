"""v2.0.0a3 (SPEC v0.8.6): a2 review hardening and what real use of a2 showed (prefix `a3_`).

1. Hedges cover their own clause only; the skill and the README say so, with the SPEC's example.
2. SPEC guard: the pinned rewrite bf0f032d -> ce0a13ed gives its real reason (the knowledge-source sentence).
3. Sources in backticks: paths, `文件#小节`, commit ids, receipt ids and URLs only; options are not sources.
   English all / always / never are conclusions only in statements.
4. unittest hint: no `test*.py` command for a wrapper script, no `__init__.py` for a root start directory.
5. The owner's need (owner page item 1) and the stop conditions are not scanned.
6. One counting rule for the reminders, printed by `status` and listed in `--json`.
7. F5 hint: a receipt voided only by a new commit while the component's files did not change says to register
   `judge.inputs`.

All example sentences below are made up for these tests.
"""

import json
import re
import unittest
from pathlib import Path

from spec_guard import PINNED_LINES, line_hash, spec_versions
from support import PY, ROOT, base_profile, judge
from test_a2 import UT_CALC
from test_pilot_fixes import ADD_NEG, Base, profile_with
from test_status import ALIGNMENT, StatusTestCase

from agent_ready.claims import skipped_lines, unsourced_claims
from agent_ready.verify import INPUTS_HINT, unittest_hint

ALIGN_SKILL = ROOT / "skills" / "agent-ready-align" / "SKILL.md"
README = ROOT / "README.md"
REFERENCE = ROOT / "docs" / "REFERENCE.md"
SPEC = ROOT / "docs" / "v2" / "SPEC.md"
HEDGE_EXAMPLE = "估计 3 秒，稳定低于 900 秒"


def reminded(text, root=None):
    return bool(unsourced_claims(text if text.endswith("\n") else text + "\n", root))


# ---------------------------------------------------------------- 1. hedges: the same clause

class A3HedgeClauseTest(unittest.TestCase):
    def test_a3_1_example_is_reminded_and_the_hedged_form_is_not(self):
        self.assertTrue(reminded(HEDGE_EXAMPLE + "。"))
        self.assertTrue(reminded("预计 8 分钟，默认层稳定低于 900 秒。"))
        self.assertTrue(reminded("预计：3 秒，稳定低于 900 秒。"))
        self.assertTrue(reminded("估计：3 秒，稳定低于 900 秒。"))
        self.assertTrue(reminded("1. 预计：3 秒，稳定低于 900 秒。"))
        self.assertTrue(reminded("预计：接口兼容，模块相互独立。"))
        self.assertFalse(reminded("预计：稳定低于 900 秒。"))
        self.assertFalse(reminded("1. 预计：稳定低于 900 秒。"))
        self.assertFalse(reminded("待证：3 秒，稳定低于 900 秒。"))
        self.assertFalse(reminded("稳定低于 900 秒（估计）。"))
        self.assertFalse(reminded("估计稳定低于 900 秒。"))

    def test_a3_1_skill_readme_and_reference_say_same_clause(self):
        for path in (ALIGN_SKILL, README, REFERENCE, SPEC):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertIn("同一分句", text)
                self.assertIn(HEDGE_EXAMPLE, text)
                self.assertNotIn("句子里写了“估计", text)
        self.assertLessEqual(len(README.read_text(encoding="utf-8").splitlines()), 120)


# ---------------------------------------------------------------- 2. SPEC guard reason

class A3SpecGuardReasonTest(unittest.TestCase):
    def test_a3_2_pinned_reason_names_the_knowledge_source_sentence(self):
        reasons = {(old, new): reason for old, new, reason in PINNED_LINES}
        reason = reasons[("bf0f032df4fcc7e6", "ce0a13ed32ff865d")]
        self.assertIn("知识出处", reason)
        self.assertNotIn("裁判层", reason)
        versions, message = spec_versions(ROOT)
        self.assertIsNone(message, message)
        old = next(line for _, text in versions for line in text.split("\n") if line_hash(line) == "bf0f032df4fcc7e6")
        new = next(line for _, text in versions for line in text.split("\n") if line_hash(line) == "ce0a13ed32ff865d")
        self.assertTrue(new.startswith(old.rstrip(" |")), "the pinned rewrite only appends")
        added = new[len(old.rstrip(" |")):]
        self.assertIn("知识出处", added)
        self.assertNotIn("裁判层", added)


# ---------------------------------------------------------------- 3. sources and English statements

class A3SourcesTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        import shutil
        self.root = Path(tempfile.mkdtemp(prefix="arv2-a3-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "tools").mkdir()
        (self.root / "docs").mkdir()
        (self.root / "docs" / "a.md").write_text("# a\n\n## 约束\n", encoding="utf-8")

    TABLE = (
        ("两种输出完全兼容，用 `--json/--text` 切换。", True),
        ("两种输出完全兼容，选项 `--format`。", True),
        ("两种输出完全兼容，见 `docs/a.md#约束`。", False),
        ("两种输出完全兼容，见 `docs/a.md#约束 和 例外`。", False),
        ("计算完全兼容，改在 `src/calc.py`。", False),
        ("计算完全兼容，改在 `src/calc.py:12`。", False),
        ("计算完全兼容，见提交 `3f9a2c1`。", False),
        ("计算完全兼容，收据 `rc-20261120T101500Z-1a2b3c4d`。", False),
        ("计算完全兼容，见 `https://example.invalid/x`。", False),
        ("计算完全兼容，见 `tools/`。", False),
        ("计算完全兼容，见 `nowhere/`。", True),
        ("计算完全兼容，见 `a#b`。", True),
        ("计算完全兼容，用 `merge-tool` 合并。", True),
        ("Run all tests before merging.", False),
        ("Audit all records before archiving.", False),
        ("Audit all records that are old.", False),
        ("Audit records before they are archived.", False),
        ("Audit records and never delete them.", False),
        ("Check that all logs are always retained.", False),
        ("Ensure outputs are always deterministic.", False),
        ("Always audit logs before shipping.", False),
        ("Re-audit all records before archiving.", False),
        ("Scrutinize all entries before release.", False),
        ("Always run the linter first.", False),
        ("Please never push on Fridays.", False),
        ("Users must always see the banner.", False),
        ("We want all exports in one folder.", False),
        ("All modules are independent.", True),
        ("The cache is always warm.", True),
        ("Build always passes.", True),
        ("Audit logs are always retained.", True),
        ("Audit logs and metrics are always retained.", True),
        ("Audit logs and metrics never expire.", True),
        ("Audit logs of failed runs are always retained.", True),
        ("Audit logs from failed runs are always retained.", True),
        ("Audit logs from failed runs never expire.", True),
        ("Audit logs that contain tokens never expire.", True),
        ("Audit logs that contain tokens retain all events.", True),
        ("Audit logs that contain tokens retained all events.", True),
        ("Audit logs that contain tokens passed all checks.", True),
        ("Audit logs that contain tokens kept all fields.", True),
        ("Audit logs that contain tokens copied all files.", True),
        ("Audit logs that contain tokens dropped all frames.", True),
        ("Audit logs that contain tokens capture all events.", True),
        ("Audit logs that contain tokens pass all checks.", True),
        ("Audit logs that contain all entries summarize them.", True),
        ("Audit logs that contain all entries summarized them.", True),
        ("Audit logs that contain all entries summarize it.", True),
        ("Audit logs that contain all entries pass them.", True),
        ("Audit logs that contain all entries kept them.", True),
        ("Audit logs that contain all entries expired.", True),
        ("Audit logs that contain all entries expired yesterday.", True),
        ("Audit logs that contain all entries failed recently.", True),
        ("Audit logs that contain all entries broke.", True),
        ("Build jobs that process all entries stopped responding.", True),
        ("Build jobs that process all entries stop responding.", True),
        ("Build jobs that process all entries started failing.", True),
        ("Build jobs that process all entries failed to finish.", True),
        ("Audit logs that contain all entries that failed validation are archived.", True),
        ("Audit logs that contain all entries that failed validation never expire.", True),
        ("Audit logs that contain all entries that failed validation.", False),
        ("Audit logs that contain all entries that never passed validation.", False),
        ("Audit logs that contain all entries reviewers rejected are archived.", True),
        ("Audit logs that contain all entries reviewers always reject.", False),
        ("Audit logs that keep entries always needed for triage.", False),
        ("Audit logs that keep entries always archived in S3.", False),
        ("Audit logs that keep entries always consulted for triage.", False),
        ("Audit logs that keep entries always available for triage.", False),
        ("Audit logs that keep entries always matching legacy formats.", False),
        ("Audit logs that keep entries always strictly archived for triage.", False),
        ("Audit logs that keep entries always needed for triage never expire.", True),
        ("Audit logs that keep entries always matching legacy formats never expire.", True),
        ("Keep files reviewers almost never touch.", False),
        ("Audit records CI servers always check.", False),
        ("Audit records CI servers always check never expire.", True),
        ("Keep files Alice and Bob always review.", False),
        ("Audit records Alice and Bob always review never expire.", True),
        ("Audit logs that contain tokens always retained all events.", True),
        ("Audit logs always needed for triage.", False),
        ("Audit logs always needed for triage never expire.", True),
        ("Audit logs that contain all entries retained metadata.", True),
        ("Audit logs that are archived have never expired.", True),
        ("Audit logs that are archived and have expired are always retained.", True),
        ("Audit logs that are archived and contain tokens retain all events.", True),
        ("Audit logs that were archived retained all events.", True),
        ("Audit logs that are old are always retained.", True),
        ("Audit logs that are archived and have never expired.", False),
        ("Audit logs that are archived and retain all events.", False),
        ("Audit logs that were archived and retained all events.", False),
        ("Audit logs that were archived and kept all tags.", False),
        ("Audit logs that fail to retain all events.", False),
        ("Audit logs that contain all build caches.", False),
        ("Audit logs that contain all archived entries.", False),
        ("Audit logs that contain all entries archived in storage.", False),
        ("Audit logs that contain all entries retained for review.", False),
        ("Audit logs that contain all build files it always reads.", False),
        ("Audit logs that contain all build files it always reads never expire.", True),
        ("Audit logs that never expire.", False),
        ("Audit records that are not always clean.", False),
        ("Keep records that users always need.", False),
        ("Keep files reviewers always request.", False),
        ("Keep files that reviewers always request.", False),
        ("Keep files reviewers never delete.", False),
        ("Keep files reviewers have always requested.", False),
        ("Keep files the reviewer always requests.", False),
        ("Keep files you always need.", False),
        ("Keep files all reviewers retain.", False),
        ("Keep data CI always needs.", False),
        ("Audit records reviewers always request.", False),
        ("Audit records reviewers always request never expire.", True),
        ("Build workers supervisors always contact never fail.", True),
        ("Build workers supervisors contact never fail.", True),
        ("Keep files supervisors always contact.", False),
        ("Audit records CI always checks.", False),
        ("Audit records Alice always checks.", False),
        ("Audit records that CI always checks.", False),
        ("Audit records CI always checks never expire.", True),
        ("Audit records Alice always checks never expire.", True),
        ("Audit records Alice contacts never fail.", True),
        ("Audit log CI always passes.", True),
        ("Audit records the team always checks never expire.", True),
        ("Audit records you always keep retained all fields.", True),
        ("Audit log owners always approve.", True),
        ("Build cache entries never expire.", True),
        ("Build files all pass validation.", True),
        ("Audit logs from all regions fail.", True),
        ("Audit logs that contain all entries ceased responding.", True),
        ("Audit logs that prove that all entries passed are retained.", True),
        ("Build workers that developers support but administrators never contact always finish.", True),
        ("Keep files always updated by reviewers.", False),
        ("Audit logs retain all events.", True),
        ("Audit logs retained all events.", True),
        ("Audit logs kept all fields.", True),
        ("Audit logs pass all checks.", True),
        ("Audit logs passed all checks.", True),
        ("Audit logs retained in all runs.", False),
        ("Make logs retain all events.", False),
        ("Cache entries in memory never expire.", True),
        ("Build artifacts are always reproducible.", True),
        ("Cache entries never expire.", True),
        ("Unclear specs always cause rework.", True),
        ("Set caches to never expire.", False),
        ("Audit records and then never delete them.", False),
        ("Check logs and ensure metrics never drop.", False),
        ("Run the suite, including all unit tests.", False),
        ("Run the suite, passing all options explicitly.", False),
        ("Run the suite, passing all unit tests explicitly.", False),
        ("Run the suite, caching all outputs locally.", False),
        ("Run the suite, for all targets.", False),
        ("Run the suite, for all nightly runs.", False),
        ("Run the suite, including all file changes.", False),
        ("Run the suite, including all hash matches.", False),
        ("Run the suite, avoiding all line breaks.", False),
        ("Run the suite, especially all smoke tests.", False),
        ("Run the suite, covering all edge cases that are slow.", False),
        ("Run the suite, and never skip smoke tests.", False),
        ("Run the suite, please, including all unit tests.", False),
        ("Run the suite, please, for all targets.", False),
        ("Before merging, run the suite, including all unit tests.", False),
        ("Run the suite, all unit tests pass.", True),
        ("Run the suite, both smoke tests pass all checks.", True),
        ("Run the suite, please, both smoke tests pass all checks.", True),
        ("Run the suite, and all unit tests pass.", True),
        ("Run the suite, caching all builds works.", True),
        ("Run the suite, caching all builds is always safe.", True),
        ("Run the suite, using all cores works.", True),
        ("Run the suite, using all cores breaks CI.", True),
        ("Run the suite, using all available memory saves time.", True),
        ("Run the suite, using all available memory breaks CI.", True),
        ("Run the suite, checking all files finds bugs.", True),
        ("Run the suite, including all unit tests passes.", True),
        ("Run the suite, everything passes all checks.", True),
        ("Run the suite, which always passes.", True),
        ("Run the suite: all unit tests pass.", True),
        ("All suites pass, including all unit tests.", True),
        ("All suites pass, please, including all unit tests.", True),
        ("Run the tests; the modules are independent.", True),
        ("Run all tests, the loader is fully compatible.", True),
        ("Run all tests, the cache is always warm.", True),
    )

    def test_a3_3_table(self):
        for sentence, expected in self.TABLE:
            with self.subTest(sentence=sentence):
                self.assertEqual(reminded(sentence, self.root), expected, unsourced_claims(sentence + "\n", self.root))

    def test_a3_3_directory_needs_the_repository(self):
        self.assertFalse(reminded("计算完全兼容，见 `tools/`。", self.root))
        self.assertTrue(reminded("计算完全兼容，见 `tools/`。", None))

    def test_a3_3_all_digit_commit_resolves_in_repository_and_plain_numbers_do_not(self):
        import hashlib
        import subprocess
        # Build a self-contained git repo containing a real all-digit commit and a real all-letter commit.
        repo = self.root / "gitrepo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        empty_tree = subprocess.run(["git", "-C", str(repo), "mktree"], input=b"",
                                    stdout=subprocess.PIPE, check=True).stdout.decode().strip()

        def make_commit(predicate):
            nonce = 0
            while True:
                body = (f"tree {empty_tree}\nauthor T <t@example.invalid> 1700000000 +0000\n"
                        f"committer T <t@example.invalid> 1700000000 +0000\n\ncase {nonce}\n").encode()
                sha = hashlib.sha1(f"commit {len(body)}\0".encode() + body).hexdigest()
                if predicate(sha[:7]):
                    got = subprocess.run(["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
                                         input=body, stdout=subprocess.PIPE, check=True).stdout.decode().strip()
                    self.assertEqual(got, sha)
                    return sha[:7], sha
                nonce += 1

        all_digits, _ = make_commit(lambda s: s.isdigit())
        all_letters, all_letters_full = make_commit(lambda s: s.isalpha())
        # A tag named like a date pointing to a commit must not pass as a commit SHA.
        subprocess.run(["git", "-C", str(repo), "update-ref", "refs/tags/20261120", all_letters_full], check=True)
        self.assertFalse(reminded(f"纸张格式完全兼容，见 `{all_digits}`。", repo))
        self.assertFalse(reminded(f"纸张格式完全兼容，见 {all_digits}。", repo))
        self.assertFalse(reminded(f"纸张格式完全兼容，见 `{all_letters}`。", repo))
        self.assertTrue(reminded("纸张格式完全兼容，见 `1234567`。", repo))
        self.assertTrue(reminded("日期 20261120，纸张格式完全兼容。", repo))
        self.assertTrue(reminded("日期 `20261120`，纸张格式完全兼容。", repo))
        self.assertTrue(reminded("体积稳定低于 1000000 字节。", repo))
        self.assertTrue(reminded("The build is always defaced.", repo))
        self.assertTrue(reminded(f"纸张格式完全兼容，见 `{all_digits}`。", self.root))
        self.assertTrue(reminded(f"纸张格式完全兼容，见 `{all_digits}`。", None))
        if (ROOT / ".git").exists():
            # `5924947` is the real all-digit commit of v2.0.0a2 in this repository.
            self.assertFalse(reminded("纸张格式完全兼容，见 `5924947`。", ROOT))


# ---------------------------------------------------------------- 4. unittest hint

WRAPPER = "#!/bin/sh\nexec {py} -m unittest discover -s app/tests -v\n"


class A3UnittestHintTest(Base):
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

    def test_a3_4_wrapper_script_gets_no_file_command(self):
        self.setup_tests(init=False)
        self.write("judge.sh", WRAPPER.format(py=PY))
        self.commit("wrapper")
        how = self.hint(self.run_cmd("sh judge.sh"))
        self.assertIn("包装脚本", how)
        self.assertIn("-v", how)
        self.assertIn("原样打出来", how)
        self.assertNotIn("test*.py", how)
        self.assertNotIn("`", how)
        self.assertNotIn("补上 __init__.py", how)

    def test_a3_4_root_start_never_suggests_init_for_dot(self):
        self.write("test_calc.py", UT_CALC)
        self.write("app/test_calc.py", "# same module name\n")
        self.commit("root tests and a duplicate module name")
        for cmd in (f"{PY} -m unittest discover -v", f"{PY} -m unittest discover -s . -v"):
            with self.subTest(cmd=cmd):
                how = self.hint(self.run_cmd(cmd))
                self.assertNotIn("给 . 补上", how)
                self.assertNotIn("test*.py", how)
                self.assertIn("同名", how)

    def directory_case(self, init):
        """The two a2 cases keep their command, and following it gives a receipt."""
        self.setup_tests(init=init)
        how = self.hint(self.run_cmd(f"{PY} -m unittest discover -s app/tests -v"))
        fixed = self.run_cmd(self.suggested(how))
        self.assertEqual(fixed["outcome"], "ran", fixed["pending"])
        self.assertEqual(fixed["result"]["passed"], ["app/tests/test_calc.py::TestCalc::test_add"])

    def test_a3_4_directory_with_init_still_works(self):
        self.directory_case(init=True)

    def test_a3_4_directory_without_init_still_works(self):
        self.directory_case(init=False)

    def test_a3_4_hint_text_without_repo(self):
        how = unittest_hint(None, None, "sh judge.sh")
        self.assertNotIn("test*.py", how)
        self.assertIn("包装脚本", how)
        how = unittest_hint(None, None, "python3 -m unittest discover -v")
        self.assertNotIn("补上 __init__.py", how)
        self.assertNotIn("test*.py", how)
        how = unittest_hint(None, None, "python3 -m unittest discover -s tests -p 'check_*.py' -v")
        self.assertIn("`python3 -m unittest -v tests/check_*.py`", how)


# ---------------------------------------------------------------- 5. owner's need and stop conditions

SKIP_DOC = """# 对齐单：导出升级　（任务号 T5，难度 standard，风险 reversible）

## 主人页
1. 我理解的需求：想要一个开关，永远记住上次的导出格式。
   导出要完全兼容旧文件。
2. 我的判断：能做，三种格式都能做完。
3. 做：加开关。

## 技术附页

### 4. 停手条件

1. 导出结果对不上：查到原因为止，要完全一致，不许拿手工命令顶替。
2. 旧文件读不出：停手，绝不改旧文件。

### 5. 预算

- 两个模块相互独立。
- 停手条件：
  - 一定不碰远端。
- 预算：一定在 1 小时内。

主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T5）
────────── 批准线（线下只追加交付说明）──────────
"""


class A3SkipPartsTest(unittest.TestCase):
    def test_a3_5_need_and_stop_conditions_are_skipped(self):
        hits = {hit["line"]: hit for hit in unsourced_claims(SKIP_DOC)}
        lines = SKIP_DOC.splitlines()
        reminded_lines = {lines[n - 1].strip() for n in hits}
        self.assertEqual(reminded_lines, {"2. 我的判断：能做，三种格式都能做完。", "- 两个模块相互独立。",
                                          "- 预算：一定在 1 小时内。"}, hits)

    def test_a3_5_ranges(self):
        lines = SKIP_DOC.splitlines()
        skipped = {lines[i] for i in skipped_lines(lines)}
        self.assertIn("1. 我理解的需求：想要一个开关，永远记住上次的导出格式。", skipped)
        self.assertIn("   导出要完全兼容旧文件。", skipped)
        self.assertNotIn("2. 我的判断：能做，三种格式都能做完。", skipped)
        self.assertIn("1. 导出结果对不上：查到原因为止，要完全一致，不许拿手工命令顶替。", skipped)
        self.assertNotIn("### 5. 预算", skipped)
        self.assertIn("  - 一定不碰远端。", skipped)
        self.assertNotIn("- 预算：一定在 1 小时内。", skipped)

    def test_a3_5_other_shapes(self):
        for text, expected in (
                ("- 我理解的需求：永远指向最新版。\n- 我的判断：都能做完。\n", ["都能"]),
                ("**我理解的需求**：永远指向最新版。\n\n这件事一定能做。\n", ["一定"]),
                ("## 停手条件\n\n- 一定先停。\n\n## 其他\n\n- 一定能做。\n", ["一定"]),
                ("停手条件：\n- 一定先停。\n\n这件事一定能做。\n", ["一定"]),
                ("1. 停手条件：碰到远端一定停。\n2. 判断：一定能做。\n", ["一定"]),
                ("```markdown\n### 停手条件\n```\n两个布局都能做完。\n", ["都能"]),
                ("> ### 停手条件\n> 一定先停。\n\n两个布局都能做完。\n", ["都能"]),
                ("> ### 停手条件\n两个布局都能做完。\n", ["都能"]),
                ("> > ### 停手条件\n两个布局都能做完。\n", ["都能"]),
                ("> ---\n两个布局都能做完。\n", ["都能"]),
                ("> ```\n> ### 停手条件\n> ```\n两个布局都能做完。\n", ["都能"]),
                ("> 示例\n>\n两个布局都能做完。\n", ["都能"]),
                ("> <!-- comment -->\n两个布局都能做完。\n", ["都能"]),
                ("> <!-- multi\n> line -->\n两个布局都能做完。\n", ["都能"]),
                ("> <!-- unclosed\n两个布局都能做完。\n", ["都能"]),
                ("> <div>\n> text\n两个布局都能做完。\n", ["都能"]),
                ("> -\n两个布局都能做完。\n", ["都能"]),
                ("> *\n两个布局都能做完。\n", ["都能"]),
                ("> 1.\n两个布局都能做完。\n", ["都能"]),
                ("> - # 停手条件\n两个布局都能做完。\n", ["都能"]),
                ("> - <!-- comment -->\n两个布局都能做完。\n", ["都能"]),
                ("> 标题\n> --\n两个布局都能做完。\n", ["都能"]),
                ("> [ref]: https://example.invalid\n两个布局都能做完。\n", ["都能"]),
                ("> [ref]:\n> https://example.invalid\n两个布局都能做完。\n", ["都能"]),
                ("> [ref]: https://example.invalid\n> \"title\"\n两个布局都能做完。\n", ["都能"]),
                ("> [a\\]b]: https://example.invalid\n两个布局都能做完。\n", ["都能"]),
                ("> [ref]: /url\n\"title\"\n两个布局都能做完。\n", ["都能"]),
                ("> [ref]: /url\n\"multi-line\ntitle\"\n两个布局都能做完。\n", ["都能"]),
                ("> > [ref]: /url\n> \"multi-line\n> title\"\n两个布局都能做完。\n", ["都能"]),
                ("> 1. a\n> 2. # 停手条件\n两个布局都能做完。\n", ["都能"]),
                ("> - 候选项\n> -\n两个布局都能做完。\n", ["都能"]),
                ("> - 候选项\n> *\n两个布局都能做完。\n", ["都能"]),
                ("> 1. 候选项\n> 2.\n两个布局都能做完。\n", ["都能"]),
                ("> - a\n>   - b\n> -\n两个布局都能做完。\n", ["都能"]),
                ("新版完全兼容\n===\n", []),
                ("停手条件\n---\n\n- 一定先停。\n\n其他\n---\n\n- 一定能做。\n", ["一定"]),
                ("第一行\n停手条件\n---\n\n- 一定先停。\n\n## 其他\n\n- 一定能做。\n", ["一定"]),
                ("> > <!-- unclosed\n> 引用段落\n两个布局都能做完。\n", []),
                ("> - <!-- unclosed\n> 引用段落\n两个布局都能做完。\n", []),
                ("> - ```\n> 引用段落\n两个布局都能做完。\n", []),
                ("> - 普通条目\n两个布局都能做完。\n", []),
                ("> <!-- comment -->\n> 普通引用段落\n两个布局都能做完。\n", []),
                ("> 普通引用段落\n两个布局都能做完。\n", []),
                ("### 停手条件\n\n```markdown\n### 示例标题\n```\n\n- 一定先停。\n\n### 预算\n\n- 一定能做。\n", ["一定"]),
                ("1. 我理解的需求：永远指向最新版。\n```\n示例\n```\n两个布局都能做完。\n", ["都能"]),
        ):
            with self.subTest(text=text):
                self.assertEqual([w for hit in unsourced_claims(text) for w in hit["words"]], expected,
                                 unsourced_claims(text))


class A3QuoteApprovalTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def test_a3_5_nested_quote_and_list_lazy_approval_example_keeps_q2_in_use(self):
        example = "主人批准：同意（2026-01-01T00:00Z，records/approvals.md#示例）"
        for idx, block in enumerate((
                f"> > <!-- unclosed\n> 批准行的写法，例如：\n{example}\n",
                f"> - <!-- unclosed\n> 批准行的写法，例如：\n{example}\n",
                f"> - ```\n> 批准行的写法，例如：\n{example}\n",
        ), start=1):
            task = f"TQ{idx}"
            with self.subTest(task=task, block=block):
                doc = ALIGNMENT.format(task=task, case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
                    "## 技术附页", block + "\n## 技术附页")
                self.task(task, doc=doc)
                q2 = self.status_report()["app"]["questions"]["Q2"]
                self.assertEqual(q2["level"], "在用", q2["notes"])

    def test_a3_5_multiline_link_ref_in_quote_does_not_swallow_following_approval_line(self):
        example = "主人批准：同意（2026-01-01T00:00Z，records/approvals.md#示例）"
        for idx, block in enumerate((
                f"> [ref]:\n> https://example.invalid\n{example}\n",
                f"> - 候选项\n> -\n{example}\n",
                f"> 1. 候选项\n> 2.\n{example}\n",
        ), start=1):
            task = f"TR{idx}"
            with self.subTest(task=task, block=block):
                doc = ALIGNMENT.format(task=task, case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
                    "## 技术附页", block + "\n## 技术附页")
                self.task(task, doc=doc)
                q2 = self.status_report()["app"]["questions"]["Q2"]
                self.assertEqual(q2["level"], "有", q2["notes"])
                self.assertIn("不止一行", " ".join(q2["notes"]))


# ---------------------------------------------------------------- 6. counting rule; 7. F5 hint

COUNT_DOC = """# 对齐单：{task}　（任务号 {task}，难度 standard，风险 reversible）

## 主人页
1. 我理解的需求：负数相加要对。
2. 我的判断：能做，依据 `docs/CONSTRAINTS.md#只用标准库`。这次改动完全兼容。

## 技术附页
- 验收表：| # | 条目 | 组件 | 判法 |
| 1 | 负数加法 | app | 机器：`{case}` |

主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#{task}）
────────── 批准线（线下只追加交付说明）──────────

# 交付：{task}
1. 每条验收：机器判：负数加法 过，`{case}`
"""


class A3CountTest(StatusTestCase):
    def test_a3_6_count_rule_in_text_and_json(self):
        self.write_profile(commit=True)
        self.task("T1", doc=COUNT_DOC.format(task="T1", case=ADD_NEG))
        self.task("T2", doc=COUNT_DOC.format(task="T2", case=ADD_NEG))
        # A draft that the ledger does not name and a routine task's note are not counted.
        self.write("records/T1_DRAFT.md", COUNT_DOC.format(task="T1", case=ADD_NEG))
        self.write("records/T3.md", COUNT_DOC.format(task="T3", case=ADD_NEG))
        self.record("align", "--task", "T3", "--components", "app", "--difficulty", "routine", "--risk",
                    "reversible", "--owner-minutes", "0", "--outcome", "started", "--at", "2026-11-20T12:00:00Z")
        self.record("start", "--task", "T3", "--alignment-ref", "inline", "--base-ref", "HEAD",
                    "--at", "2026-11-20T12:05:00Z")
        data = self.cli_json("status", expect=None)
        self.assertEqual([(c["task"], c["file"]) for c in data["alignment_claims"]],
                         [("T1", "records/T1.md"), ("T2", "records/T2.md")])
        self.assertEqual(data["alignment_claims_scanned"], ["records/T1.md", "records/T2.md"])
        _, out, _ = self.cli("status")
        self.assertIn("对齐单里没写出处的定论（2 条", out)
        self.assertIn("口径：数的是账上 2 份非 inline 任务的对齐单", out)
        spec = SPEC.read_text(encoding="utf-8")
        self.assertIn("计数口径", spec)

    def test_a3_6_normalized_path_deduplicates_same_record_file(self):
        self.write_profile(commit=True)
        self.task("T1", doc=COUNT_DOC.format(task="T1", case=ADD_NEG))
        self.record("align", "--task", "T2", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T12:00:00Z")
        self.record("start", "--task", "T2", "--alignment-ref", "records/./T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T12:05:00Z")
        data = self.cli_json("status", expect=None)
        self.assertEqual(data["alignment_claims_scanned"], ["records/T1.md"])
        self.assertEqual([(c["task"], c["file"]) for c in data["alignment_claims"]], [("T1", "records/T1.md")])
        _, out, _ = self.cli("status")
        self.assertIn("对齐单里没写出处的定论（1 条", out)
        self.assertIn("口径：数的是账上 1 份非 inline 任务的对齐单", out)
        _, rep, _ = self.cli("status", "--report")
        self.assertIn("对齐单里没写出处的定论（1 条", rep)

    def test_a3_6_unreadable_parent_traversal_does_not_shadow_readable_record(self):
        self.write_profile(commit=True)
        (self.root / "records" / "sub").mkdir(parents=True, exist_ok=True)
        self.write("records/A.md", COUNT_DOC.format(task="T2", case=ADD_NEG))
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T12:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/sub/../A.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T12:05:00Z")
        self.record("align", "--task", "T2", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T12:10:00Z")
        self.record("start", "--task", "T2", "--alignment-ref", "records/A.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T12:15:00Z")
        (self.root / "records" / "sub").rmdir()
        data = self.cli_json("status", expect=None)
        self.assertEqual(data["alignment_claims_scanned"], ["records/A.md"])
        self.assertEqual([(c["task"], c["file"]) for c in data["alignment_claims"]], [("T2", "records/A.md")])
        _, out, _ = self.cli("status")
        self.assertIn("对齐单里没写出处的定论（1 条", out)
        self.assertIn("口径：数的是账上 1 份非 inline 任务的对齐单", out)
        _, rep, _ = self.cli("status", "--report")
        self.assertIn("对齐单里没写出处的定论（1 条", rep)

    def test_a3_6_english_past_pronoun_and_zero_relative_pairs_through_cli(self):
        self.write_profile(commit=True)
        doc = """# 对齐单：T1　（任务号 T1，难度 standard，风险 reversible）

## 主人页
1. 我理解的需求：保留审计记录。
2. 我的判断：
   - Audit logs that contain tokens retained all events.
   - Audit logs that contain all entries summarize them.
   - Keep files reviewers always request.
   - Keep files that reviewers always request.
   - Audit records reviewers always request never expire.
   - Build workers supervisors always contact never fail.
   - Audit records CI always checks.
   - Audit records Alice always checks.
   - Audit logs that contain all entries expired yesterday.
   - Build jobs that process all entries stopped responding.
   - Audit logs that contain all entries that failed validation are archived.
   - Audit logs that contain all entries that failed validation.
   - Audit logs that keep entries always needed for triage.
   - Audit logs that keep entries always needed for triage never expire.

## 技术附页
- 验收表：| # | 条目 | 组件 | 判法 |
| 1 | 负数加法 | app | 机器：`{case}` |

主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）
────────── 批准线（线下只追加交付说明）──────────
""".format(case=ADD_NEG)
        self.task("T1", doc=doc)
        data = self.cli_json("status", expect=None)
        texts = [c["text"] for c in data["alignment_claims"]]
        self.assertEqual(texts, [
            "- Audit logs that contain tokens retained all events.",
            "- Audit logs that contain all entries summarize them.",
            "- Audit records reviewers always request never expire.",
            "- Build workers supervisors always contact never fail.",
            "- Audit logs that contain all entries expired yesterday.",
            "- Build jobs that process all entries stopped responding.",
            "- Audit logs that contain all entries that failed validation are archived.",
            "- Audit logs that keep entries always needed for triage never expire.",
        ])
        _, out, _ = self.cli("status")
        self.assertIn("对齐单里没写出处的定论（8 条", out)
        _, rep, _ = self.cli("status", "--report")
        self.assertIn("对齐单里没写出处的定论（8 条", rep)

    def test_a3_6_deeply_nested_relative_clause_never_hits_recursion_error(self):
        self.write_profile(commit=True)
        deep_chain = "Audit logs" + (" that contain entries" * 1000) + " that contain all entries are archived."
        doc = """# 对齐单：T1　（任务号 T1，难度 standard，风险 reversible）

## 主人页
1. 我理解的需求：保留审计记录。
2. 我的判断：
   - {deep_chain}

## 技术附页
- 验收表：| # | 条目 | 组件 | 判法 |
| 1 | 负数加法 | app | 机器：`{case}` |

主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）
────────── 批准线（线下只追加交付说明）──────────
""".format(deep_chain=deep_chain, case=ADD_NEG)
        self.task("T1", doc=doc)
        data = self.cli_json("status", expect=None)
        self.assertEqual(len(data["alignment_claims"]), 1)
        code, out, err = self.cli("status", expect=None)
        self.assertIn("对齐单里没写出处的定论（1 条", out, err)
        _, rep, _ = self.cli("status", "--report")
        self.assertIn("对齐单里没写出处的定论（1 条", rep)


class A3InputsHintTest(Base):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.verify(expect=0)

    def notes(self):
        return self.q3()["notes"]

    def hinted(self):
        return any(INPUTS_HINT in note for note in self.notes())

    def test_a3_7_outside_change_hints_with_an_example(self):
        self.write("tools/helper.py", "print('changed')\n")
        self.commit("only outside the component")
        notes = self.notes()
        self.assertTrue(any("提交变了" in note for note in notes), notes)
        hint = next(note for note in notes if INPUTS_HINT in note)
        self.assertIn('"inputs": ["app/"]', hint)
        self.assertIn("judge", hint)
        self.assertNotIn("只有这些路径变了才作废", hint)
        self.assertIn("以外的文件并提交不再让收据作废", hint)
        self.assertEqual(self.q3()["level"], "有")

    def test_a3_7_component_change_or_dirty_edit_gives_no_hint(self):
        self.write("app/calc.py", (self.root / "app/calc.py").read_text(encoding="utf-8") + "\n# note\n")
        self.commit("inside the component")
        self.assertFalse(self.hinted(), self.notes())

    def test_a3_7_uncommitted_component_edit_gives_no_hint(self):
        self.write("tools/helper.py", "print('changed')\n")
        self.commit("only outside the component")
        self.write("app/calc.py", (self.root / "app/calc.py").read_text(encoding="utf-8") + "\n# dirty\n")
        self.assertFalse(self.hinted(), self.notes())

    def test_a3_7_registered_inputs_keep_the_receipt_and_no_hint(self):
        self.write_profile(profile_with(inputs=["app/"]), commit=True)
        self.verify(expect=0)
        self.write("tools/helper.py", "print('changed')\n")
        self.commit("only outside the component")
        self.assertEqual(self.q3()["level"], "在用", self.notes())
        self.assertFalse(self.hinted(), self.notes())

    def test_a3_7_profile_change_gives_no_hint(self):
        data = base_profile()
        data["components"][0]["judge"] = judge(timeout_s=61)
        self.write_profile(data, commit=True)
        self.assertFalse(self.hinted(), self.notes())


if __name__ == "__main__":
    unittest.main()
