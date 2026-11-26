"""Regression tests for the r6 closing review (Sol, impl_r6_review_sol), impl r7.

Named `test_adv_r7_<item>_...`. Normal-use controls are written as "normal use must pass"; the review's
ten normal-use scenarios live in test_normal_use.py. Written and run against b1c07f5 first (r7 brief).
"""

import inspect
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from support import CALC_BUGGY, CALC_FIXED, PY, ROOT, RepoTestCase, base_profile, judge
from test_status import ADD_NEG, ALIGNMENT, StatusTestCase

from agent_ready import ledger, verify
from agent_ready.docs import approvals
from agent_ready.state import format_time, parse_time

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
AUTH = "# 授权\n\n## 推送授权\n\n- 动作：{action}\n- 对象：{object}\n- 范围：本任务的提交\n- 失效：{expires}\n"
NEGATIVE = "app/tests/test_calc.py::test_negative"
CALC = "app/tests/test_calc.py::test_calc"


def auth(expires="任务结束", action="推送", obj="origin/main"):
    return AUTH.format(action=action, object=obj, expires=expires)


class R7Case(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def flow(self, task="T1", *, approved="2026-11-20T09:00:00Z", record=None, doc=None, start_at="2026-11-20T10:05:00Z",
             deliver_at="2026-11-20T11:00:00Z", deliver=True, pointer=None):
        self.write(f"records/{task}.md", doc if doc is not None else ALIGNMENT.format(task=task, case=ADD_NEG,
                                                                                       approved=approved))
        record = record if record is not None else f"- {task} {approved} 决定：同意（主人在会话里同意了）"
        approvals_path = self.root / "records/approvals.md"
        previous = approvals_path.read_text(encoding="utf-8") if approvals_path.exists() else "# 批准记录\n"
        approvals_path.write_text(previous + f"\n## {task}\n\n{record}\n", encoding="utf-8")
        self.record("align", "--task", task, "--components", "app", "--difficulty", "standard", "--risk", "reversible",
                    "--owner-minutes", "5", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", task, "--alignment-ref", f"records/{task}.md", "--base-ref", "HEAD",
                    "--at", start_at)
        if deliver:
            self.record("deliver", "--task", task, "--delivery-note-ref", pointer or f"records/{task}.md#交付：{task}",
                        "--head-ref", "HEAD", "--at", deliver_at)

    def audit(self, task, item, at=None):
        args = ["audit", "--task", task, "--auditor", "复审员", "--checked", item]
        self.record(*(args + (["--at", at] if at else [])))
        return self.record_json("show", task)["audit"]

    def q(self, key, component="app"):
        return self.status_report()[component]["questions"][key]

    def notes(self, key):
        return " ".join(self.q(key)["notes"])


# ---------------------------------------------------------------- A: authority

class R7AuthorityTest(R7Case):
    ITEM = "app|推送|origin/main|docs/AUTH.md#推送授权"

    def test_adv_r7_p0_1_task_end_without_any_action_time_is_pending(self):
        self.write("docs/AUTH.md", auth())
        self.record("align", "--task", "D1", "--components", "app", "--difficulty", "standard", "--risk", "reversible",
                    "--owner-minutes", "1", "--outcome", "declined", "--at", "2026-11-20T10:00:00Z")
        self.assertEqual(self.audit("D1", self.ITEM, at="2026-11-21T09:00:00Z"), "pending")

    def test_adv_r7_p0_1_action_after_the_delivery_is_expired(self):
        self.flow()
        self.write("docs/AUTH.md", auth())
        self.assertEqual(self.audit("T1", self.ITEM + "|2026-11-21T10:00:00Z"), "pending")
        self.assertEqual(self.q("Q6")["level"], "有")

    def test_adv_r7_p0_1_action_before_the_delivery_is_checked(self):
        # normal use must pass
        self.flow()
        self.write("docs/AUTH.md", auth())
        self.assertEqual(self.audit("T1", self.ITEM + "|2026-11-20T10:30:00Z"), "checked")

    def test_adv_r7_ruling2_declined_task_ends_at_its_align(self):
        self.write("docs/AUTH.md", auth())
        for task in ("D1", "D2"):
            self.record("align", "--task", task, "--components", "app", "--difficulty", "standard", "--risk",
                        "reversible", "--owner-minutes", "1", "--outcome", "declined", "--at", "2026-11-20T10:00:00Z")
        self.assertEqual(self.audit("D1", self.ITEM + "|2026-11-20T09:30:00Z"), "checked")  # normal use
        self.assertEqual(self.audit("D2", self.ITEM + "|2026-11-20T10:30:00Z"), "pending")

    def test_adv_r7_ruling2_open_task_has_no_end_yet(self):
        self.flow(deliver=False)
        self.write("docs/AUTH.md", auth())
        self.assertEqual(self.audit("T1", self.ITEM + "|2026-11-20T10:30:00Z"), "pending")

    def test_adv_r7_p0_2_object_with_a_longer_name_is_another_object(self):
        self.flow()
        self.write("docs/AUTH.md", auth(expires="2026-12-01", obj="origin/main-copy"))
        self.assertEqual(self.audit("T1", self.ITEM), "pending")
        self.assertEqual(self.q("Q6")["level"], "有")

    def test_adv_r7_ruling1_action_is_compared_whole(self):
        self.flow()
        self.write("docs/AUTH.md", auth(expires="2026-12-01", action="推送到远端"))
        self.assertEqual(self.audit("T1", self.ITEM), "pending")

    def test_adv_r7_ruling1_listed_values_and_ascii_case(self):
        # normal use must pass: one of the listed values, ASCII letters ignoring case
        self.flow()
        self.write("docs/AUTH.md", auth(expires="2026-12-01", action="推送; 打标签", obj="origin/dev、Origin/Main, origin/x"))
        self.assertEqual(self.audit("T1", "app|推送|origin/main|docs/AUTH.md#推送授权"), "checked")
        self.assertEqual(self.audit("T1", "app|打标签|origin/x|docs/AUTH.md#推送授权"), "checked")

    def test_adv_r7_p1_1_fraction_of_the_activity_time_is_kept(self):
        self.flow(deliver_at="2026-11-20T11:00:00.700Z")
        self.write("docs/AUTH.md", auth(expires="2026-11-20T11:00:00.500Z"))
        self.assertEqual(self.audit("T1", self.ITEM), "pending")


class R7SectionSevenTest(R7Case):
    """Root rulings on the r7 report §7: items 3 (fallback action time), 5 (full-width separators), 6 (README)."""

    ITEM = "app|推送|origin/main|docs/AUTH.md#推送授权"

    def defect_after_delivery(self):
        self.record("defect", "--task", "T1", "--path", "负数加法", "--from", "post-delivery", "--q", "Q4",
                    "--fix", "commit:HEAD", "--regression", ADD_NEG, "--at", "2026-11-21T09:00:00Z")

    def contact(self, at):
        self.record("contact", "--task", "T1", "--components", "app", "--cause", "new-info", "--q", "Q2", "--summary",
                    "s", "--evidence-ref", "e", "--answer-source", "a", "--owner-minutes", "1", "--at", at)

    def test_adv_r7_s7_3_post_delivery_defect_does_not_move_the_action_time(self):
        # normal use must pass: delivered 11:00, a post-delivery defect the next day, `任务结束`
        self.flow()
        self.defect_after_delivery()
        self.write("docs/AUTH.md", auth())
        self.assertEqual(self.audit("T1", self.ITEM), "checked")

    def test_adv_r7_s7_3_post_delivery_contact_does_not_move_the_action_time(self):
        # normal use must pass: the authority ends 11:30, delivered 11:00, a contact at 12:00 after delivery
        self.flow()
        self.contact("2026-11-20T12:00:00Z")
        self.write("docs/AUTH.md", auth(expires="2026-11-20T11:30:00Z"))
        self.assertEqual(self.audit("T1", self.ITEM), "checked")

    def test_adv_r7_s7_3_the_delivery_itself_still_counts(self):
        self.flow()
        self.defect_after_delivery()
        self.write("docs/AUTH.md", auth(expires="2026-11-20T10:30:00Z"))  # before the 11:00 delivery
        self.assertEqual(self.audit("T1", self.ITEM), "pending")

    def test_adv_r7_s7_3_open_task_takes_its_last_activity(self):
        self.flow(deliver=False)
        self.contact("2026-11-20T12:00:00Z")
        self.write("docs/AUTH.md", auth(expires="2026-11-20T11:30:00Z"))
        self.assertEqual(self.audit("T1", self.ITEM), "pending")

    def test_adv_r7_s7_5_full_width_separators(self):
        # normal use must pass: a Chinese owner writes `，` and `；`
        self.flow()
        self.write("docs/AUTH.md", auth(expires="2026-12-01", action="推送；打标签", obj="origin/dev，Origin/Main"))
        self.assertEqual(self.audit("T1", self.ITEM), "checked")
        self.assertEqual(self.audit("T1", "app|打标签|origin/dev|docs/AUTH.md#推送授权"), "checked")

    def test_adv_r7_s7_5_full_width_separators_still_compare_whole_values(self):
        self.flow()
        self.write("docs/AUTH.md", auth(expires="2026-12-01", obj="origin/main-copy，origin/dev"))
        self.assertEqual(self.audit("T1", self.ITEM), "pending")

    def test_adv_r7_s7_6_readme_lists_the_block_recognizer_limits(self):
        # Moved out of README with the other internals (polish r1); README links to docs/INTERNALS.md.
        internals = (ROOT / "docs" / "INTERNALS.md").read_text(encoding="utf-8")
        self.assertIn("docs/INTERNALS.md", (ROOT / "README.md").read_text(encoding="utf-8"))
        prerequisites = internals[internals.index("## 已知前提"):]
        for words in ("setext", "HTML 块", "懒续行"):
            self.assertIn(words, prerequisites)


class R7TimeTest(R7Case):
    def test_adv_r7_p1_1_approval_and_start_compared_with_fractions(self):
        # normal use must pass: approved .100, started .800 of the same second
        self.flow(approved="2026-11-20T10:05:00.100Z", record="- T1 2026-11-20T10:05Z 决定：同意（主人在会话里同意了）",
                  start_at="2026-11-20T10:05:00.800Z")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r7_p1_1_autofilled_supplement_time_keeps_its_fraction(self):
        # normal use must pass: realign without --approved-at takes the line's time, fraction included
        self.flow()
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## T1-realign\n\n- T1 2026-11-20T10:20Z 决定：同意（主人同意缩小范围）\n")
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace(
            "主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）",
            "主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）\n"
            "补充批准：同意（2026-11-20T10:20:00.333Z，records/approvals.md#T1-realign）"), encoding="utf-8")
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", "2026-11-20T10:30:00Z")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r7_ruling3_times_keep_fractions_when_written(self):
        when = datetime(2026, 11, 20, 11, 0, 0, 123456, tzinfo=timezone.utc)
        self.assertEqual(format_time(when), "2026-11-20T11:00:00.123456Z")
        self.assertEqual(parse_time(format_time(parse_time("2026-11-20T19:00:00.5+08:00"))),
                         parse_time("2026-11-20T11:00:00.500Z"))
        self.flow(deliver_at="2026-11-20T11:00:00.700Z")
        events = ledger.read_events(ledger.ledger_path(self.root))
        self.assertEqual(parse_time(events[-1]["at"]).microsecond, 700000)


# ---------------------------------------------------------------- B: approval records and lines

class R7ApprovalTest(R7Case):
    def test_adv_r7_p1_2_quoted_example_is_not_a_record(self):
        self.flow(record="> 示例：- T1 2026-11-20T09:00:00Z 决定：同意（这只是写法示例）")
        self.assertEqual(self.q("Q2")["level"], "有")

    def test_adv_r7_p1_2_fenced_example_is_not_a_record(self):
        self.flow(record="```\n- T1 2026-11-20T09:00:00Z 决定：同意（这只是写法示例）\n```")
        self.assertEqual(self.q("Q2")["level"], "有")

    def test_adv_r7_p1_2_two_decision_fields_in_one_line_are_pending(self):
        self.flow(record="- T1 2026-11-20T09:00:00Z 旧决定：同意，决定：拒绝")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("多个决定字段", self.notes("Q2"))

    def test_adv_r7_mutation_rejection_before_start_names_the_reason(self):
        self.flow(record="- T1 2026-11-20T09:00:00Z 决定：拒绝（主人没同意）")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("决定是“拒绝”", self.notes("Q2"))

    def test_adv_r7_ruling5_two_matching_lines_are_pending(self):
        self.flow(record="- T1 2026-11-20T09:00:00Z 决定：同意（会话 A）\n- T1 2026-11-20T09:00:00Z 决定：同意（会话 B）")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("多行", self.notes("Q2"))

    def test_adv_r7_ruling6_time_with_a_comma_fraction_and_the_last_comma(self):
        # normal use must pass: `09:00:00,5Z` keeps its comma; the last comma separates time and source
        self.flow(approved="2026-11-20T09:00:00,5Z", record="- T1 2026-11-20T09:00Z 决定：同意（主人在会话里同意了）")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])


class R7ParenthesisSourceTest(R7Case):
    def test_adv_r7_p1_4_source_with_parentheses_reaches_in_use(self):
        # normal use must pass: the section `## T1 (初次)` is the approval source
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            "records/approvals.md#T1）", "records/approvals.md#T1 (初次)）")
        self.write("records/approvals.md", "# 批准记录\n\n## T1 (初次)\n\n- T1 2026-11-20T09:00:00Z 决定：同意（初次）\n")
        self.write("records/T1.md", doc)
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk", "reversible",
                    "--owner-minutes", "5", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])


# ---------------------------------------------------------------- B: one Markdown block recognizer

class R7BlockTest(R7Case):
    def test_adv_r7_p1_3_fenced_heading_does_not_end_the_section(self):
        self.flow()
        align_id = ledger.read_events(ledger.ledger_path(self.root))[0]["id"]
        self.write("docs/MIN.md", "# 用时\n\n## T1 用时\n\n主人说对齐花了 2 分钟。\n\n```\n## 示例标题\n```\n\n"
                                  "补充：上面的 2 分钟是主人自己估的。\n")
        self.record("correction", "--target", align_id, "--set", "owner_minutes=2", "--reason", "主人更正",
                    "--evidence-ref", "docs/MIN.md#T1 用时")
        self.assertEqual(self.record_json("show", "T1")["owner_minutes_estimate"], 2)
        minutes = self.root / "docs/MIN.md"
        minutes.write_text(minutes.read_text(encoding="utf-8").replace("主人自己估的", "后来查明其实是 5 分钟"),
                           encoding="utf-8")
        self.assertEqual(self.record_json("show", "T1")["owner_minutes_estimate"], 5)
        self.assertEqual(self.cli("validate")[0], 1)

    def test_adv_r7_p1_3_indented_separator_is_code(self):
        # normal use must pass: a 4-space indented separator after a paragraph is a code block
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            "## 技术附页", "批准线长这样：\n\n    ────────── 批准线（线下只追加交付说明）──────────\n\n## 技术附页")
        self.flow(doc=doc)
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r7_ruling4_lazy_quote_line_belongs_to_the_quote(self):
        # normal use must pass: the second line continues the quote (CommonMark), so only one real approval line
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            "## 技术附页", "> 批准行的写法，例如：\n主人批准：同意（2026-01-01T00:00Z，records/approvals.md#示例）\n\n## 技术附页")
        self.flow(doc=doc)
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r7_ruling4_indented_example_table_is_code(self):
        # normal use must pass: an indented example table is not the acceptance table
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            "## 技术附页", "验收表的样子：\n\n    | # | 条目 | 组件 | 判法 |\n    | 1 | 示例 | app | 机器：`app/x.py::nope` |\n\n"
                           "## 技术附页")
        self.flow(doc=doc)
        self.verify(expect=0)
        self.assertEqual(self.q("Q3")["level"], "在用", self.q("Q3")["notes"])


# ---------------------------------------------------------------- C: evidence from the approved version

class R7ApprovedVersionTest(R7Case):
    def test_adv_r7_p1_5_table_swapped_after_start_does_not_raise_q3(self):
        missing = "app/tests/run_checks.py::not_written"
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", f"| 1 | 负数加法 | app | 机器：`{missing}` |")
        self.flow(doc=doc)
        self.verify(expect=0)
        self.assertEqual(self.q("Q3")["level"], "有")
        path = self.root / "records/T1.md"
        path.write_text(path.read_text(encoding="utf-8").replace(missing, ADD_NEG), encoding="utf-8")
        self.assertEqual(self.q("Q2")["level"], "有")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("批准后改过" in p["reason"] for p in report["pending"]), report["pending"])


class R7DeliveryPointerTest(R7Case):
    def doc_with_two_deliveries(self, first_item):
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z")
        doc = doc.replace(f"1. 每条验收：机器判：负数加法 过，`{ADD_NEG}`", first_item)
        return doc + f"\n# 交付：TOther\n1. 每条验收：机器判：负数加法 过，`{ADD_NEG}`\n"

    def test_adv_r7_p1_6_pointer_takes_the_named_section(self):
        self.flow(doc=self.doc_with_two_deliveries("1. 每条验收：机器判：负数加法 过"))
        self.verify(expect=0)
        self.assertEqual(self.q("Q3")["level"], "有")

    def test_adv_r7_ruling10_pointer_to_another_task_is_pending(self):
        self.flow(doc=self.doc_with_two_deliveries(f"1. 每条验收：机器判：负数加法 过，`{ADD_NEG}`"),
                  pointer="records/T1.md#交付：TOther")
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("任务号" in p["reason"] for p in report["pending"]), report["pending"])

    def test_adv_r7_ruling10_anchor_must_match_a_heading_exactly(self):
        self.flow(pointer="records/T1.md#交付")
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("交付指针" in p["reason"] for p in report["pending"]), report["pending"])


class R7PipeTest(R7Case):
    def test_adv_r7_p1_7_escaped_pipe_in_a_table_cell(self):
        # normal use must pass: `\|` is not a column separator; the case name is compared with `|`
        replay = self.root / "app/tests/replay"
        replay.mkdir(parents=True)
        shutil.copyfile(FIXTURES / "calc_rA.txt", replay / "calc_rA.txt")
        self.write("app/tests/test_calc.py", (FIXTURES / "source_test_calc.py.txt").read_text(encoding="utf-8"))
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd="/bin/cat app/tests/replay/calc_rA.txt")
        self.write_profile(data, commit=True)
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", f"| 1 | 计算 | app | 机器：`{CALC}[left\\|right]` |").replace(
            f"1. 每条验收：机器判：负数加法 过，`{ADD_NEG}`", f"1. 每条验收：机器判：计算 过，`{CALC}[left|right]`")
        self.flow(doc=doc)
        self.verify(expect=0)
        self.assertEqual(self.q("Q3")["level"], "在用", self.q("Q3")["notes"])

    def test_adv_r7_p2_table_hint_points_to_delivery_item_1(self):
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", "| 1 | 负数加法 | app | 自动化：x |")
        self.flow(doc=doc)
        self.verify(expect=0)
        hows = [p["how"] for p in self.status_report()["app"]["pending"] if "判法格式不符" in p["reason"]]
        self.assertTrue(hows and all("交付说明第 1 项" in how for how in hows), hows)


# ---------------------------------------------------------------- D: injection and pytest exit codes

REPLAY = '''import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
calc = open(os.path.join(here, "..", "calc.py"), encoding="utf-8").read()
mode = open(os.path.join(here, "replay", "prefix_mode.txt"), encoding="utf-8").read().split()
if "a - b" in calc:
    name, code = mode[0], int(mode[1])
elif os.environ.get("AGENT_READY_CASE"):
    name, code = "negative_pass_rA", 0
else:
    name, code = "calc_rA", 0
sys.stdout.write(open(os.path.join(here, "replay", name + ".txt"), encoding="utf-8").read())
sys.exit(code)
'''


class R7InjectionTest(RepoTestCase):
    def prepare(self, prefix_fixture, exit_code):
        replay = self.root / "app/tests/replay"
        replay.mkdir(parents=True)
        for name in ("calc_rA", "negative_pass_rA", prefix_fixture):
            shutil.copyfile(FIXTURES / f"{name}.txt", replay / f"{name}.txt")
        (replay / "prefix_mode.txt").write_text(f"{prefix_fixture} {exit_code}\n", encoding="utf-8")
        self.write("app/tests/replay.py", REPLAY)
        self.write("app/tests/test_calc.py", (FIXTURES / "source_test_calc.py.txt").read_text(encoding="utf-8"))
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd=f"{PY} app/tests/replay.py")
        self.write_profile(data)
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")
        defect = self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", NEGATIVE, "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        code, out, err = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json")
        return json.loads(out) if out.strip() else {"outcome": None, "reason": err}

    def test_adv_r7_p1_8_pytest_interrupted_with_exit_2_is_pending(self):
        receipt = self.prepare("negative_interrupted_rA", 2)
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertNotEqual(self.levels("app")["Q4"], "被证实")

    def test_adv_r7_p1_8_fixture_runtime_error_is_pending_not_interface(self):
        receipt = self.prepare("negative_fixture_error_rA", 1)
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))

    def test_adv_r7_ruling11_no_tests_collected_exit_5_is_pending(self):
        receipt = self.prepare("negative_none_rA", 5)
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))

    def test_adv_r7_ruling11_assertion_failure_with_exit_1_is_blocked(self):
        # normal use must pass
        receipt = self.prepare("negative_fail_rA", 1)
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))
        self.assertEqual(self.levels("app")["Q4"], "在用")  # r14: no 被证实 level; the injection shows in its own section
        self.assertEqual(self.injection()[receipt["defect"]], "blocked")


# ---------------------------------------------------------------- E: maintenance

class R7MaintenanceTest(RepoTestCase):
    def test_adv_r7_p3_each_log_is_parsed_once_per_status(self):
        data = base_profile()
        data["components"][0]["judge"] = judge(setup_cmd="echo prepared")
        self.write_profile(data)
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")
        defect = self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", ADD_NEG, "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), expect=0)
        original = verify.parse_output
        seen = {}

        def counting(text):
            seen[text] = seen.get(text, 0) + 1
            return original(text)
        with mock.patch.object(verify, "parse_output", counting):
            self.cli("status", expect=0)
        self.assertTrue(seen)
        self.assertEqual(set(seen.values()), {1}, list(seen.values()))

    def test_adv_r7_p3_unused_parameter_and_field_are_gone(self):
        self.assertEqual(list(inspect.signature(verify.run_problems).parameters), ["ran"])
        first = approvals("主人批准：同意（2026-11-20T09:00Z，records/approvals.md#T1）\n")["first"]
        self.assertNotIn("decision_text", first)

    def test_adv_r7_ruling14_raw_fixtures_keep_their_trailing_spaces(self):
        out = subprocess.run(["git", "-C", str(ROOT), "check-attr", "whitespace", "--",
                              "tests/fixtures/pytest/rA.txt"], stdout=subprocess.PIPE, check=True).stdout.decode()
        self.assertTrue(out.strip().endswith(": unset"), out)
        self.assertIn("行尾", (FIXTURES / "README.md").read_text(encoding="utf-8"))
