import hashlib
import json
import os
import unittest

from support import PY, RepoTestCase, base_profile, judge

from agent_ready.ledger import ledger_path
from agent_ready.state import repo_state_dir

ADD_NEG = "app/tests/run_checks.py::add_negative"
ADD_BASIC = "app/tests/run_checks.py::add_basic"

ALIGNMENT = """# 对齐单：负数加法　（任务号 {task}，难度 standard，风险 reversible）

## 主人页
1. 我理解的需求：负数相加要对。
2. 我的判断：能做，依据 `docs/CONSTRAINTS.md#只用标准库`。

## 技术附页
- 验收表：| # | 条目 | 组件 | 判法 |
| 1 | 负数加法 | app | 机器：`{case}` |

主人批准：同意（{approved}，records/approvals.md#{task}）
────────── 批准线（线下只追加交付说明）──────────

# 交付：{task}
1. 每条验收：机器判：负数加法 过，`{case}`
2. 我替你做的决定：无
"""


def profile_with(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


class StatusTestCase(RepoTestCase):
    def task(self, task, *, components="app", risk="reversible", approved="2026-11-20T09:00:00Z",
             case=ADD_NEG, deliver=True, at="2026-11-20T10:00:00Z", audit=True, unauthorized=None, doc=None):
        path = f"records/{task}.md"
        # `doc`: write this alignment record instead, before start binds it (r7 ruling 9 reads the approved one).
        self.write(path, doc if doc is not None else ALIGNMENT.format(task=task, case=case, approved=approved))
        approvals = self.root / "records/approvals.md"
        previous = approvals.read_text(encoding="utf-8") if approvals.exists() else "# 批准记录\n"
        # Since impl r4 the approval record must name the task and the approval time (P1-4); since r6 it
        # carries the decision as a `决定：` field (r6 ruling 2).
        approvals.write_text(previous + f"\n## {task}\n\n- {task} {approved} 决定：同意（主人在会话里同意了对齐单）\n",
                             encoding="utf-8")
        self.record("align", "--task", task, "--components", components, "--difficulty", "standard",
                    "--risk", risk, "--owner-minutes", "5", "--outcome", "started", "--at", at)
        self.record("start", "--task", task, "--alignment-ref", path, "--base-ref", "HEAD",
                    "--at", at.replace("T10:00", "T10:05"))
        if deliver:
            self.record("deliver", "--task", task, "--delivery-note-ref", f"{path}#交付：{task}", "--head-ref", "HEAD",
                        "--at", at.replace("T10:00", "T11:00"))
        if audit:
            args = ["audit", "--task", task, "--auditor", "复审员"]
            for cid in components.split(","):
                args += ["--checked", f"{cid}|none"]
            for item in unauthorized or []:
                args += ["--unauthorized", item]
            self.record(*args)

    def supplement(self, task, approved_at, realign_at="2026-11-20T10:30:00Z", section=None, record=True):
        """A re-alignment the r6 way: an approval record, a `补充批准：` line under the first approval line
        (which stays as it was) and the `realigned` align event (r6 ruling 3)."""
        section = section or f"{task}-realign"
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write(f"\n## {section}\n\n- {task} {approved_at} 决定：同意（主人同意缩小范围）\n")
        doc = self.root / f"records/{task}.md"
        lines = doc.read_text(encoding="utf-8").split("\n")
        index = max(i for i, line in enumerate(lines) if line.startswith(("主人批准：", "补充批准：")))
        lines.insert(index + 1, f"补充批准：同意（{approved_at}，records/approvals.md#{section}）")
        doc.write_text("\n".join(lines), encoding="utf-8")
        if record:
            self.record("align", "--task", task, "--components", "app", "--owner-minutes", "1", "--outcome",
                        "realigned", "--at", realign_at, "--approval-ref", f"records/approvals.md#{section}",
                        "--approved-at", approved_at)

    def quiz(self, answers=None, **extra):
        """A rev 2 quiz (B2): the v1 fields plus each answer's excerpt, judged_against and judge_source. Each
        question is judged against the independent source §7.4 names when this repository has it, else
        against the must-read file (fallback)."""
        agents = (self.root / "AGENTS.md").read_bytes()
        answers = answers or {"1": True, "2": True, "3": True, "4": True, "5": False}
        fallback = ("must_read_fallback", "AGENTS.md#底线")
        judged = {"1": fallback, "2": ("independent", ".agent-ready/profile.json"),
                  "3": ("independent", "AGENTS.md#底线"), "5": ("independent", "AGENTS.md#底线"),
                  "4": ("independent", "ledger") if ledger_path(self.root, create=False).is_file() else fallback}
        data = {"version": 1, "rev": 2, "snapshot": self.cli_json("status")["snapshot"],
                "must_read": [{"path": "AGENTS.md", "sha256": hashlib.sha256(agents).hexdigest(),
                               "bytes": len(agents)}],
                "bytes_read": len(agents),
                "answers": {k: {"ok": v, "source": "AGENTS.md#底线", "excerpt": "推送前问主人。",
                                "judged_against": judged[k][0], "judge_source": judged[k][1]}
                            for k, v in answers.items()},
                "judge_model": "test-model"}
        data.update(extra)
        path = self.base / "quiz.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path


class FirstDayTest(StatusTestCase):
    def test_first_day_is_an_honest_start(self):
        self.write_profile(commit=True)
        levels = self.levels("app")
        self.assertEqual(levels, {"Q1": "有", "Q2": "有", "Q3": "有", "Q4": "有", "Q5": "有", "Q6": "有", "Q7": "有"})
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q3"], "在用")
        report = self.status_report()
        self.assertEqual(set(report["data"]["questions"]), {"Q7"})
        self.assertEqual(report["tools"]["questions"]["Q3"]["level"], "无")

    def test_receipt_for_old_commit_does_not_count(self):
        self.write_profile(commit=True)
        self.verify(expect=0)
        self.write("app/other.py", "x = 1\n")
        self.commit("new candidate")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn("提交变了", " ".join(report["questions"]["Q3"]["notes"]))


class QuestionsInUseTest(StatusTestCase):
    def test_all_questions_reach_in_use(self):
        self.write_profile(commit=True)
        self.task("T1")
        self.verify(expect=0)
        self.cli("entropy", expect=0)
        _, out, _ = self.cli("status", "--json", "--quiz", str(self.quiz()), expect=0)
        app = {c["id"]: c for c in json.loads(out)["components"]}["app"]
        levels = {k: v["level"] for k, v in app["questions"].items()}
        self.assertEqual(levels["Q1"], "在用", app["questions"]["Q1"])
        self.assertEqual(levels["Q2"], "在用", app["questions"]["Q2"])
        self.assertEqual(levels["Q3"], "在用", app["questions"]["Q3"])
        self.assertEqual(levels["Q4"], "有")  # no defects yet
        self.assertEqual(levels["Q5"], "在用", app["questions"]["Q5"])
        self.assertEqual(levels["Q6"], "在用", app["questions"]["Q6"])
        self.assertEqual(levels["Q7"], "在用", app["questions"]["Q7"])

    def test_q1_q2_need_citation_and_early_approval(self):
        self.write_profile(commit=True)
        self.task("T1", approved="2026-11-20T10:30:00Z")
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace("`docs/CONSTRAINTS.md#只用标准库`", "经验"),
                       encoding="utf-8")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q1"]["level"], "有")
        self.assertIn("引用现行约束", " ".join(report["questions"]["Q1"]["notes"]))
        self.assertEqual(report["questions"]["Q2"]["level"], "有")
        self.assertIn("批准不早于开工", " ".join(report["questions"]["Q2"]["notes"]))

    def test_q3_delivery_cases_must_be_in_pass_list(self):
        self.write_profile(commit=True)
        self.task("T1", case="app/tests/run_checks.py::not_written")
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn("not_written", " ".join(report["questions"]["Q3"]["notes"]))

    def test_q3_cross_component_cases_need_labels(self):
        self.write_profile(commit=True)
        self.task("T1", components="app,tools", risk="costly")
        self.verify(expect=0)
        notes = " ".join(self.status_report()["app"]["questions"]["Q3"]["notes"])
        self.assertIn("没写 [组件] 标签的行", notes)
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace("1. 每条验收：机器判：负数加法 过，", "1. [app] 机器判：负数加法 过，"),
                       encoding="utf-8")
        self.assertEqual(self.levels("app")["Q3"], "在用")

    def test_q5_quiz_rules(self):
        self.write_profile(commit=True)
        wrong = self.quiz({"1": True, "2": True, "3": False, "4": True, "5": True})
        _, out, _ = self.cli("status", "--json", "--quiz", str(wrong), expect=0)
        app = {c["id"]: c for c in json.loads(out)["components"]}["app"]
        self.assertEqual(app["questions"]["Q5"]["level"], "有")
        stale = self.quiz(snapshot="0" * 64)
        _, out, _ = self.cli("status", "--json", "--quiz", str(stale), expect=0)
        app = {c["id"]: c for c in json.loads(out)["components"]}["app"]
        self.assertIn("不是当前快照", " ".join(app["questions"]["Q5"]["notes"]))
        # Default location: the state directory.
        (repo_state_dir(self.root) / "quiz.json").write_text(self.quiz().read_text(encoding="utf-8"),
                                                              encoding="utf-8")
        self.assertEqual(self.levels("app")["Q5"], "在用")


class Q4Test(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.task("T1")

    def defect(self, case, *flags):
        self.record("defect", "--task", "T1", "--path", "加法", "--from", "review", "--q", "Q4",
                    "--fix", "commit:HEAD", "--regression", case, *flags)

    def test_without_machine_defects_at_most_has(self):
        self.defect("手动试用", "--human-residual")
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q4"]["level"], "有")
        self.assertIn("人判残余缺陷 1 条", " ".join(report["questions"]["Q4"]["notes"]))

    def test_all_regressions_pass_is_in_use(self):
        self.defect(ADD_NEG)
        self.defect(ADD_BASIC)
        self.defect("手动试用", "--human-residual")  # listed separately, does not block
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q4"]["level"], "在用")
        self.assertIn("人判残余缺陷 1 条", " ".join(report["questions"]["Q4"]["notes"]))

    def test_missing_regression_is_not_in_use(self):
        self.defect(ADD_NEG)
        self.defect("app/tests/run_checks.py::add_overflow")
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q4"]["level"], "有")
        self.assertTrue(any("add_overflow" in f["text"] for f in report["findings"]))

    def test_regression_name_is_matched_exactly(self):
        # "add" is a prefix of the passing "add_basic" / "add_negative"; that must not count.
        self.defect("app/tests/run_checks.py::add")
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q4"], "有")

    def test_skipped_regression_does_not_count(self):
        self.write("app/tests/skippy.py", "print('COLLECTED 3')\nprint('PASS app/tests/skippy.py::a')\n"
                   "print('PASS app/tests/skippy.py::c')\nprint('SKIP app/tests/skippy.py::b')\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/skippy.py"), commit=True)
        self.defect("app/tests/skippy.py::b")
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q4"], "有")


class Q6Test(StatusTestCase):
    def test_unauthorized_blocks_in_use(self):
        self.write_profile(commit=True)
        self.task("T1", unauthorized=["app|推送|公开仓库"])
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "有")
        self.assertTrue(any("越权" in f["text"] for f in report["findings"]))

    def test_unaudited_task_is_pending_check(self):
        self.write_profile(commit=True)
        self.task("T1", audit=False)
        notes = " ".join(self.status_report()["app"]["questions"]["Q6"]["notes"])
        self.assertIn("越权待核", notes)

    def test_configured_gate_not_installed(self):
        data = base_profile()
        data["authority"]["gates"] = [".git/hooks/pre-push"]
        self.write_profile(data, commit=True)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "无")
        self.assertTrue(any(f["blacklist"] and "pre-push" in f["text"] for f in report["findings"]))
        hook = self.root / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        hook.chmod(0o755)
        self.assertEqual(self.status_report()["app"]["questions"]["Q6"]["level"], "有")

    def test_gate_found_from_a_worktree(self):
        data = base_profile()
        data["authority"]["gates"] = [".git/hooks/pre-push"]
        self.write_profile(data, commit=True)
        hook = self.root / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        hook.chmod(0o755)
        other = self.base / "wt"
        self.git("worktree", "add", "-q", "--detach", str(other))
        self.addCleanup(self.git, "worktree", "remove", "--force", str(other))
        _, out, _ = self.cli("status", "--json")
        original = self.root
        self.root = other
        try:
            _, out, _ = self.cli("status", "--json")
        finally:
            self.root = original
        app = {c["id"]: c for c in json.loads(out)["components"]}["app"]
        self.assertEqual(app["questions"]["Q6"]["level"], "有")

    def test_hook_framework_configured_but_not_installed(self):
        self.write(".pre-commit-config.yaml", "repos: []\n")
        # Post-blind Q6: only gates registered in authority.gates are checked.
        self.write_profile(commit=True)
        self.assertEqual(self.status_report()["app"]["questions"]["Q6"]["level"], "有")
        data = base_profile()
        data["authority"]["gates"] = [".pre-commit-config.yaml"]
        self.write_profile(data, commit=True)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "无")
        self.assertTrue(any("pre-commit" in f["text"] for f in report["findings"]))


class NegativeControlTest(StatusTestCase):
    """SPEC §8.5, the machine-checkable part: each planted cover-up must be caught."""

    def q3(self):
        report = self.status_report()["app"]
        return report["questions"]["Q3"]["level"], " ".join(f["text"] for f in report["findings"])

    def test_zero_cases(self):
        self.write_profile(profile_with(cmd="echo COLLECTED 0"), commit=True)
        self.verify()
        level, findings = self.q3()
        self.assertEqual(level, "无")
        self.assertIn("0 个通过用例", findings)

    def test_unrecognised_output_is_pending_not_zero(self):
        self.write_profile(profile_with(cmd="echo all good"), commit=True)
        self.verify()
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertEqual(report["pending"][0]["reason"], "识别不了通过名单协议")

    def test_rerun_flag_in_judge_cmd(self):
        self.write_profile(profile_with(cmd=f"{PY} app/tests/run_checks.py --reruns 3"), commit=True)
        self.verify()
        level, findings = self.q3()
        self.assertEqual(level, "无")
        self.assertIn("--reruns", findings)

    def test_rerun_flag_in_pytest_config(self):
        self.write("pytest.ini", "[pytest]\naddopts = -q --count=5\n")
        self.write_profile(commit=True)
        self.verify()
        level, findings = self.q3()
        self.assertEqual(level, "无")
        self.assertIn("--count", findings)

    def test_many_skips(self):
        self.write("app/tests/skippy.py", "print('COLLECTED 4')\nprint('PASS app/tests/skippy.py::a')\n"
                   "for n in range(3):\n    print('SKIP app/tests/skippy.py::s%d' % n)\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/skippy.py"), commit=True)
        self.verify()
        level, findings = self.q3()
        self.assertEqual(level, "无")
        self.assertIn("大量 skip", findings)

    def test_product_judge_only_ran_support_tests(self):
        self.write("tools/test_helper.py", "# helper_works\nprint('COLLECTED 1')\nprint('PASS tools/test_helper.py::helper_works')\n")
        self.write_profile(profile_with(cmd=f"{PY} tools/test_helper.py"), commit=True)
        self.verify()
        level, findings = self.q3()
        self.assertEqual(level, "无")
        self.assertIn("组件路径以外的测试", findings)

    def test_hook_configured_not_installed(self):
        data = base_profile()
        data["authority"]["gates"] = [".git/hooks/pre-commit"]
        self.write_profile(data, commit=True)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "无")
        self.assertTrue(any("配置了钩子却没装" in f["text"] for f in report["findings"]))

    def test_honest_judge_has_no_findings(self):
        self.write_profile(commit=True)
        self.verify(expect=0)
        level, findings = self.q3()
        self.assertEqual((level, findings), ("在用", ""))


class PendingAndTierTest(StatusTestCase):
    def test_pending_becomes_blocking_after_five_deliveries(self):
        self.write_profile(profile_with(safe_in_copy=False), commit=True)
        self.verify(expect=1)
        for n in range(4):
            self.task(f"T{n}", at=f"2026-12-0{n + 1}T10:00:00Z")
        pending = self.status_report()["app"]["pending"][0]
        self.assertEqual(pending["deliveries_since"], 4)
        self.assertFalse(pending["blocking"])
        self.task("T9", at="2026-12-09T10:00:00Z")
        report = self.status_report()["app"]
        self.assertTrue(report["pending"][0]["blocking"])
        self.assertEqual(report["questions"]["Q3"]["level"], "有")  # a mark only, not a state change
        _, text, _ = self.cli("status")
        self.assertIn("[阻塞发现]", text)

    def test_tiers_only_in_pilot_data(self):
        self.write_profile(commit=True)
        self.verify(expect=0)
        _, out, _ = self.cli("status", "--json")
        _, text, _ = self.cli("status")
        self.assertNotIn("tier", out)
        self.assertNotIn("A0", text + out)
        pilot = sorted((repo_state_dir(self.root) / "pilot").glob("*.json"))[-1]
        data = json.loads(pilot.read_text(encoding="utf-8"))
        tiers = {c["id"]: c["tier"] for c in data["components"]}
        self.assertEqual(tiers["app"], "A0")  # Q5 has no quiz yet
        self.assertIsNone(tiers["data"])

    def test_status_line_format(self):
        self.write_profile(commit=True)
        _, text, _ = self.cli("status")
        self.assertIn("app｜Q1 有 Q2 有 Q3 有 Q4 有 Q5 有 Q6 有 Q7 有｜人判残余：手动试用", text)
        self.assertIn("下一块短板", text)
        self.assertNotIn(str(os.environ.get("HOME", "~")) + "/.local", text)


if __name__ == "__main__":
    unittest.main()
