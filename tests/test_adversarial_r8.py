"""Regression tests for the r7 check review (Sol, impl_r7_review_sol), impl r8.

Named `test_adv_r8_<item>_...` after the r8 brief's items 1-6. Normal-use controls are marked; the five
extra normal-use scenarios are test_normal_use.py 11-15. Written and run against 1f1ea3e first.
"""

import json
import shutil
from pathlib import Path
from unittest import mock

from support import CALC_BUGGY, CALC_FIXED, PY, RepoTestCase, base_profile, judge
from test_status import ADD_NEG, ALIGNMENT, StatusTestCase

from agent_ready import docs
from agent_ready.state import parse_time

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
APPROVAL = "主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）"


class R8Case(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def flow(self, doc, task="T1", source_file="records/approvals.md", source_text=None):
        self.write(f"records/{task}.md", doc)
        self.write(source_file, source_text or f"# 批准记录\n\n## {task}\n\n- {task} 2026-11-20T09:00:00Z 决定：同意（主人同意了）\n")
        self.record("align", "--task", task, "--components", "app", "--difficulty", "standard", "--risk", "reversible",
                    "--owner-minutes", "5", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", task, "--alignment-ref", f"records/{task}.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        self.record("deliver", "--task", task, "--delivery-note-ref", f"records/{task}.md#交付：{task}", "--head-ref",
                    "HEAD", "--at", "2026-11-20T11:00:00Z")

    def q(self, key):
        return self.status_report()["app"]["questions"][key]


def alignment(**kw):
    return ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z", **kw)


# ---------------------------------------------------------------- item 1: indented ATX headings

class R8HeadingTest(R8Case):
    def test_adv_r8_1_indented_atx_heading_ends_the_brief_section(self):
        # normal use must pass: two leading spaces still make an ATX heading (CommonMark: 0-3 spaces)
        self.write("docs/BRIEF.md", f"# 简报\n\n## 验收\n\n| # | 条目 | 组件 | 判法 |\n| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |\n")
        self.flow(alignment().replace(f"- 验收表：| # | 条目 | 组件 | 判法 |\n| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |",
                                      "- 验收表：见 `docs/BRIEF.md#验收`"))
        self.verify(expect=0)
        with (self.root / "docs/BRIEF.md").open("a", encoding="utf-8") as stream:
            stream.write("\n  ## 发布记录\n\nv1 已发布。\n")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])
        self.assertEqual(self.q("Q3")["level"], "在用", self.q("Q3")["notes"])

    def test_adv_r8_1_heading_rule_is_zero_to_three_spaces(self):
        text = "# 文件\n\n## 甲\n\n正文\n\n   ## 乙\n\n乙的正文\n\n    ## 不是标题\n"
        self.assertEqual(docs.section_text(text, "x.md", "甲").strip(), "正文")
        self.assertIn("乙的正文", docs.section_text(text, "x.md", "乙"))
        self.assertIsNone(docs.section_text(text, "x.md", "不是标题"))


# ---------------------------------------------------------------- item 2: brackets and commas in the source

class R8ApprovalSourceTest(R8Case):
    def test_adv_r8_2_full_width_brackets_and_comma_in_the_source(self):
        # normal use must pass: the align skill's sample shape
        source = "records/owner.md#SIGN-47（首批，移动端）"
        self.flow(alignment().replace(APPROVAL, f"主人批准：同意（2026-11-20T09:00:00Z，{source}）"),
                  source_file="records/owner.md",
                  source_text="# 签字\n\n## SIGN-47（首批，移动端）\n\n- T1 2026-11-20T09:00:00Z 决定：同意（主人签字）\n")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r8_2_half_width_brackets_and_comma_in_the_source(self):
        # normal use must pass
        source = "records/owner.md#SIGN-48 (first, mobile)"
        self.flow(alignment().replace(APPROVAL, f"主人批准：同意(2026-11-20T09:00:00Z, {source})"),
                  source_file="records/owner.md",
                  source_text="# 签字\n\n## SIGN-48 (first, mobile)\n\n- T1 2026-11-20T09:00:00Z 决定：同意（主人签字）\n")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r8_2_split_is_the_last_comma_at_depth_zero(self):
        entry = docs.approvals("主人批准：同意（2026-11-20T09:00:00,5Z，records/a.md#X（甲，乙））\n")["first"]
        self.assertEqual(entry["source"], "records/a.md#X（甲，乙）")
        self.assertEqual(entry["time"], parse_time("2026-11-20T09:00:00.5Z"))


# ---------------------------------------------------------------- item 3: fixtures and `cannot import name`

REPLAY = '''import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
product, marker, polarity, prefix, code, current, full = open(
    os.path.join(here, "replay", "mode.txt"), encoding="utf-8").read().strip().split("|")
text = open(os.path.join(here, "..", "..", product), encoding="utf-8").read()  # product is repo-relative
if (marker in text) == (polarity == "present"):
    name, rc = prefix, int(code)
elif os.environ.get("AGENT_READY_CASE"):
    name, rc = current, 0
else:
    name, rc = full, 0
sys.stdout.write(open(os.path.join(here, "replay", name + ".txt"), encoding="utf-8").read())
sys.exit(rc)
'''


class R8InjectionTest(RepoTestCase):
    def prepare(self, mode, fixtures, sources, before, after, case):
        """Replay real pytest output: `mode` = product|marker|present-or-absent|prefix|code|current|full."""
        replay = self.root / "app/tests/replay"
        replay.mkdir(parents=True)
        for name in fixtures:
            shutil.copyfile(FIXTURES / f"{name}.txt", replay / f"{name}.txt")
        (replay / "mode.txt").write_text(mode + "\n", encoding="utf-8")
        self.write("app/tests/replay.py", REPLAY)
        for source, target in sources:
            self.write(target, (FIXTURES / source).read_text(encoding="utf-8"))
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd=f"{PY} app/tests/replay.py")
        self.write_profile(data)
        self.write("app/calc.py", before)
        self.commit("before")
        self.write("app/calc.py", after)
        fix = self.commit("fix")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")
        defect = self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", case, "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        _, out, err = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json")
        return json.loads(out) if out.strip() else {"outcome": None, "reason": err}

    def test_adv_r8_3_cannot_import_name_in_a_fixture_is_pending_with_the_manual_hint(self):
        receipt = self.prepare("app/calc.py|def newer|absent|newer_fixture_import_rA|1|newer_pass_rA|newer_pass_rA",
                               ("newer_fixture_import_rA", "newer_pass_rA"),
                               (("source_test_newer.py.txt", "app/tests/test_newer.py"),),
                               CALC_FIXED, CALC_FIXED + "\n\ndef newer(x):\n    return x + 1\n",
                               "app/tests/test_newer.py::test_newer")
        # Since r10 the tool never decides an interface change itself: pending, with the manual way forward.
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertIn("工具不自动认定接口变化", receipt["reason"])
        how = " ".join(p.get("how", "") for p in receipt.get("pending") or [])
        for words in ("--not-applicable", "--evidence", "--by", "换一条缺陷样本"):
            self.assertIn(words, how)
        self.assertIn("错误类型 ImportError", receipt["reason"])

    def test_adv_r8_3_other_fixture_errors_stay_pending_and_say_what_next(self):
        receipt = self.prepare("app/calc.py|a - b|present|negative_fixture_error_rA|1|negative_pass_rA|calc_rA",
                               ("negative_fixture_error_rA", "negative_pass_rA", "calc_rA"),
                               (("source_test_calc.py.txt", "app/tests/test_calc.py"),),
                               CALC_BUGGY, CALC_FIXED, "app/tests/test_calc.py::test_negative")
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        hint = receipt.get("reason", "") + " ".join(p.get("how", "") for p in receipt.get("pending") or [])
        for words in ("RuntimeError", "--not-applicable", "--evidence", "--by", "换一条缺陷样本"):
            self.assertIn(words, hint)


# ---------------------------------------------------------------- items 4-6: hardening

class R8HardeningTest(R8Case):
    def test_adv_r8_4_delivery_note_above_the_separator_is_pending(self):
        doc = alignment()
        head, delivery = doc.split("────────── 批准线（线下只追加交付说明）──────────")
        doc = head.replace(APPROVAL, delivery.strip() + "\n\n" + APPROVAL) + "────────── 批准线（线下只追加交付说明）──────────\n"
        self.flow(doc)
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("批准线以下" in p["reason"] for p in report["pending"]), report["pending"])

    def test_adv_r8_5_routine_cannot_plan_hitl(self):
        code, _, err = self.record("align", "--task", "R1", "--components", "app", "--difficulty", "routine", "--risk",
                                   "reversible", "--owner-minutes", "1", "--outcome", "started", "--hitl-plan", "试用=0",
                                   expect=None)
        self.assertEqual(code, 2, err)
        self.assertIn("两层", err)

    def test_adv_r8_5_routine_cannot_record_planned_hitl(self):
        self.record("align", "--task", "R1", "--components", "app", "--difficulty", "routine", "--risk", "reversible",
                    "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "R1", "--alignment-ref", "inline", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        code, _, err = self.record("contact", "--task", "R1", "--components", "app", "--cause", "planned-hitl", "--q",
                                   "Q2", "--summary", "s", "--evidence-ref", "e", "--answer-source", "a",
                                   "--owner-minutes", "1", "--hitl-item", "试用", expect=None)
        self.assertEqual(code, 2, err)
        self.assertIn("两层", err)

    def test_adv_r8_6_approval_source_is_read_once(self):
        self.flow(alignment())
        original = docs.read_pointer
        calls = []

        def counting(root, pointer):
            calls.append(pointer)
            return original(root, pointer)
        with mock.patch.object(docs, "read_pointer", counting):
            line, problem = docs.approval_record(self.root, "records/approvals.md#T1", "T1",
                                                 parse_time("2026-11-20T09:00:00Z"))
        self.assertIsNone(problem)
        self.assertEqual(len(calls), 1, calls)
