"""Regression tests for the r4 review (Sol, impl_r4_review_sol), impl r5.

Named `test_adv_r5_<variant or item>_...`. Variants that check normal use (V01, V02, V07, V10, V12,
V18) are written as "normal use must pass". Written and run against 0b2a4eb first.
"""

import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from support import CALC_BUGGY, CALC_FIXED, ROOT, RepoTestCase, base_profile, judge
from test_status import ADD_NEG, StatusTestCase

from agent_ready import ledger
from agent_ready.passlist import parse_output
from agent_ready.state import repo_state_dir

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
AUTH = "# 授权\n\n## 推送授权\n\n- 动作：推送\n- 对象：origin/main\n- 范围：{scope}\n- 失效：{expires}\n"


def profile_with(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


class R5AuthorityTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.task("T1", audit=False)  # align 10:00, start 10:05, deliver 11:00 on 2026-11-20

    def test_adv_r5_v03_audit_recorded_next_day_keeps_a_valid_authority(self):
        self.write("docs/AUTH.md", AUTH.format(scope="本任务的提交", expires="2026-11-20"))
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--at", "2026-11-21T09:00:00Z",
                    "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权")
        self.assertEqual(self.levels("app")["Q6"], "在用")

    def test_adv_r5_v03_explicit_action_time_after_expiry(self):
        self.write("docs/AUTH.md", AUTH.format(scope="本任务的提交", expires="2026-11-20"))
        self.record("audit", "--task", "T1", "--auditor", "复审员",
                    "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权|2026-11-22T10:00:00Z")
        self.assertEqual(self.levels("app")["Q6"], "有")

    def test_adv_r5_v13_empty_scope_is_pending_everywhere(self):
        self.write("docs/AUTH.md", AUTH.format(scope="", expires="任务结束"))
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权")
        self.assertEqual(self.levels("app")["Q6"], "有")
        self.assertEqual(self.record_json("show", "T1")["audit"], "pending")
        self.assertEqual(self.record_json("summary")["groups"][0]["audit_pending_tasks"], 1)


class R5LedgerTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.task("T1", audit=False)  # align owner_minutes = 5
        self.write("docs/MIN.md", "# 用时\n\n## T1 用时\n\n主人说对齐只花了 3 分钟。\n")
        self.align_id = ledger.read_events(ledger.ledger_path(self.root))[0]["id"]

    def minutes(self):
        return self.record_json("show", "T1")["owner_minutes_estimate"]

    def test_adv_r5_v04_show_and_summary_drop_a_correction_whose_evidence_is_gone(self):
        self.record("correction", "--target", self.align_id, "--set", "owner_minutes=3", "--reason", "主人更正",
                    "--evidence-ref", "docs/MIN.md#T1 用时")
        self.assertEqual(self.minutes(), 3)
        (self.root / "docs/MIN.md").unlink()
        self.assertEqual(self.minutes(), 5)
        self.assertEqual(self.record_json("summary")["groups"][0]["owner_minutes_estimate"], 5)

    def test_adv_r5_v05_chained_corrections_fall_back_to_the_last_valid_value(self):
        self.record("correction", "--target", self.align_id, "--set", "owner_minutes=9")
        self.record("correction", "--target", self.align_id, "--set", "owner_minutes=8", "--reason", "主人更正",
                    "--evidence-ref", "docs/MIN.md#T1 用时")
        self.assertEqual(self.minutes(), 8)
        (self.root / "docs/MIN.md").unlink()
        self.assertEqual(self.minutes(), 9)
        self.assertEqual(self.cli("validate")[0], 1)

    def test_adv_r5_v12_concurrent_contacts_are_all_recorded(self):
        command = [sys.executable, str(ROOT / "scripts" / "agent_ready.py"), "record", "contact", "--task", "T1",
                   "--components", "app", "--cause", "new-info", "--q", "Q2", "--summary", "s", "--evidence-ref", "e",
                   "--answer-source", "a", "--owner-minutes", "1", "--repo", str(self.root)]
        processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(8)]
        codes = [p.wait() for p in processes]
        for process in processes:
            process.stdout.close()
            process.stderr.close()
        self.assertEqual(codes, [0] * 8)
        self.assertEqual(self.record_json("show", "T1")["contacts"]["unscheduled"], 8)

    def test_adv_r5_v17_enum_fields_with_wrong_types(self):
        contact = self.record_json("contact", "--task", "T1", "--components", "app", "--cause", "new-info", "--q", "Q2",
                                   "--summary", "s", "--evidence-ref", "e", "--answer-source", "a", "--owner-minutes", "1")
        defect = self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                  "--fix", "commit:HEAD", "--regression", ADD_NEG)
        status = self.record_json("status", "--task", "T1", "--status", "stopped")
        cases = ((contact["id"], 'cause=["new-info"]'), (contact["id"], 'cause={"a": 1}'), (contact["id"], "q=[1]"),
                 (self.align_id, 'outcome=["started"]'), (status["id"], 'status={"x": 1}'),
                 (defect["id"], 'from=["hitl"]'), (defect["id"], 'regression_kind=["human"]'),
                 (defect["id"], "fix=[1]"))
        for target, change in cases:
            with self.subTest(change):
                code, _, err = self.cli("record", "correction", "--target", target, "--set", change, "--reason", "r",
                                        "--evidence-ref", "docs/MIN.md#T1 用时")
                self.assertEqual(code, 2, err)

    def test_adv_r5_p2_3_hardlinked_ledger_is_refused(self):
        path = ledger.ledger_path(self.root)
        alias = self.root / "ledger-alias.jsonl"
        content = path.read_text(encoding="utf-8")
        alias.write_text(content, encoding="utf-8")  # same events, so the record itself would be valid
        path.unlink()
        os.link(str(alias), str(path))
        code, _, err = self.cli("record", "status", "--task", "T1", "--status", "stopped")
        self.assertEqual(code, 2, err)
        self.assertEqual(alias.read_text(encoding="utf-8"), content)


class R5ApprovalTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.task("T1", audit=False)

    def test_adv_r5_p1_4_rejected_approval_line(self):
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace("主人批准：同意", "主人批准：拒绝"), encoding="utf-8")
        self.assertEqual(self.levels("app")["Q2"], "有")

    def test_adv_r5_p1_4_rejection_in_the_approval_record(self):
        approvals = self.root / "records/approvals.md"
        approvals.write_text(approvals.read_text(encoding="utf-8").replace("同意了对齐单", "拒绝了对齐单"), encoding="utf-8")
        self.assertEqual(self.levels("app")["Q2"], "有")

    def test_adv_r5_v14_body_changed_after_approval_until_a_new_approval(self):
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace("负数相加要对", "负数相加要快"), encoding="utf-8")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q2"]["level"], "有")
        self.assertIn("批准后改过对齐单正文", " ".join(report["questions"]["Q2"]["notes"]))
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## T1-realign\n\n- T1 2026-11-20T10:20:00Z 主人同意改成“要快”。\n")
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", "2026-11-20T10:30:00Z", "--approval-ref", "records/approvals.md#T1-realign",
                    "--approved-at", "2026-11-20T10:20:00Z")
        self.assertEqual(self.levels("app")["Q2"], "在用")

    def test_adv_r5_v02_valid_realign_with_timezone_is_in_use(self):
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## T1-realign\n\n- T1 2026-11-20T18:20:00+08:00 主人同意缩小范围。\n")
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", "2026-11-20T10:30:00Z", "--approval-ref", "records/approvals.md#T1-realign",
                    "--approved-at", "2026-11-20T18:20:00+08:00")
        self.assertEqual(self.levels("app")["Q2"], "在用")


class R5DeliveryJudgeTest(StatusTestCase):
    DOC = """# 对齐单：负数加法　（任务号 T1，难度 standard，风险 costly）

## 主人页
1. 我理解的需求：负数相加要对。
2. 我的判断：能做，依据 `docs/CONSTRAINTS.md#只用标准库`。

## 技术附页
| # | 条目 | 组件 | 判法 |
| 1 | 负数加法 | app | 机器：`{case}` |
| 2 | 手感 | app | 人：只能现场试 |
| 3 | 导出 | tools | 人：机器无法判手感 |

主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#T1）
────────── 批准线（线下只追加交付说明）──────────

# 交付：T1
1. 每条验收：
{lines}
2. 我替你做的决定：无
"""

    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.task("T1", components="app,tools", risk="costly", audit=False)
        self.verify(expect=0)

    def deliver(self, *lines):
        self.write("records/T1.md", self.DOC.format(case=ADD_NEG, lines="\n".join(f"   - {line}" for line in lines)))
        # The body above the approval line is unchanged by design; only the delivery note differs.
        return self.status_report()["app"]

    def test_adv_r5_v06_human_lines_with_any_wording(self):
        for reason in ("只能由人现场试用", "机器无法判手感"):
            with self.subTest(reason):
                report = self.deliver(f"[app] 机器判：负数加法 过，`{ADD_NEG}`", f"[app] 人判：{reason}",
                                      "[tools] 人判：机器无法判手感")
                self.assertEqual(report["questions"]["Q3"]["level"], "在用", report["questions"]["Q3"]["notes"])
                self.assertIn(reason, json.dumps(report.get("human_judgments"), ensure_ascii=False))

    def test_adv_r5_p1_5_line_without_a_judge_label_is_pending(self):
        report = self.deliver(f"[app] 负数加法 过，`{ADD_NEG}`", "[app] 人判：只能由人现场试用", "[tools] 人判：手感")
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("判法没写" in p["reason"] for p in report["pending"]), report["pending"])

    def test_adv_r5_p1_5_human_line_needs_a_reason(self):
        report = self.deliver(f"[app] 机器判：负数加法 过，`{ADD_NEG}`", "[app] 人判：", "[tools] 人判：手感")
        self.assertEqual(report["questions"]["Q3"]["level"], "有")

    def test_adv_r5_v07_narrowed_scope_then_delivered(self):
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write("\n## T1-realign\n\n- T1 2026-11-20T10:20:00Z 主人同意只做 app。\n")
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", "2026-11-20T10:30:00Z", "--approval-ref", "records/approvals.md#T1-realign",
                    "--approved-at", "2026-11-20T10:20:00Z")
        report = self.deliver(f"[app] 机器判：负数加法 过，`{ADD_NEG}`", "[app] 人判：只能由人现场试用")
        self.assertEqual(report["questions"]["Q3"]["level"], "在用", report["questions"]["Q3"]["notes"])


class R5ReceiptTest(RepoTestCase):
    def test_adv_r5_v01_profile_only_edit_is_not_dirty(self):
        self.write_profile(commit=True)
        data = base_profile()
        data["budgets"]["untracked_max"] = 60
        self.write_profile(data)  # tracked, not committed
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q3"], "在用")

    def test_adv_r5_v11_deleted_setup_log_voids_the_receipt(self):
        self.write_profile(profile_with(setup_cmd="echo prepared"), commit=True)
        _, out, _ = self.verify("--json", expect=0)
        self.assertEqual(self.levels("app")["Q3"], "在用")
        Path(json.loads(out)[0]["setup"]["log"]).unlink()
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_adv_r5_v10_normal_cli_leaves_the_target_untouched(self):
        self.cli("init", expect=0)
        (self.root / ".agent-ready/profile.json").unlink()
        self.write_profile()
        config = hashlib.sha256((self.root / ".git/config").read_bytes()).hexdigest()
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started")
        self.verify(expect=0)
        self.cli("entropy", expect=0)
        self.cli("status", expect=0)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "?? .agent-ready/profile.json")
        self.assertEqual(hashlib.sha256((self.root / ".git/config").read_bytes()).hexdigest(), config)


class R5InjectionTest(RepoTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(profile_with(setup_cmd="echo prepared"))
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        self.fix = self.commit("fix")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")

    def defect(self, fix, at="2026-11-20T11:00:00Z", case=ADD_NEG):
        return self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                "--fix", fix, "--regression", case, "--at", at)

    def inject(self, defect_id, *extra):
        code, out, err = self.cli("verify", "--inject", defect_id, "--copy-root", str(self.copies), "--json", *extra)
        return code, (json.loads(out) if out.strip() else None), err

    def test_adv_r5_v15_deleted_current_setup_log_voids_the_injection(self):
        defect = self.defect(f"commit:{self.fix}")
        _, out, _ = self.verify("--json", expect=0)
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))
        self.assertEqual(self.levels("app")["Q4"], "被证实")
        Path(json.loads(out)[0]["setup"]["log"]).unlink()
        self.assertNotEqual(self.levels("app")["Q4"], "被证实")

    def test_adv_r5_v16_environment_failure_is_pending_not_not_applicable(self):
        check = "test -f app/build_input.txt || { echo '找不到本地构建输入 app/build_input.txt'; exit 1; }"
        self.write_profile(profile_with(setup_cmd=check))
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("break again")
        self.write("app/calc.py", CALC_FIXED)
        self.write("app/build_input.txt", "input\n")
        fix = self.commit("fix with a build input")
        defect = self.defect(f"commit:{fix}")
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertIn("环境", receipt["reason"])

    def test_adv_r5_p1_3_current_failure_is_pending_not_not_blocked(self):
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("regressed")
        defect = self.defect(f"commit:{self.fix}")
        _, receipt, _ = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))

    def test_adv_r5_v18_modified_manual_evidence_returns_the_sample(self):
        older = self.defect(f"commit:{self.fix}", at="2026-11-20T11:00:00Z")
        newer = self.defect(f"commit:{self.fix}", at="2026-11-20T12:00:00Z")
        self.verify(expect=0)
        evidence = self.base / "interface.txt"
        evidence.write_text("构建日志：接口不兼容\n", encoding="utf-8")
        self.inject(newer["id"], "--not-applicable", "接口改了", "--evidence", str(evidence), "--by", "复审员")
        evidence.write_text("改过的依据\n", encoding="utf-8")
        report = self.cli_json("status")
        notes = " ".join({c["id"]: c for c in report["components"]}["app"]["questions"]["Q4"]["notes"])
        self.assertIn(newer["id"], notes)
        self.assertIn(older["id"], notes)


class R5PendingAndQuizTest(StatusTestCase):
    def test_adv_r5_v19_blacklisted_receipt_does_not_clear_a_pending(self):
        directory = repo_state_dir(self.root) / "receipts"

        def backdate(stamp):
            path = sorted(directory.glob("rc-*.json"), key=lambda p: json.loads(p.read_text())["created_ns"])[-1]
            data = json.loads(path.read_text(encoding="utf-8"))
            data["created_at"] = stamp
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.write_profile(profile_with(safe_in_copy=False), commit=True)
        self.verify(expect=1)
        backdate("2026-11-01T00:00:00Z")
        for n in range(5):
            self.task(f"T{n}", at=f"2026-11-0{n + 2}T10:00:00Z", audit=False)
        self.write("pytest.ini", "[pytest]\naddopts = --reruns 3\n")
        self.write_profile(commit=True)
        self.verify()
        backdate("2026-11-07T12:00:00Z")
        self.write_profile(profile_with(safe_in_copy=False), commit=True)
        self.verify(expect=1)
        backdate("2026-11-08T00:00:00Z")
        pending = self.status_report()["app"]["pending"]
        self.assertTrue(any(p["blocking"] for p in pending), pending)

    def test_adv_r5_v08_one_unreadable_source_is_one_wrong_answer(self):
        self.write_profile(commit=True)
        path = self.quiz(answers={"1": True, "2": True, "3": True, "4": True, "5": True})
        data = json.loads(path.read_text(encoding="utf-8"))
        data["answers"]["2"]["source"] = "AGENTS.md#不存在的小节"
        path.write_text(json.dumps(data), encoding="utf-8")
        _, out, _ = self.cli("status", "--json", "--quiz", str(path), expect=0)
        q5 = {c["id"]: c for c in json.loads(out)["components"]}["app"]["questions"]["Q5"]
        self.assertEqual(q5["level"], "在用", q5["notes"])
        self.assertIn("第 2 题", " ".join(q5["notes"]))


class R5PytestTest(unittest.TestCase):
    def test_adv_r5_v09_nested_brackets_agree_across_report_styles(self):
        expected_pass = sorted("tests/test_nested.py::" + n for n in (
            "test_nested[a[b]]", "test_nested[[a] - b]", "test_nested[[[1, 2]] :: z]", "test_plain"))
        for name in ("nested_q_rA", "nested_rA", "nested_v"):
            with self.subTest(name):
                result = parse_output((FIXTURES / f"{name}.txt").read_text(encoding="utf-8")).as_dict()
                self.assertEqual(sorted(result["passed"]), expected_pass)
                self.assertEqual(sorted(result["failed"]), ["tests/test_nested.py::test_nested[[f] - g]"])
                self.assertEqual(result["problems"], [])


if __name__ == "__main__":
    unittest.main()
