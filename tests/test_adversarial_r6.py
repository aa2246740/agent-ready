"""Regression tests for the r5 review (Sol, impl_r5_review_sol), impl r6.

Named `test_adv_r6_<item>_...`. Normal-use probes are written as "normal use must pass". Written and run
against 8f76e56 first (r6 brief). Alignment records follow appendices B and C strictly (r6 rulings 1-5).
"""

import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from support import CALC_BUGGY, CALC_FIXED, PY, RepoTestCase, base_profile, judge
from test_status import ADD_BASIC, ADD_NEG, StatusTestCase

from agent_ready import docs, ledger
from agent_ready.passlist import parse_output
from agent_ready.state import repo_state_dir

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
AUTH = "# 授权\n\n## 推送授权\n\n- 动作：推送\n- 对象：origin/main\n- 范围：本任务的提交\n- 失效：{expires}\n"
API_CASE = "app/tests/test_api.py::test_new_name"

DOC = """# 对齐单：负数加法　（任务号 {task}，难度 standard，风险 reversible）

## 主人页
1. 我理解的需求：负数相加要对。
2. 我的判断：能做，依据 `docs/CONSTRAINTS.md#只用标准库`。
{owner_extra}
## 技术附页
- 验收表：{header}
{rows}

主人批准：{decision}（{approved}，records/approvals.md#{task}）
────────── 批准线（线下只追加交付说明）──────────

# 交付：{task}
1. 每条验收：
{lines}
2. 我替你做的决定：无
"""
HEADER = "| # | 条目 | 组件 | 判法 |"


def profile_with(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


class R6Case(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def doc_task(self, task="T1", rows=None, lines=None, header=HEADER, decision="同意", owner_extra="",
                 approved="2026-11-20T09:00:00Z", record="决定：同意（主人在会话里同意了）", day="2026-11-20",
                 record_at=None):
        rows = rows if rows is not None else [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"]
        lines = lines if lines is not None else [f"机器判：负数加法 过，`{ADD_NEG}`"]
        self.write(f"records/{task}.md", DOC.format(task=task, header=header, rows="\n".join(rows),
                                                   decision=decision, approved=approved, owner_extra=owner_extra,
                                                   lines="\n".join(f"   - {line}" for line in lines)))
        approvals = self.root / "records/approvals.md"
        previous = approvals.read_text(encoding="utf-8") if approvals.exists() else "# 批准记录\n"
        approvals.write_text(previous + f"\n## {task}\n\n- {task} {record_at or approved} {record}\n", encoding="utf-8")
        self.record("align", "--task", task, "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "5", "--outcome", "started", "--at", f"{day}T10:00:00Z")
        self.record("start", "--task", task, "--alignment-ref", f"records/{task}.md", "--base-ref", "HEAD",
                    "--at", f"{day}T10:05:00Z")
        self.record("deliver", "--task", task, "--delivery-note-ref", f"records/{task}.md#交付：{task}", "--head-ref", "HEAD",
                    "--at", f"{day}T11:00:00Z")

    def q(self, key):
        return self.status_report()["app"]["questions"][key]

    def notes(self, key):
        return " ".join(self.q(key)["notes"])


# ---------------------------------------------------------------- A: approval line, supplements, separator

class R6ApprovalTest(R6Case):
    def test_adv_r6_p1_5_record_line_needs_an_exact_decision_value(self):
        self.doc_task()
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])
        approvals = self.root / "records/approvals.md"
        original = approvals.read_text(encoding="utf-8")
        for record in ("Owner: not approved", "决定：not approved", "决定：有条件同意", "决定：不同意"):
            with self.subTest(record):
                approvals.write_text(original.replace("决定：同意（主人在会话里同意了）", record), encoding="utf-8")
                self.assertEqual(self.q("Q2")["level"], "有")

    def test_adv_r6_p1_5_approval_line_decision_is_compared_whole(self):
        variants = ("not approved", "有条件同意", "不同意", "")
        for index, decision in enumerate(variants):
            self.doc_task(task=f"N{index}", decision=decision, approved=f"2026-11-2{index}T09:00:00Z",
                          day=f"2026-11-2{index}")
        notes = self.q("Q2")["notes"]
        for index in range(len(variants)):
            with self.subTest(variants[index]):
                self.assertTrue(any(f"任务 N{index} " in n and "决定" in n for n in notes), notes)

    def test_adv_r6_ruling7_approval_time_with_fraction_and_offset(self):
        # normal use must pass: 17:00:00.250+08:00 is 09:00:00.25Z, the record names 09:00Z
        self.doc_task(approved="2026-11-20T17:00:00.250+08:00", record_at="2026-11-20T09:00:00Z")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r6_p1_5_kept_first_line_plus_supplement_is_in_use(self):
        # normal use must pass: the first approval line stays, a `补充批准：` line is added under it
        self.doc_task()
        self.supplement("T1", "2026-11-20T10:20:00Z")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r6_p1_5_realign_needs_its_supplement_line(self):
        # A valid record and a valid realign event, but no `补充批准：` line in the alignment record.
        self.doc_task()
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## T1-realign\n\n- T1 2026-11-20T10:20:00Z 决定：同意（主人同意缩小范围）\n")
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", "2026-11-20T10:30:00Z", "--approval-ref", "records/approvals.md#T1-realign",
                    "--approved-at", "2026-11-20T10:20:00Z")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("补充批准", self.notes("Q2"))

    def test_adv_r6_p1_5_rewriting_the_first_line_is_a_body_change(self):
        self.doc_task()
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## T1-realign\n\n- T1 2026-11-20T10:20:00Z 决定：同意（主人同意缩小范围）\n")
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace(
            "主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）",
            "主人批准：同意（2026-11-20T10:20:00Z，records/approvals.md#T1-realign）"), encoding="utf-8")
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", "2026-11-20T10:30:00Z", "--approval-ref", "records/approvals.md#T1-realign",
                    "--approved-at", "2026-11-20T10:20:00Z")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("首次批准行", self.notes("Q2"))

    def test_adv_r6_ruling3_supplement_cannot_reuse_the_first_source(self):
        self.doc_task()
        self.supplement("T1", "2026-11-20T10:20:00Z", section="T1")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("同一个", self.notes("Q2"))

    def test_adv_r6_p2_2_separator_words_in_a_quote(self):
        self.doc_task(owner_extra="> 提示：────────── 批准线（线下只追加交付说明）──────────\n")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace(f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |",
                                                               f"| 1 | 负数加法 | app | 机器：`{ADD_BASIC}` |"),
                       encoding="utf-8")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("批准后改过对齐单正文", self.notes("Q2"))

    def test_adv_r6_p2_2_separator_words_in_a_code_block(self):
        self.doc_task(owner_extra="```\n────────── 批准线（线下只追加交付说明）──────────\n```\n")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace("| 1 | 负数加法 |", "| 1 | 负数加法（改） |"),
                       encoding="utf-8")
        self.assertEqual(self.q("Q2")["level"], "有")

    def test_adv_r6_ruling6_approval_record_line_is_bound(self):
        # Since the root ruling on r6 §7.5 only the matched record line is bound, not the whole section.
        self.doc_task()
        approvals = self.root / "records/approvals.md"
        with approvals.open("a", encoding="utf-8") as stream:
            stream.write("\n## T9\n\n- T9 2026-11-21T09:00:00Z 决定：同意（别的任务）\n")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])  # another section: no effect
        approvals.write_text(approvals.read_text(encoding="utf-8").replace("主人在会话里同意了", "主人在会话里同意了，后来补写"),
                             encoding="utf-8")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("批准出处", self.notes("Q2"))


# ---------------------------------------------------------------- A: acceptance table and delivery lines

class R6AcceptanceTest(R6Case):
    def delivered(self, rows, lines, header=HEADER):
        self.doc_task(rows=rows, lines=lines, header=header)
        self.verify(expect=0)
        return self.status_report()["app"]

    def test_adv_r6_p1_6_item_named_like_a_header_is_still_a_row(self):
        report = self.delivered([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |",
                                 f"| 2 | 判法配置导出 | app | 机器：`{ADD_BASIC}` |"],
                                [f"机器判：负数加法 过，`{ADD_NEG}`"])
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn(ADD_BASIC, " ".join(report["questions"]["Q3"]["notes"]))

    def test_adv_r6_p1_6_review_line_with_a_readable_source(self):
        # normal use must pass
        self.write("records/review.md", "# 复审\n\n## T1\n\n没参与实现的会话复审过交互，通过。\n")
        report = self.delivered([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |",
                                 "| 2 | 交互 | app | 复审：records/review.md#T1 |"],
                                [f"机器判：负数加法 过，`{ADD_NEG}`", "复审：records/review.md#T1"])
        self.assertEqual(report["questions"]["Q3"]["level"], "在用", report["questions"]["Q3"]["notes"])

    def test_adv_r6_p1_6_review_line_needs_a_readable_source(self):
        report = self.delivered([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |",
                                 "| 2 | 交互 | app | 复审：records/review.md#T1 |"],
                                [f"机器判：负数加法 过，`{ADD_NEG}`", "复审：records/review.md#T1"])
        self.assertEqual(report["questions"]["Q3"]["level"], "有")

    def test_adv_r6_ruling6_review_source_is_bound_to_its_section(self):
        self.write("records/review.md", "# 复审\n\n## T1\n\n交互复审通过。\n")
        self.delivered([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", "| 2 | 交互 | app | 复审：records/review.md#T1 |"],
                       [f"机器判：负数加法 过，`{ADD_NEG}`", "复审：records/review.md#T1"])
        review = self.root / "records/review.md"
        with review.open("a", encoding="utf-8") as stream:
            stream.write("\n## T2\n\n别的任务。\n")
        self.assertEqual(self.q("Q3")["level"], "在用", self.q("Q3")["notes"])
        review.write_text(review.read_text(encoding="utf-8").replace("交互复审通过。", "交互复审没通过。"), encoding="utf-8")
        self.assertEqual(self.q("Q3")["level"], "有")

    def test_adv_r6_ruling4_unknown_judge_cell_is_pending(self):
        report = self.delivered([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", f"| 2 | 导出 | app | 自动化：`{ADD_BASIC}` |"],
                                [f"机器判：负数加法 过，`{ADD_NEG}`"])
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("判法格式不符" in p["reason"] for p in report["pending"]), report["pending"])

    def test_adv_r6_ruling4_english_and_template_headers(self):
        # normal use must pass, and the table must really be read (a missing case is still caught)
        headers = ("| # | item | component | method |",
                   "| # | 条目 | 组件 | 判法（机器：`用例名` / 复审 / 人：为什么机器判不了） |")
        for index, header in enumerate(headers):
            with self.subTest(header):
                task = f"E{index}"
                self.doc_task(task=task, header=header, day=f"2026-11-2{index}",
                              approved=f"2026-11-2{index}T09:00:00Z",
                              rows=[f"| 1 | add | app | machine: `{ADD_NEG}` |"], lines=[f"machine: add ok `{ADD_NEG}`"])
        self.verify(expect=0)
        self.assertEqual(self.q("Q3")["level"], "在用", self.q("Q3")["notes"])
        # Since r7 ruling 9 a table changed after approval is not read; approve one with a missing case instead.
        self.doc_task(task="E2", header=headers[1], day="2026-11-22", approved="2026-11-22T09:00:00Z",
                      rows=[f"| 1 | add | app | machine: `{ADD_BASIC}` |"], lines=[f"machine: add ok `{ADD_NEG}`"])
        self.assertIn(ADD_BASIC, self.notes("Q3"))

    def test_adv_r6_ruling5_new_delivery_line_words(self):
        # normal use must pass: `机器：` and `人：` in delivery item 1
        report = self.delivered([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", "| 2 | 手感 | app | 人：只能现场试 |"],
                                [f"机器：负数加法 过，`{ADD_NEG}`", "人：只能由人现场试用"])
        self.assertEqual(report["questions"]["Q3"]["level"], "在用", report["questions"]["Q3"]["notes"])

    def test_adv_r6_p1_6_human_reasons_are_listed_in_the_text_report(self):
        self.delivered([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", "| 2 | 手感 | app | 人：只能现场试 |"],
                       [f"机器判：负数加法 过，`{ADD_NEG}`", "人判：只能由人现场试用"])
        _, out, _ = self.cli("status", expect=0)
        self.assertIn("只能由人现场试用", out)

    def test_adv_r6_ruling4_table_without_the_header_is_pending(self):
        report = self.delivered([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", f"| 2 | 导出 | app | 机器：`{ADD_BASIC}` |"],
                                [f"机器判：负数加法 过，`{ADD_NEG}`"], header="| 序号 | 内容 | 归属 | 怎么判 |")
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("验收表" in p["reason"] for p in report["pending"]), report["pending"])


# ---------------------------------------------------------------- B: time and evidence binding

class R6SectionSevenTest(R6Case):
    """Root rulings on the r6 report §7: items 1 (bare 复审), 2 (table pointer), 5 (record line binding)."""

    def review_rows(self, cell="复审"):
        return [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", f"| 2 | 交互 | app | {cell} |"]

    def test_adv_r6_s7_1_bare_review_in_the_table_is_legal(self):
        # normal use must pass: appendix B writes 复审 alone; the record is named in delivery item 1
        self.write("records/review.md", "# 复审\n\n## T1\n\n没参与实现的会话复审过交互，通过。\n")
        self.doc_task(rows=self.review_rows(), lines=[f"机器：负数加法 过，`{ADD_NEG}`", "复审：records/review.md#T1"])
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "在用", report["questions"]["Q3"]["notes"])
        self.assertEqual([p for p in report["pending"] if p["q"] == "Q3"], [])

    def test_adv_r6_s7_1_bare_review_needs_a_review_line_in_the_delivery(self):
        self.doc_task(rows=self.review_rows(), lines=[f"机器：负数加法 过，`{ADD_NEG}`"])
        self.verify(expect=0)
        self.assertEqual(self.q("Q3")["level"], "有")
        self.assertIn("复审：<出处>", self.notes("Q3"))

    def test_adv_r6_s7_1_review_source_only_counts_in_the_delivery(self):
        # The delivery line still needs a readable record, whatever the table says.
        self.doc_task(rows=self.review_rows(), lines=[f"机器：负数加法 过，`{ADD_NEG}`", "复审：records/review.md#T1"])
        self.verify(expect=0)
        self.assertEqual(self.q("Q3")["level"], "有")
        self.assertIn("复审出处回读不到", self.notes("Q3"))

    BRIEF = "# 简报\n\n## 验收表\n\n| # | 条目 | 组件 | 判法 |\n{rows}\n\n## 停手条件\n\n测试连续失败两次就停手。\n"

    def brief_task(self, rows, pointer="docs/BRIEF.md#验收表"):
        self.write("docs/BRIEF.md", self.BRIEF.format(rows="\n".join(rows)))
        self.doc_task(header=f"见 `{pointer}`", rows=[], lines=[f"机器：负数加法 过，`{ADD_NEG}`"])
        self.verify(expect=0)

    def test_adv_r6_s7_2_table_in_a_brief_section(self):
        # normal use must pass, and appending another section to the brief changes nothing
        self.brief_task([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"])
        self.assertEqual(self.q("Q3")["level"], "在用", self.q("Q3")["notes"])
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])
        with (self.root / "docs/BRIEF.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## 附录\n\n后来补的说明。\n")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r6_s7_2_pointed_table_is_read_strictly(self):
        self.brief_task([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", f"| 2 | 导出 | app | 机器：`{ADD_BASIC}` |"])
        self.assertEqual(self.q("Q3")["level"], "有")
        self.assertIn(ADD_BASIC, self.notes("Q3"))

    def test_adv_r6_s7_2_changing_the_pointed_section_is_a_body_change(self):
        self.brief_task([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"])
        brief = self.root / "docs/BRIEF.md"
        brief.write_text(brief.read_text(encoding="utf-8").replace("| 1 | 负数加法 |", "| 1 | 负数加法（放宽） |"),
                         encoding="utf-8")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("批准后改过对齐单正文", self.notes("Q2"))

    def test_adv_r6_s7_2_unreadable_pointer_is_pending(self):
        self.brief_task([f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"], pointer="docs/BRIEF.md#没有这一节")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("验收表指针回读不到" in p["reason"] for p in report["pending"]), report["pending"])

    def test_adv_r6_s7_5_notes_and_other_records_in_the_section_do_not_matter(self):
        # normal use must pass: the T1 section is the last one, so these lines land inside it
        self.doc_task()
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write("- 备注：主人补充说下午再看一遍。\n- T7 2026-11-21T09:00:00Z 决定：同意（另一件任务）\n")
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])

    def test_adv_r6_s7_5_supplement_record_line_is_bound_too(self):
        self.doc_task()
        self.supplement("T1", "2026-11-20T10:20:00Z")
        approvals = self.root / "records/approvals.md"
        with approvals.open("a", encoding="utf-8") as stream:
            stream.write("- 备注：缩小范围的原因见会话。\n")  # inside the T1-realign section: no effect
        self.assertEqual(self.q("Q2")["level"], "在用", self.q("Q2")["notes"])
        approvals.write_text(approvals.read_text(encoding="utf-8").replace("主人同意缩小范围", "主人同意缩小范围（改过）"),
                             encoding="utf-8")
        self.assertEqual(self.q("Q2")["level"], "有")
        self.assertIn("那一行批准记录", self.notes("Q2"))


class R6AuthorityTest(R6Case):
    def test_adv_r6_p1_1_fractional_offset_expiry(self):
        self.doc_task()
        self.write("docs/AUTH.md", AUTH.format(expires="2026-11-20T18:00:00.000+08:00"))  # 10:00Z
        self.record("audit", "--task", "T1", "--auditor", "复审员",
                    "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权|2026-11-20T10:30:00Z")
        self.assertEqual(self.q("Q6")["level"], "有")
        self.assertEqual(self.record_json("show", "T1")["audit"], "pending")

    def test_adv_r6_p1_1_offset_expiry_still_valid(self):
        # normal use must pass: 18:40:00.5+08:00 is 10:40:00.5Z, after the 10:30Z action
        self.doc_task()
        self.write("docs/AUTH.md", AUTH.format(expires="2026-11-20T18:40:00.5+08:00"))
        self.record("audit", "--task", "T1", "--auditor", "复审员",
                    "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权|2026-11-20T10:30:00Z")
        self.assertEqual(self.q("Q6")["level"], "在用", self.q("Q6")["notes"])

    def test_adv_r6_p1_1_no_action_time_and_no_activity_is_pending(self):
        self.write("docs/AUTH.md", AUTH.format(expires="2025-11-20"))
        self.record("align", "--task", "D1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "declined", "--at", "2026-11-20T10:00:00Z")
        self.record("audit", "--task", "D1", "--auditor", "复审员", "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权")
        self.assertEqual(self.record_json("show", "D1")["audit"], "pending")


class R6EvidenceTest(R6Case):
    def setUp(self):
        super().setUp()
        self.doc_task()
        self.align_id = ledger.read_events(ledger.ledger_path(self.root))[0]["id"]

    def test_adv_r6_p1_2_unrelated_section_does_not_void_a_correction(self):
        self.write("docs/MIN.md", "# 用时\n\n## T1 用时\n\n主人说对齐只花了 3 分钟。\n")
        self.record("correction", "--target", self.align_id, "--set", "owner_minutes=3", "--reason", "主人更正",
                    "--evidence-ref", "docs/MIN.md#T1 用时")
        minutes = self.root / "docs/MIN.md"
        with minutes.open("a", encoding="utf-8") as stream:
            stream.write("\n## T2 用时\n\n另一件任务 4 分钟。\n")
        self.assertEqual(self.record_json("show", "T1")["owner_minutes_estimate"], 3)
        self.assertEqual(self.cli("validate")[0], 0)
        minutes.write_text(minutes.read_text(encoding="utf-8").replace("3 分钟", "4 分钟"), encoding="utf-8")
        self.assertEqual(self.record_json("show", "T1")["owner_minutes_estimate"], 5)

    def test_adv_r6_p1_2_withdrawn_unauthorized_survives_an_unrelated_section(self):
        audit = self.record_json("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|none",
                                 "--unauthorized", "app|推送|origin/main")
        self.assertEqual(self.record_json("show", "T1")["audit"], "unauthorized")
        self.write("docs/DEC.md", "# 决定\n\n## T1 越权\n\n主人确认这次推送事先说过可以。\n")
        self.record("correction", "--target", audit["id"], "--set", "unauthorized=[]", "--by", "主人", "--reason",
                    "主人确认", "--evidence-ref", "docs/DEC.md#T1 越权")
        with (self.root / "docs/DEC.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## T2 越权\n\n别的任务。\n")
        self.assertNotEqual(self.record_json("show", "T1")["audit"], "unauthorized")


# ---------------------------------------------------------------- C: injection

class R6InjectionBase(StatusTestCase):
    def prepare(self, profile, task="T1", at="2026-11-20"):
        self.write_profile(profile)
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        self.fix = self.commit("fix")
        self.start_task(task, at)

    def start_task(self, task, at):
        self.record("align", "--task", task, "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", f"{at}T10:00:00Z")
        self.record("start", "--task", task, "--alignment-ref", f"records/{task}.md", "--base-ref", "HEAD",
                    "--at", f"{at}T10:01:00Z")

    def defect(self, fix, at="2026-11-20T11:00:00Z", case=ADD_NEG, task="T1"):
        return self.record_json("defect", "--task", task, "--path", "负数加法", "--from", "review", "--q", "Q4",
                                "--fix", fix, "--regression", case, "--at", at)

    def inject(self, defect_id, *extra):
        code, out, err = self.cli("verify", "--inject", defect_id, "--copy-root", str(self.copies), "--json", *extra)
        return code, (json.loads(out) if out.strip() else None), err

    def backdate_latest(self, stamp, kind):
        directory = repo_state_dir(self.root) / "receipts"
        mine = [p for p in directory.glob("rc-*.json") if json.loads(p.read_text(encoding="utf-8")).get("kind") == kind]
        path = max(mine, key=lambda p: json.loads(p.read_text(encoding="utf-8"))["created_ns"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["created_at"] = stamp
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class R6InjectionTest(R6InjectionBase):
    def test_adv_r6_p1_3_current_pass_with_exit_1_is_pending_when_issued(self):
        cmd = (f'{PY} app/tests/run_checks.py; code=$?; if [ -n "$AGENT_READY_CASE" ] && '
               f'grep -qx "    return a + b" app/calc.py; then exit 1; fi; exit $code')
        self.prepare(profile_with(cmd=cmd))
        defect = self.defect(f"commit:{self.fix}")
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.verify(expect=0)
        self.assertNotEqual(self.levels("app")["Q4"], "被证实")

    def test_adv_r6_p1_3_prefix_fail_with_exit_0_is_pending_when_issued(self):
        cmd = (f'{PY} app/tests/run_checks.py; code=$?; if [ -n "$AGENT_READY_CASE" ] && '
               f'grep -q "a - b" app/calc.py; then exit 0; fi; exit $code')
        self.prepare(profile_with(cmd=cmd))
        defect = self.defect(f"commit:{self.fix}")
        self.verify(expect=0)
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertNotEqual(self.levels("app")["Q4"], "被证实")

    def test_adv_r6_p1_4_tool_not_applicable_voids_with_the_current_setup_log(self):
        # Since r10 the tool's only not-applicable is a patch conflict: the newer fix's file was rewritten
        # afterwards, so its revert does not apply. The re-read of the current evidence is what is tested.
        self.write_profile(profile_with(setup_cmd="echo prepared"))
        self.write("app/helper.py", "LIMIT = 1\n")
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        fix_old = self.commit("fix one")
        self.write("app/helper.py", "LIMIT = 2\n")
        fix_new = self.commit("fix two")
        self.write("app/helper.py", "LIMIT = 3  # rewritten later\n")
        self.commit("rewrite the helper")
        self.start_task("T1", "2026-11-20")
        older = self.defect(f"commit:{fix_old}", at="2026-11-20T11:00:00Z")
        newer = self.defect(f"commit:{fix_new}", at="2026-11-20T12:00:00Z")
        _, out, _ = self.verify("--json", expect=0)
        _, receipt, _ = self.inject(newer["id"])
        self.assertEqual(receipt["outcome"], "not-applicable", receipt.get("reason"))
        self.assertIn("补丁冲突", receipt["reason"])
        Path(json.loads(out)[0]["setup"]["log"]).unlink()  # the current setup log is archived
        self.verify(expect=0)
        _, receipt, _ = self.inject(older["id"])
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))
        report = self.status_report()["app"]["questions"]["Q4"]
        self.assertNotEqual(report["level"], "被证实")
        self.assertIn(newer["id"], " ".join(report["notes"]))

    def api_repo(self, create):
        replay = (
            "import os\nimport sys\n\n"
            "here = os.path.dirname(os.path.abspath(__file__))\n"
            "try:\n    text = open(os.path.join(here, '..', 'api.py'), encoding='utf-8').read()\n"
            "except OSError:\n    text = None\n"
            "name = 'pass' if text and 'def new_name' in text else ('error' if text is not None else 'nomodule')\n"
            "sys.stdout.write(open(os.path.join(here, 'replay', name + '.txt'), encoding='utf-8').read())\n"
            "sys.exit(0 if name == 'pass' else 4)\n")
        self.write("app/tests/replay.py", replay)
        (self.root / "app/tests/replay").mkdir(parents=True)
        for name, fixture in (("pass", "import_pass_rA"), ("error", "import_error_rA"),
                              ("nomodule", "import_nomodule_rA")):
            shutil.copyfile(FIXTURES / f"{fixture}.txt", self.root / "app/tests/replay" / f"{name}.txt")
        self.write("app/tests/test_api.py", (FIXTURES / "source_test_api.py.txt").read_text(encoding="utf-8"))
        self.write_profile(profile_with(cmd=f"{PY} app/tests/replay.py"))
        if not create:  # create=True: the fix adds app/api.py, so the pre-fix product has no such module
            self.write("app/api.py", "def old_name():\n    return 1\n")
        self.commit("before the interface change")
        self.write("app/api.py", "def new_name():\n    return 1\n")
        fix = self.commit("new interface")
        self.start_task("T1", "2026-11-20")
        return self.defect(f"commit:{fix}", case=API_CASE)

    def test_adv_r6_p1_4_real_pytest_cannot_import_name_is_pending_with_the_manual_hint(self):
        defect = self.api_repo(create=False)
        self.verify(expect=0)
        _, receipt, _ = self.inject(defect["id"])
        # Since r10 the tool never decides an interface change itself: pending, with the manual way forward.
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertIn("工具不自动认定接口变化", receipt["reason"])
        how = " ".join(p.get("how", "") for p in receipt.get("pending") or [])
        for words in ("--not-applicable", "--evidence", "--by", "换一条缺陷样本"):
            self.assertIn(words, how)
        self.assertIn("收集阶段", receipt["reason"])

    def test_adv_r6_ruling11_no_module_named_stays_pending(self):
        defect = self.api_repo(create=True)
        self.verify(expect=0)
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))

    def test_adv_r6_ruling6_manual_evidence_is_bound_to_its_section(self):
        self.prepare(profile_with())
        defect = self.defect(f"commit:{self.fix}")
        self.verify(expect=0)
        notes = self.base / "notes.md"
        notes.write_text("# 依据\n\n## 接口\n\n构建日志：接口不兼容。\n", encoding="utf-8")
        code, _, err = self.inject(defect["id"], "--not-applicable", "接口改了", "--evidence", f"{notes}#接口",
                                   "--by", "复审员")
        self.assertEqual(code, 0, err)
        with notes.open("a", encoding="utf-8") as stream:
            stream.write("\n## 其他\n\n别的内容。\n")
        rows = self.cli_json("status")["manual_not_applicable"]
        self.assertTrue(rows and rows[0]["valid"], rows)
        notes.write_text(notes.read_text(encoding="utf-8").replace("接口不兼容", "接口兼容"), encoding="utf-8")
        rows = self.cli_json("status")["manual_not_applicable"]
        self.assertFalse(rows[0]["valid"], rows)


class R6PendingTest(R6InjectionBase):
    def test_adv_r6_p2_1_injection_with_an_archived_receipt_does_not_clear_a_pending(self):
        marker = "app/tests/no_target"
        cmd = f'if [ -f {marker} ]; then unset AGENT_READY_CASE; fi; {PY} app/tests/run_checks.py'
        self.write(marker, "targeted runs off\n")
        self.prepare(profile_with(cmd=cmd, setup_cmd="echo prepared"), task="TD", at="2026-10-30")
        defect = self.defect(f"commit:{self.fix}", at="2026-10-31T12:00:00Z", task="TD")
        self.verify(expect=0)
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.backdate_latest("2026-11-01T00:00:00Z", "inject")
        for n in range(5):
            self.task(f"T{n}", at=f"2026-11-0{n + 2}T10:00:00Z", audit=False)
        (self.root / marker).unlink()
        self.commit("targeted runs on")
        _, out, _ = self.verify("--json", expect=0)
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))
        self.backdate_latest("2026-11-07T00:00:00Z", "inject")
        Path(json.loads(out)[0]["setup"]["log"]).unlink()  # the receipt the injection relied on is archived
        self.write(marker, "targeted runs off again\n")
        self.commit("targeted runs off again")
        self.verify(expect=0)
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.backdate_latest("2026-11-08T00:00:00Z", "inject")
        pending = [p for p in self.status_report()["app"]["pending"] if p["q"] == "Q4"]
        self.assertTrue(pending and pending[0]["blocking"], pending)


# ---------------------------------------------------------------- D: pytest, Q5, P3-1

class R6PytestTest(unittest.TestCase):
    def parsed(self, name):
        return parse_output((FIXTURES / f"{name}.txt").read_text(encoding="utf-8")).as_dict()

    def test_adv_r6_p1_7_param_id_with_bracket_dash_agrees_across_styles(self):
        for name in ("bracket_rA", "bracket_q_rA", "bracket_v"):
            with self.subTest(name):
                result = self.parsed(name)
                self.assertEqual(result["passed"], ["tests/test_bracket.py::test_case[ok]"])
                self.assertEqual(sorted(result["failed"]), ["tests/test_bracket.py::test_case[x] - y]"])
                self.assertEqual(result["failed"]["tests/test_bracket.py::test_case[x] - y]"]["kind"], "assertion")
                self.assertEqual(result["problems"], [])

    def test_adv_r6_ruling13_unresolvable_split_is_neither_pass_nor_fail(self):
        result = self.parsed("bracket_rA_tbno")
        self.assertEqual(result["passed"], ["tests/test_bracket.py::test_case[ok]"])
        self.assertEqual(result["failed"], {})
        self.assertTrue(result.get("ambiguous"), result)
        self.assertEqual(result["problems"], [])

    def test_adv_r6_ruling13_v09_nested_ids_still_agree(self):
        # normal use must pass: the r5 nested fixtures are resolved by the failure headers / -v lines
        for name in ("nested_q_rA", "nested_rA", "nested_v"):
            with self.subTest(name):
                result = self.parsed(name)
                self.assertEqual(sorted(result["failed"]), ["tests/test_nested.py::test_nested[[f] - g]"])
                self.assertFalse(result.get("ambiguous"))


class R6QuizTest(StatusTestCase):
    def q5(self, mutate):
        self.write_profile(commit=True)
        path = self.quiz(answers={"1": True, "2": True, "3": True, "4": True, "5": True})
        data = json.loads(path.read_text(encoding="utf-8"))
        mutate(data["answers"])
        path.write_text(json.dumps(data), encoding="utf-8")
        _, out, _ = self.cli("status", "--json", "--quiz", str(path), expect=0)
        return {c["id"]: c for c in json.loads(out)["components"]}["app"]["questions"]["Q5"]

    def test_adv_r6_p1_8_empty_source_on_one_question_is_one_wrong_answer(self):
        q5 = self.q5(lambda answers: answers["5"].update(source=""))
        self.assertEqual(q5["level"], "在用", q5["notes"])
        self.assertIn("第 5 题", " ".join(q5["notes"]))

    def test_adv_r6_p1_8_missing_source_on_one_question_is_one_wrong_answer(self):
        q5 = self.q5(lambda answers: answers["1"].pop("source"))
        self.assertEqual(q5["level"], "在用", q5["notes"])

    def test_adv_r6_p1_8_missing_source_on_question_3_still_fails(self):
        q5 = self.q5(lambda answers: answers["3"].update(source=""))
        self.assertEqual(q5["level"], "有")


class R6ReadOnceTest(RepoTestCase):
    def test_adv_r6_p3_1_each_log_is_read_once_per_status(self):
        self.write_profile(profile_with(setup_cmd="echo prepared"), commit=True)
        self.verify(expect=0)
        original = Path.read_bytes
        counts = {}

        def counting(path):
            if str(path).endswith(".log"):
                counts[str(path)] = counts.get(str(path), 0) + 1
            return original(path)
        with mock.patch.object(Path, "read_bytes", counting):
            self.cli("status", expect=0)
        self.assertTrue(counts)
        self.assertEqual(set(counts.values()), {1}, counts)

    def test_adv_r6_p3_1_old_case_name_helper_is_gone(self):
        self.assertFalse(hasattr(docs, "case_names_by_component"))


if __name__ == "__main__":
    unittest.main()
