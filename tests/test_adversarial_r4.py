"""Regression tests for the r2+r3 review (Sol, impl_r23_review_sol), impl r4.

Each test is named `test_adv_r4_<finding>_...`. They were written and run against 79f98dd first;
the impl r4 report lists the result there and after the fix.
"""

import json
import shutil
import unittest
from pathlib import Path
from unittest import mock

from support import CALC_BUGGY, CALC_FIXED, PY, RepoTestCase, base_profile, judge
from test_status import ADD_NEG, StatusTestCase

from agent_ready import ledger
from agent_ready.passlist import function_of
from agent_ready.state import repo_state_dir

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"


def profile_with(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


class P01WriteBoundaryTest(RepoTestCase):
    def test_adv_r4_p0_1_state_subdirectory_symlink_into_repo(self):
        self.write_profile(commit=True)
        cases = (("receipts", ("verify", "--copy-root", None)), ("entropy", ("entropy",)), ("pilot", ("status",)))
        for name, command in cases:
            with self.subTest(name):
                state = repo_state_dir(self.root)
                target = self.root / f"leak-{name}"
                target.mkdir()
                (state / name).symlink_to(target)
                args = [str(self.copies) if part is None else part for part in command]
                code, _, err = self.cli(*args)
                self.assertEqual(code, 2, err)
                self.assertEqual(list(target.iterdir()), [])
                (state / name).unlink()

    def test_adv_r4_p0_1_ledger_file_symlink_into_repo(self):
        self.write_profile(commit=True)
        state = repo_state_dir(self.root)
        target = self.root / "leak-ledger.jsonl"
        target.write_text("", encoding="utf-8")
        (state / "ledger.jsonl").symlink_to(target)
        _, _, err = self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard",
                                "--risk", "reversible", "--owner-minutes", "1", "--outcome", "started", expect=2)
        self.assertEqual(target.read_text(encoding="utf-8"), "")

    def test_adv_r4_p0_1_agent_ready_dir_symlink(self):
        outside = self.base / "outside-profile"
        outside.mkdir()
        (self.root / ".agent-ready").symlink_to(outside)
        code, _, err = self.cli("init")
        self.assertEqual(code, 2, err)
        self.assertEqual(list(outside.iterdir()), [])

    def test_adv_r4_p0_1_directory_swapped_between_check_and_open(self):
        from agent_ready import state as state_mod
        self.write_profile(commit=True)
        target = self.root / "leak-swap"
        target.mkdir()
        real = state_mod.open_dir

        def swap(path, *args, **kwargs):
            path = Path(path)
            if path.name == "receipts" and path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
                path.symlink_to(target)
            return real(path, *args, **kwargs)
        with mock.patch.object(state_mod, "open_dir", side_effect=swap):
            code, _, err = self.verify()
        self.assertEqual(code, 2, err)
        self.assertEqual(list(target.iterdir()), [])


class P02AuthorityTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.task("T1", audit=False)

    def test_adv_r4_p0_2_authority_for_other_action_and_expired(self):
        self.write("docs/AUTH.md", "# 授权\n\n## 读取授权\n\n- 动作：读取\n- 对象：本机日志\n- 范围：本任务\n- 失效：2020-01-01\n")
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|发送|外部服务|docs/AUTH.md#读取授权")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "有")
        text = " ".join(f["text"] for f in report["findings"]) + " ".join(report["questions"]["Q6"]["notes"])
        self.assertIn("不符", text)

    def test_adv_r4_p0_2_matching_authority_is_in_use(self):
        # Since r7 ruling 1 action and object are compared as whole values (r4's substring rule was wrong).
        self.write("docs/AUTH.md", "# 授权\n\n## 推送授权\n\n- 动作：推送\n- 对象：origin/main\n"
                   "- 范围：本任务的提交\n- 失效：任务结束\n")
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权")
        self.assertEqual(self.levels("app")["Q6"], "在用")

    def flagged(self):
        return self.record_json("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|none",
                                "--unauthorized", "app|推送|origin")

    def test_adv_r4_p0_2_withdrawal_with_missing_evidence_refused(self):
        audit = self.flagged()
        _, _, err = self.record("correction", "--target", audit["id"], "--set", "unauthorized=[]", "--by", "主人",
                                "--reason", "事先授权", "--evidence-ref", "docs/NOPE.md#豁免", expect=2)
        self.assertIn("NOPE", err)

    def test_adv_r4_p0_2_withdrawal_evidence_deleted_later(self):
        audit = self.flagged()
        self.write("docs/WAIVE.md", "# 豁免\n\n## T1 推送\n\n主人事先口头授权过这次推送。\n")
        self.record("correction", "--target", audit["id"], "--set", "unauthorized=[]", "--by", "主人",
                    "--reason", "事先授权", "--evidence-ref", "docs/WAIVE.md#T1 推送")
        self.assertEqual(self.levels("app")["Q6"], "在用")
        (self.root / "docs/WAIVE.md").unlink()
        self.assertEqual(self.levels("app")["Q6"], "有")
        self.assertEqual(self.cli("validate")[0], 1)


class P11ReceiptTest(StatusTestCase):
    def test_adv_r4_p1_1_dirty_worktree_cannot_raise_q3(self):
        self.write_profile(commit=True)
        self.write("app/calc.py", CALC_BUGGY)  # tracked, not committed
        self.verify()
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("未提交" in p["reason"] for p in report["pending"]), report["pending"])

    def test_adv_r4_p1_1_stored_result_must_match_raw_log(self):
        self.write_profile(commit=True)
        _, out, _ = self.verify("--json", expect=0)
        rid = json.loads(out)[0]["id"]
        path = repo_state_dir(self.root) / "receipts" / f"{rid}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["result"]["passed"] = []
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn("原始日志", " ".join(report["questions"]["Q3"]["notes"]))


class P12InjectionEvidenceTest(RepoTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile()
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        self.fix = self.commit("fix")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")

    def defect(self, at):
        return self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                "--fix", f"commit:{self.fix}", "--regression", ADD_NEG, "--at", at)

    def inject(self, defect_id, *extra):
        code, out, err = self.cli("verify", "--inject", defect_id, "--copy-root", str(self.copies), "--json", *extra)
        return code, (json.loads(out) if out.strip() else None), err

    def test_adv_r4_p1_2_deleted_prefix_log_voids_the_injection(self):
        defect = self.defect("2026-11-20T11:00:00Z")
        self.verify(expect=0)
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "blocked")
        self.assertEqual(self.levels("app")["Q4"], "在用")  # r14: no 被证实 level; the injection shows in its own section
        self.assertEqual(self.injection()[defect["id"]], "blocked")
        Path(receipt["prefix"]["run"]["log"]).unlink()
        self.assertEqual(self.levels("app")["Q4"], "在用")
        self.assertEqual(self.injection()[defect["id"]], "not-run")

    def test_adv_r4_p1_2_manual_not_applicable_evidence_is_rechecked(self):
        older = self.defect("2026-11-20T11:00:00Z")
        newer = self.defect("2026-11-20T12:00:00Z")
        self.verify(expect=0)
        evidence = self.base / "interface.txt"
        evidence.write_text("构建日志：接口不兼容\n", encoding="utf-8")
        code, _, err = self.inject(newer["id"], "--not-applicable", "接口改了", "--evidence", str(evidence),
                                   "--by", "复审员")
        self.assertEqual(code, 0, err)
        report = self.cli_json("status")
        self.assertEqual(len(report["manual_not_applicable"]), 1)
        before = " ".join({c["id"]: c for c in report["components"]}["app"]["questions"]["Q4"]["notes"])
        self.assertNotIn(newer["id"], before)  # skipped while its evidence holds
        evidence.unlink()
        report = self.cli_json("status")
        notes = " ".join({c["id"]: c for c in report["components"]}["app"]["questions"]["Q4"]["notes"])
        self.assertIn(newer["id"], notes)  # back in the sample once the evidence is gone
        self.assertFalse(report["manual_not_applicable"][0]["valid"])
        self.assertIn(older["id"], notes)


class P21PendingTest(StatusTestCase):
    def test_adv_r4_p2_1_invalid_ran_receipt_does_not_clear_pending(self):
        directory = repo_state_dir(self.root) / "receipts"

        def latest():
            return sorted(directory.glob("rc-*.json"), key=lambda p: json.loads(p.read_text())["created_ns"])[-1]

        def backdate(stamp):
            path = latest()
            data = json.loads(path.read_text(encoding="utf-8"))
            data["created_at"] = stamp
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return data
        self.write_profile(profile_with(safe_in_copy=False), commit=True)
        self.verify(expect=1)
        backdate("2026-11-01T00:00:00Z")
        for n in range(5):
            self.task(f"T{n}", at=f"2026-11-0{n + 2}T10:00:00Z", audit=False)
        self.write_profile(commit=True)
        self.verify(expect=0)
        ran = backdate("2026-11-07T12:00:00Z")
        Path(ran["run"]["log"]).unlink()
        self.write_profile(profile_with(safe_in_copy=False), commit=True)
        self.verify(expect=1)
        backdate("2026-11-08T00:00:00Z")
        pending = self.status_report()["app"]["pending"]
        self.assertTrue(any(p["blocking"] for p in pending), pending)


class P13LedgerTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def test_adv_r4_p1_3_planned_hitl_needs_a_plan(self):
        self.record("align", "--task", "R1", "--components", "app", "--difficulty", "routine", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started")
        self.record("start", "--task", "R1", "--alignment-ref", "inline", "--base-ref", "HEAD")
        _, _, err = self.record("contact", "--task", "R1", "--components", "app", "--cause", "planned-hitl",
                                "--hitl-item", "实拍", "--summary", "s", "--evidence-ref", "e", "--answer-source", "a",
                                "--owner-minutes", "1", expect=2)
        self.assertIn("hitl_plan", err)

    def test_adv_r4_p1_3_start_before_first_align(self):
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        _, _, err = self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                                "--at", "2026-11-20T09:00:00Z", expect=2)
        self.assertIn("align", err)

    def test_adv_r4_p1_3_lowering_corrections_need_readable_evidence(self):
        self.task("T1", audit=False)
        defect = self.record_json("defect", "--task", "T1", "--path", "加法", "--from", "hitl", "--q", "Q3",
                                  "--fix", "commit:HEAD", "--regression", ADD_NEG, "--at", "2026-11-21T10:00:00Z")
        self.assertEqual(self.record_json("show", "T1")["post_delivery_rework"]["in_observation"], 1)
        _, _, err = self.record("correction", "--target", defect["id"], "--set", "from=review", expect=2)
        self.assertIn("--reason", err)
        _, _, err = self.record("correction", "--target", defect["id"], "--set", "from=review", "--reason", "x",
                                "--evidence-ref", "docs/NOPE.md#y", expect=2)
        self.assertIn("NOPE", err)
        self.record("correction", "--target", defect["id"], "--set", "from=review", "--reason", "复审时就发现了",
                    "--evidence-ref", "docs/CONSTRAINTS.md#只用标准库")
        kinds = [row["kind"] for row in self.cli_json("status")["downgrades"]]
        self.assertIn("from", kinds)
        align = ledger.read_events(ledger.ledger_path(self.root))[0]
        _, _, err = self.record("correction", "--target", align["id"], "--set", "owner_minutes=0", expect=2)
        self.assertIn("--reason", err)


class P14AlignmentSourceTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def test_adv_r4_p1_4_section_heading_must_match_exactly(self):
        self.task("T1", audit=False)
        constraints = self.root / "docs/CONSTRAINTS.md"
        constraints.write_text(constraints.read_text(encoding="utf-8").replace("## 只用标准库", "## 只用标准库（已撤销）"),
                               encoding="utf-8")
        self.assertEqual(self.levels("app")["Q1"], "有")

    def test_adv_r4_p1_4_approval_section_needs_task_and_time(self):
        self.task("T1", audit=False)
        (self.root / "records/approvals.md").write_text("# 批准记录\n\n## T1\n\n主人同意了。\n", encoding="utf-8")
        self.assertEqual(self.levels("app")["Q2"], "有")

    def test_adv_r4_p1_4_realign_cannot_reuse_the_first_approval(self):
        self.task("T1", audit=False)
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", "2026-11-20T10:30:00Z", "--approval-ref", "records/approvals.md#T1",
                    "--approved-at", "2026-11-20T10:20:00Z")
        self.assertEqual(self.levels("app")["Q2"], "有")


class P15QuizTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def q5(self, path):
        _, out, _ = self.cli("status", "--json", "--quiz", str(path), expect=0)
        return {c["id"]: c for c in json.loads(out)["components"]}["app"]["questions"]["Q5"]["level"]

    def test_adv_r4_p1_5_bytes_read_must_equal_the_must_read_total(self):
        self.assertEqual(self.q5(self.quiz()), "在用")
        self.assertEqual(self.q5(self.quiz(bytes_read=1)), "有")

    def test_adv_r4_p1_5_answer_sources_must_be_readable(self):
        path = self.quiz()
        data = json.loads(path.read_text(encoding="utf-8"))
        data["answers"]["3"]["source"] = "AGENTS.md#不存在的小节"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.q5(path), "有")

    def test_adv_r4_p1_5_snapshot_binds_open_tasks(self):
        self.task("T1", audit=False, deliver=False)
        path = self.quiz()
        self.assertEqual(self.q5(path), "在用")
        self.record("deliver", "--task", "T1", "--delivery-note-ref", "records/T1.md#交付：T1", "--head-ref", "HEAD",
                    "--at", "2026-11-20T11:00:00Z")
        self.assertEqual(self.q5(path), "有")


class P16AcceptanceTest(StatusTestCase):
    DOC = """# 对齐单：负数加法　（任务号 T1，难度 standard，风险 costly）

## 主人页
1. 我理解的需求：负数相加要对。
2. 我的判断：能做，依据 `docs/CONSTRAINTS.md#只用标准库`。

## 技术附页
| # | 条目 | 组件 | 判法 |
| 1 | 负数加法 | app | 机器：`{case}` |
{extra}
主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）
────────── 批准线（线下只追加交付说明）──────────

# 交付：T1
{item}
2. 我替你做的决定：无
"""

    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def rewrite(self, extra, item, doc=None):
        # Since r7 ruling 9 the table is read from the approved version: write the record before start.
        self.task("T1", components="app,tools", risk="costly", audit=False,
                  doc=(doc or self.DOC).format(case=ADD_NEG, extra=extra, item=item))
        self.verify(expect=0)

    def test_adv_r4_p1_6_machine_row_for_unregistered_component(self):
        self.rewrite("| 2 | 导出 | ghost | 机器：`app/tests/run_checks.py::add_basic` |",
                     f"1. [app] 负数加法 过，`{ADD_NEG}`")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("ghost" in p["reason"] or "没登记" in p["reason"] for p in report["pending"]),
                        report["pending"])

    def test_adv_r4_p1_6_component_without_any_delivery_line(self):
        # Since the root ruling on r6 §7.1 a bare 复审 in the table is legal and the delivery line names the
        # review record; tools has a valid review line, app has none.
        self.write("records/review.md", "# 复审\n\n## T1\n\n导出复审通过。\n")
        doc = self.DOC.replace(f"| 1 | 负数加法 | app | 机器：`{{case}}` |", "| 1 | 负数加法 | app | 复审 |")
        self.rewrite("| 2 | 导出 | tools | 复审 |", "1. [tools] 复审：records/review.md#T1", doc=doc)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn("没有一行归属 [app]", " ".join(report["questions"]["Q3"]["notes"]))


class P22ShortfallTest(StatusTestCase):
    def test_adv_r4_p2_2_declined_tasks_count_toward_five(self):
        self.write_profile(commit=True)
        for n in range(5):
            self.record("align", "--task", f"D{n}", "--components", "app", "--difficulty", "standard", "--risk",
                        "reversible", "--owner-minutes", "1", "--outcome", "declined")
        self.task("T1", audit=False)
        for _ in range(2):
            self.record("contact", "--task", "T1", "--components", "app", "--cause", "answer-was-available",
                        "--q", "Q1", "--summary", "s", "--evidence-ref", "e", "--answer-source", "README",
                        "--owner-minutes", "1")
        bucket2 = [s for s in self.cli_json("status")["shortfalls"] if s["bucket"] == 2]
        self.assertEqual(bucket2[0]["q"], "Q1")


class P23NodeIdTest(RepoTestCase):
    def test_adv_r4_p2_3_params_with_colons_keep_the_function(self):
        self.assertEqual(function_of("tests/a.py::test_x[left::right]"), "test_x")
        self.assertEqual(function_of("tests/a.py::T::test_y[a - b]"), "test_y")
        name = "app/tests/params.py::test_pair[left::right]"
        self.write("app/tests/params.py", "import sys\n# def test_pair\nprint('COLLECTED 1')\n"
                   f"print('PASS {name}')\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/params.py"), commit=True)
        _, out, _ = self.verify("--json", expect=0)
        self.assertEqual(json.loads(out)[0]["result"]["passed"], [name])


class P24CorrectionFuzzTest(StatusTestCase):
    def test_adv_r4_p2_4_bad_list_elements_are_validation_errors(self):
        self.write_profile(commit=True)
        self.task("T1", audit=False)
        events = ledger.read_events(ledger.ledger_path(self.root))
        align = events[0]
        audit = self.record_json("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|none")
        for target, change in ((align["id"], "components=[{}]"), (align["id"], "components=\"app\""),
                               (align["id"], "hitl_plan=[1]"), (audit["id"], "checked_scope=[1]"),
                               (audit["id"], "unauthorized=[\"x\"]"), (audit["id"], "checked_scope=[{}]")):
            with self.subTest(change):
                code, _, err = self.cli("record", "correction", "--target", target, "--set", change)
                self.assertEqual(code, 2, err)


class PureQuietTest(RepoTestCase):
    def test_adv_r4_pure_quiet_output_is_pending_not_zero(self):
        fixture = FIXTURES / "q.txt"
        self.write("app/tests/quiet.py", f"import sys\nsys.stdout.write(open({str(fixture)!r}).read())\nsys.exit(1)\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/quiet.py"), commit=True)
        self.verify()
        report = {c["id"]: c for c in self.cli_json("status")["components"]}["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("-rA" in p["reason"] for p in report["pending"]), report["pending"])
        self.assertFalse(any("0 个通过" in f["text"] for f in report["findings"]))


if __name__ == "__main__":
    unittest.main()
