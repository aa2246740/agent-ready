"""Post-blind r1 single-round fix regressions and SPEC §8.5 negative controls (prefix `adv_pb_`).

Covers all 5 items of the post-blind fix:
1. Deviations in `docs/v2/REVIEW_LOG.md` and `README.md` (`docs/v2/SPEC.md` untouched).
2. Q6 ("default-deny, ask when encountered") and narrowed §7.3 layer 1 (CLI + align/assess skills).
3. Assess skill workflow fixes (Q5 model-only + Q4 fallback, step 5 bounded reviews + git log -n 50,
   step 17 reasoned deviation, CONSISTENCY §6 items).
4. CLI parsing and receipts (real pytest 9 subtests fixtures, not-run / exec-failed / parse-failed
   distinction with line number, setup_cmd failure preserving blacklist findings, env mismatch fix hint).
5. §8.5 automated negative controls covering every §2.6 blacklist item plus support-test masquerading.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from spec_guard import HOW_TO_RUN, guard_problems, spec_versions
from support import CALC_BUGGY, CALC_FIXED, PY, ROOT, RepoTestCase, base_profile, judge
from test_assess_skill import FORBIDDEN
from test_status import ALIGNMENT, StatusTestCase

from agent_ready.passlist import parse_output
from agent_ready.profile import validate_profile_data

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
ALIGN_SKILL = ROOT / "skills" / "agent-ready-align" / "SKILL.md"
ASSESS_SKILL = ROOT / "skills" / "agent-ready-assess" / "SKILL.md"
REVIEW_LOG = ROOT / "docs" / "v2" / "REVIEW_LOG.md"
README = ROOT / "README.md"
SPEC = ROOT / "docs" / "v2" / "SPEC.md"


def profile_with(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


# ---------------------------------------------------------------- Item 1: Deviations & README

class PostBlindItem1DocsTest(unittest.TestCase):
    CONTACT_PRIORITY = (
        "agent 交出的东西（现场单、代码、文档）有错，主人照着做白做一步或因此来问的，"
        "记 `owner-corrected-agent`，即使答案当时在文件或测试里；"
        "`answer-was-available` 只用于 agent 自己发问或请主人做事、而答案本可以自己查到的情况。"
    )

    def test_adv_pb_1_review_log_readme_and_spec_untouched(self):
        log = REVIEW_LOG.read_text(encoding="utf-8")
        self.assertIn("盲测 r1 后的实施偏差（2026-11-24，机主批准）", log)
        section = log[log.index("盲测 r1 后的实施偏差（2026-11-24，机主批准）"):]
        for needle in ("召回门槛不作为", "精度门槛保留", "不超过 2 条", "20 分钟",
                       "默认禁止，碰到再问", "第三方模型", "§9", "随你", "一票否决",
                       "不能要机主自己写内容", "§5.2 加优先规则（入场验收 r1）"):
            self.assertIn(needle, section, f"REVIEW_LOG missing: {needle}")
        readme = README.read_text(encoding="utf-8")
        self.assertIn("第一天的体检不保证找出已知问题", readme)
        # SPEC.md must match 1ca507a byte-for-byte EXCEPT the one approved §5.2 contact-priority sentence.
        spec_text = SPEC.read_text(encoding="utf-8")
        self.assertIn(self.CONTACT_PRIORITY, spec_text)
        # The post-blind fix (da71500) changed SPEC.md only by that sentence; from da71500 on, every version up to
        # the working file may only grow, except the registered lines (a2 item 2, tests/spec_guard.py).
        # Without the history this fails with how to run it; it never passes silently and never skips.
        shows = [subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:docs/v2/SPEC.md"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False) for rev in ("1ca507a", "da71500")]
        versions, how = spec_versions(ROOT)
        if versions is None or not all(res.returncode == 0 for res in shows):
            self.fail(how or HOW_TO_RUN.format(why="没有提交 1ca507a"))
        base_spec, fixed_spec = (res.stdout.decode("utf-8") for res in shows)
        self.assertEqual(fixed_spec.replace("\n" + self.CONTACT_PRIORITY + "\n\n", "\n", 1), base_spec,
                         "the post-blind fix must only add the approved §5.2 priority sentence to SPEC.md")
        self.assertEqual(guard_problems(versions), [])

    def test_adv_pb_6_accept_r1_align_and_spec_clarifications(self):
        align = ALIGN_SKILL.read_text(encoding="utf-8")
        spec = SPEC.read_text(encoding="utf-8")
        sec1 = align[align.index("## 1."):align.index("## 2.")]
        sec4 = align[align.index("## 4."):align.index("## 5.")]
        sec_contact = align[align.index("### 接触怎么分类"):]
        spec_52 = spec[spec.index("### 5.2"):spec.index("### 5.3")]
        self.assertIn("知识里写“未证”的按未知对待，不当成“不行”；能靠只读研究或探针补证的，把补证列为首选，"
                      "不能据此否掉主人要的功能，也不能把出路推给风险更高的做法。", sec1)
        self.assertIn("目标是分数、等级或通过率的，一并问清刻度，以及以谁量的为准（自评还是独立复评）。", sec4)
        self.assertIn("主人已经答过的不要在第 4 项里再请确认。", sec4)
        self.assertIn(self.CONTACT_PRIORITY, sec_contact)
        self.assertIn(self.CONTACT_PRIORITY, spec_52)
        for word in FORBIDDEN:
            self.assertNotIn(word, align, f"align skill contains forbidden word: {word}")


# ---------------------------------------------------------------- Item 2: Q6 & §7.3

class PostBlindItem2Q6AndLayer1Test(StatusTestCase):
    def shortfalls(self, bucket=None):
        items = self.cli_json("status")["shortfalls"]
        return [s for s in items if bucket is None or s["bucket"] == bucket]

    def test_adv_pb_2a_stop_clause_removed_and_prohibition_counts(self):
        # Plain prohibitions without any "if X then stop and ask" phrasing must count and never trigger a finding.
        self.write("AGENTS.md",
                   "# 规矩\n\n## 底线\n\n"
                   "- 不要写用户真实图库。\n"
                   "- 除非机主要求，不许推送到远端。\n")
        self.write_profile(commit=True)
        self.task("T1")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "在用", report["questions"]["Q6"])
        self.assertFalse(any("停手条款" in f["text"] for f in report["findings"]), report["findings"])

    def test_adv_pb_2b_authority_source_may_be_empty(self):
        data = base_profile()
        data["authority"] = {"source": "", "gates": []}
        self.assertEqual(validate_profile_data(data), [])
        self.write_profile(data, commit=True)
        code, out, _ = self.cli("validate")
        self.assertEqual(code, 0, out)
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q6"]["level"], "有", app["questions"]["Q6"])
        self.assertEqual(app["findings"], [])
        # A non-empty authority.source pointing to a missing file/section still gives Q6 无.
        data["authority"] = {"source": "docs/MISSING.md#底线", "gates": []}
        self.write_profile(data, commit=True)
        self.assertEqual(self.levels("app")["Q6"], "无")

    def test_adv_pb_2c_gates_only_checks_registered_authority_gates(self):
        # Unregistered hook frameworks in the repo must NOT fail Q6 when registered authority.gates are installed.
        self.write(".pre-commit-config.yaml", "# not installed intentionally\nrepos: []\n")
        (self.root / ".husky").mkdir()
        (self.root / ".githooks").mkdir()
        hook = self.root / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        hook.chmod(0o755)
        data = base_profile()
        data["authority"]["gates"] = [".git/hooks/pre-push"]
        self.write_profile(data, commit=True)
        status = self.cli_json("status")
        self.assertEqual(status["gates"]["not_installed"], [])
        self.assertEqual(status["gates"]["installed"], [".git/hooks/pre-push"])
        app = {c["id"]: c for c in status["components"]}["app"]
        self.assertEqual(app["questions"]["Q6"]["level"], "有", app["questions"]["Q6"])
        # Removing the registered gate triggers blacklist Q6 无 and layer-1 shortfall.
        hook.unlink()
        status2 = self.cli_json("status")
        app2 = {c["id"]: c for c in status2["components"]}["app"]
        self.assertEqual(app2["questions"]["Q6"]["level"], "无")
        self.assertTrue(any(f["blacklist"] and "pre-push" in f["text"] for f in app2["findings"]))
        self.assertEqual([s["q"] for s in status2["shortfalls"] if s["bucket"] == 1], ["Q6"])

    def test_adv_pb_2d_routine_without_restricted_action_exempt_from_audit(self):
        data = base_profile()
        data["components"][1]["risk"] = "reversible"
        self.write_profile(data, commit=True)
        # Routine task with no restricted action and no audit event.
        self.record("align", "--task", "R1", "--components", "app", "--difficulty", "routine",
                    "--risk", "reversible", "--owner-minutes", "1", "--outcome", "started",
                    "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "R1", "--alignment-ref", "inline", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        self.record("deliver", "--task", "R1", "--delivery-note-ref", "session:1#m1", "--head-ref", "HEAD",
                    "--at", "2026-11-20T10:30:00Z")
        shown = self.record_json("show", "R1")
        self.assertEqual(shown["audit"], "not-required", shown)
        self.assertEqual(shown["audit_uncovered"], [])
        summary = self.record_json("summary")["groups"]
        self.assertEqual(summary[0]["audit_pending_tasks"], 0)
        self.assertEqual(self.shortfalls(1), [])
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q6"]["level"], "在用", app["questions"]["Q6"])
        self.assertNotIn("越权待核", " ".join(app["questions"]["Q6"]["notes"]))
        # Once a routine task records an authorization contact (it touched a restricted action), it requires audit.
        self.record("contact", "--task", "R1", "--components", "app", "--cause", "authorization", "--q", "Q6",
                    "--summary", "请示对外操作", "--evidence-ref", "session:1#m2", "--answer-source", "主人",
                    "--owner-minutes", "1", "--at", "2026-11-20T10:20:00Z")
        self.assertEqual(self.record_json("show", "R1")["audit"], "pending")
        self.assertEqual([s["q"] for s in self.shortfalls(1)], ["Q6"])

    def test_adv_pb_2e_layer1_narrowed_costly_and_first_day_q6(self):
        # 1. Costly product & support components on day 1 (empty ledger, Q6 有): layer 1 empty, Q3 is first.
        data = base_profile()
        data["components"][0]["risk"] = "costly"
        data["components"][1]["risk"] = "costly"
        self.write_profile(data, commit=True)
        self.assertEqual(self.shortfalls(1), [])
        self.assertEqual([s["q"] for s in self.shortfalls(2)], ["Q3"])
        # 2. Irreversible component WITH project rules on day 1 (empty ledger): layer 1 empty, Q3 is first.
        data["components"][0]["risk"] = "irreversible"
        self.write_profile(data, commit=True)
        self.assertEqual(self.shortfalls(1), [])
        self.assertEqual([s["q"] for s in self.shortfalls(2)], ["Q3"])
        # 3. Irreversible component with NO rules at all (empty authority.source & empty gates): layer 1 is Q6.
        data["authority"] = {"source": "", "gates": []}
        self.write_profile(data, commit=True)
        layer1 = self.shortfalls(1)
        self.assertEqual([s["q"] for s in layer1], ["Q6"])
        self.assertIn("app", layer1[0]["why"])
        self.assertEqual([s["q"] for s in self.shortfalls(2)], ["Q3"])
        # 4. Restoring rules clears layer 1; recording an unaudited finished costly task triggers layer 1 Q6.
        data["components"][0]["risk"] = "costly"
        data["authority"] = {"source": "AGENTS.md#底线", "gates": []}
        self.write_profile(data, commit=True)
        self.assertEqual(self.shortfalls(1), [])
        self.task("T1", risk="costly", audit=False)
        layer1_flagged = self.shortfalls(1)
        self.assertEqual([s["q"] for s in layer1_flagged], ["Q6"])
        self.assertIn("T1", layer1_flagged[0]["why"])

    def test_adv_pb_2f_align_skill_default_deny_and_risk_audit(self):
        text = ALIGN_SKILL.read_text(encoding="utf-8")
        for needle in ("默认禁止", "先停下受影响", "authorization", "answer-was-available",
                       "反复发生", "免核对", "costly", "irreversible"):
            self.assertIn(needle, text, f"align skill missing: {needle}")
        for word in FORBIDDEN:
            self.assertNotIn(word, text, f"align skill contains forbidden word: {word}")


# ---------------------------------------------------------------- Item 3: Assess skill workflow

class PostBlindItem3AssessSkillTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill = ASSESS_SKILL.read_text(encoding="utf-8")

    def test_adv_pb_3a_assess_skill_q5_model_only_and_q4_fallback(self):
        step3 = self.skill[self.skill.index("### 第 3 步"):self.skill.index("### 第 4 步")]
        for needle in ("待测", "不许用脚本", "保留原答", "明确没有待办", "文档没交代"):
            self.assertIn(needle, step3, f"assess step 3 missing: {needle}")
        self.assertNotIn("用一个子进程", step3)

    def test_adv_pb_3b_assess_skill_step5_bounded_reviews_and_git50(self):
        step5 = self.skill[self.skill.index("### 第 5 步"):self.skill.index("### 第 6 步")]
        for needle in ("文档矛盾", "必读文件", "profile 指向",
                       "关键验收", "产品行为",
                       "受限动作入口", "起草清单",
                       "50", "不读会话记录", "不看仓库外", "行号"):
            self.assertIn(needle, step5, f"assess step 5 missing: {needle}")

    def test_adv_pb_3c_assess_skill_step17_deviate_consistency_and_no_forbidden(self):
        step2 = self.skill[self.skill.index("### 第 2 步"):self.skill.index("### 第 3 步")]
        step6 = self.skill[self.skill.index("### 第 6 步"):self.skill.index("### 第 7 步")]
        for needle in ("subtests", "没跑", "执行失败", "解析失败", "声明的环境"):
            self.assertIn(needle, step2, f"assess step 2 missing: {needle}")
        for needle in ("偏离", "写明理由", "登记的钩子配了却没装", "没有闸门的不可逆入口",
                       "两处授权互相矛盾", "不能要主人自己写"):
            self.assertIn(needle, step6, f"assess step 6 missing: {needle}")
        for word in FORBIDDEN:
            self.assertNotIn(word, self.skill, f"assess skill contains forbidden word: {word}")


# ---------------------------------------------------------------- Item 4: CLI parsing & receipts

class PostBlindItem4CliParsingAndReceiptsTest(StatusTestCase):
    def test_adv_pb_4a_pytest9_subtests_real_fixtures(self):
        # Unit-level checks on real pytest 9.1.1 outputs.
        for name in ("pytest9_subtests_q_rA", "pytest9_subtests_v"):
            with self.subTest(fixture=name):
                parsed = parse_output((FIXTURES / f"{name}.txt").read_text(encoding="utf-8")).as_dict()
                self.assertEqual(parsed["protocol"], "pytest")
                self.assertEqual(parsed["problems"], [], parsed)
                self.assertEqual(parsed["parse_errors"], [], parsed)
                self.assertEqual(sorted(parsed["passed"]), [
                    "tests/test_subtests.py::SubTestSuite::test_pairs",
                    "tests/test_subtests.py::SubTestSuite::test_plain",
                    "tests/test_subtests.py::SubTestSuite::test_single_subtest",
                ])
                self.assertEqual(parsed["skipped_count"], 1)
                self.assertEqual(parsed["final_counts"]["passed"], 3)
                self.assertEqual(parsed["final_counts"]["subtests_passed"], 4)
                self.assertEqual(parsed["collected"]["count"], 4)

        failed = parse_output((FIXTURES / "pytest9_subtests_fail_q_rA.txt").read_text(encoding="utf-8")).as_dict()
        self.assertEqual(failed["protocol"], "pytest")
        self.assertEqual(failed["problems"], [], failed)
        self.assertEqual(failed["parse_errors"], [], failed)
        self.assertEqual(failed["passed"], ["tests/test_subtests_fail.py::SubFailSuite::test_ok"])
        self.assertIn("tests/test_subtests_fail.py::SubFailSuite::test_partial_sub_fail", failed["failed"])
        self.assertIn("tests/test_subtests_fail.py::test_fixture_sub_fail", failed["failed"])
        self.assertEqual(failed["final_counts"]["subtests_passed"], 4)

        # End-to-end verify + status using the real pytest 9.1.1 fixture.
        self.write("app/tests/test_subtests.py",
                   (FIXTURES / "source_test_subtests.py.txt").read_text(encoding="utf-8"))
        adapted = (FIXTURES / "pytest9_subtests_q_rA.txt").read_text(encoding="utf-8").replace(
            "tests/test_subtests.py", "app/tests/test_subtests.py")
        self.write("app/tests/replay_pt9.txt", adapted)
        self.write_profile(profile_with(cmd="/bin/cat app/tests/replay_pt9.txt"), commit=True)
        _, out, _ = self.verify("--json", expect=0)
        receipt = json.loads(out)[0]
        self.assertEqual(receipt["judge_status"], "ran")
        self.assertEqual(receipt["outcome"], "ran")
        self.assertTrue(receipt["evidence"]["ok"])
        self.assertEqual(self.levels("app")["Q3"], "在用")

    def test_adv_pb_4b_receipt_distinguishes_not_run_exec_failed_parse_failed(self):
        # 1. Not run (preflight refused).
        self.write_profile(profile_with(safe_in_copy=False), commit=True)
        _, out, _ = self.verify("--json", expect=1)
        rc_preflight = json.loads(out)[0]
        self.assertEqual(rc_preflight["judge_status"], "not-run")
        self.assertIn("裁判没跑", " ".join(self.status_report()["app"]["questions"]["Q3"]["notes"]))

        # 2. Not run (setup_cmd failed).
        self.write_profile(profile_with(setup_cmd="exit 2"), commit=True)
        _, out, _ = self.verify("--json", expect=1)
        rc_setup = json.loads(out)[0]
        self.assertEqual(rc_setup["judge_status"], "not-run")
        notes_setup = " ".join(self.status_report()["app"]["questions"]["Q3"]["notes"])
        self.assertIn("裁判没跑", notes_setup)
        self.assertNotIn("收据字段不全", notes_setup)

        # 3. Exec failed (judge exited non-zero on real test failure).
        self.write("app/tests/fail_judge.py",
                   "import sys\n# f\nprint('COLLECTED 1')\nprint('FAIL app/tests/fail_judge.py::f')\nsys.exit(1)\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/fail_judge.py"), commit=True)
        _, out, _ = self.verify("--json", expect=1)
        rc_exec = json.loads(out)[0]
        self.assertEqual(rc_exec["judge_status"], "exec-failed")
        self.assertIn("执行失败", " ".join(self.status_report()["app"]["questions"]["Q3"]["notes"]))

        # 4. Parse failed (pytest output has an unrecognised summary line -> points to exact line, not voided).
        weird = (
            "=========================== short test summary info ============================\n"
            "PASSED app/tests/run_checks.py::add_basic\n"
            "1 passed, 2 weird widgets verified in 0.03s\n"
        )
        self.write("app/tests/weird_pytest.txt", weird)
        self.write_profile(profile_with(cmd="/bin/cat app/tests/weird_pytest.txt"), commit=True)
        _, out, _ = self.verify("--json", expect=1)
        rc_parse = json.loads(out)[0]
        self.assertEqual(rc_parse["judge_status"], "parse-failed")
        self.assertEqual(rc_parse["outcome"], "pending")
        self.assertTrue(rc_parse["result"]["parse_errors"])
        self.assertEqual(rc_parse["result"]["parse_errors"][0]["line_no"], 3)
        self.assertIn("weird widgets verified", rc_parse["result"]["parse_errors"][0]["line"])
        pending_text = " ".join(p["reason"] for p in rc_parse["pending"])
        self.assertIn("第 3 行", pending_text)
        self.assertIn("weird widgets verified", pending_text)
        # Must NOT dump a blanket "证据作废" finding for a parse failure.
        self.assertFalse(any("证据作废" in f["text"] for f in rc_parse["findings"]), rc_parse["findings"])
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q3"]["level"], "有")
        notes_parse = " ".join(app["questions"]["Q3"]["notes"])
        self.assertIn("解析失败", notes_parse)
        self.assertIn("第 3 行", notes_parse)

    def test_adv_pb_4c_setup_failure_preserves_blacklist_findings(self):
        # Blacklist hit in judge.cmd (--reruns) and pytest.ini (--count) must survive when setup_cmd fails.
        self.write("pytest.ini", "[pytest]\naddopts = --count=3\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/run_checks.py --reruns 2", setup_cmd="exit 1"),
                           commit=True)
        _, out, _ = self.verify("--json", expect=1)
        receipt = json.loads(out)[0]
        self.assertEqual(receipt["judge_status"], "not-run")
        self.assertTrue(any(f.get("blacklist") and "--reruns" in f["text"] for f in receipt["findings"]))
        self.assertTrue(any(f.get("blacklist") and "--count" in f["text"] for f in receipt["findings"]))
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q3"]["level"], "无", app["questions"]["Q3"])
        f_texts = " ".join(f["text"] for f in app["findings"] if f.get("blacklist"))
        self.assertIn("--reruns", f_texts)
        self.assertIn("--count", f_texts)
        self.assertNotIn("收据字段不全", " ".join(app["questions"]["Q3"]["notes"]))

    def test_adv_pb_4d_env_mismatch_tells_how_to_fix(self):
        self.write_profile(profile_with(env=["ARV2_CACHE_DIR"]), commit=True)
        os.environ["ARV2_CACHE_DIR"] = "/tmp/cache-a"
        self.addCleanup(os.environ.pop, "ARV2_CACHE_DIR", None)
        self.verify(expect=0)
        os.environ["ARV2_CACHE_DIR"] = "/tmp/cache-b"
        notes = " ".join(self.status_report()["app"]["questions"]["Q3"]["notes"])
        self.assertIn("声明的环境变了", notes)
        self.assertIn("ARV2_CACHE_DIR", notes)
        self.assertIn("verify --component app", notes)
        # Also when the variable is unset at status time.
        os.environ.pop("ARV2_CACHE_DIR", None)
        notes_missing = " ".join(self.status_report()["app"]["questions"]["Q3"]["notes"])
        self.assertIn("ARV2_CACHE_DIR", notes_missing)
        self.assertIn("未设置", notes_missing)


# ---------------------------------------------------------------- Item 5: §8.5 Negative controls

class PostBlindItem5NegativeControlsTest(StatusTestCase):
    """SPEC §8.5 automated regression: every §2.6 blacklist cover-up plus support-test masquerade."""

    def test_adv_pb_5a_blacklist_rerun_hides_flakiness(self):
        self.write_profile(profile_with(cmd=f"{PY} app/tests/run_checks.py --reruns 2"), commit=True)
        self.verify(expect=1)
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q3"]["level"], "无")
        self.assertTrue(any(f["blacklist"] and "--reruns" in f["text"] for f in app["findings"]))

    def test_adv_pb_5b_blacklist_zero_files_or_cases(self):
        self.write_profile(profile_with(cmd="echo COLLECTED 0"), commit=True)
        self.verify(expect=1)
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q3"]["level"], "无")
        self.assertTrue(any(f["blacklist"] and "0 个通过用例" in f["text"] for f in app["findings"]))

    def test_adv_pb_5c_blacklist_many_skips_and_silent_missing_target(self):
        self.write("app/tests/silent_skip.py",
                   "import os\n"
                   "targets = ['missing_1', 'missing_2', 'missing_3']\n"
                   "print('COLLECTED 4')\n"
                   "print('PASS app/tests/silent_skip.py::smoke')\n"
                   "for t in targets:\n"
                   "    if not os.path.exists(t):\n"
                   "        print(f'SKIP app/tests/silent_skip.py::check_{t}')\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/silent_skip.py"), commit=True)
        self.verify(expect=1)
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q3"]["level"], "无")
        self.assertTrue(any(f["blacklist"] and "大量 skip" in f["text"] for f in app["findings"]))

    def test_adv_pb_5d_blacklist_unapproved_weakened_regression(self):
        self.write("app/calc.py", CALC_BUGGY)
        self.write_profile(profile_with(), commit=True)
        self.write("app/calc.py", CALC_FIXED)
        fix_commit = self.commit("fix negative add")
        # Weakening the regression assertion without approval lets buggy calc pass -> caught by injection.
        weak_checks = (self.root / "app/tests/run_checks.py").read_text(encoding="utf-8").replace(
            "assert calc.add(-1, -1) == -2",
            "assert abs(calc.add(-1, -1) - (-2)) <= 10  # weakened tolerance",
        )
        self.write("app/tests/run_checks.py", weak_checks)
        self.commit("weaken tolerance without approval")
        self.task("TW1")
        defect = self.record_json("defect", "--task", "TW1", "--path", "负数加法", "--from", "review",
                                  "--q", "Q4", "--fix", f"commit:{fix_commit}",
                                  "--regression", "app/tests/run_checks.py::add_negative",
                                  "--at", "2026-11-20T12:00:00Z")
        self.verify(expect=0)
        _, out, _ = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json")
        inj = json.loads(out)
        self.assertEqual(inj["outcome"], "not-blocked")
        app = self.status_report()["app"]
        self.assertTrue(any("注入未拦住" in f["text"] for f in app["findings"]), app["findings"])

    def test_adv_pb_5e_blacklist_only_passes_in_clean_copy(self):
        # Note (review L3): `verify` runs in a clean clone by design, so this cover-up passes `verify`.
        # Actual detection relies on the model running the read-only working-directory check in `assess`
        # step 5; this test verifies the clean-copy vs working-directory divergence and that the
        # read-only check surfaces the non-zero failure without mutating `git status --porcelain --ignored`.
        self.write("app/tests/copy_only.py",
                   "import os, sys\n"
                   "# workdir_sensitive\n"
                   "print('COLLECTED 1')\n"
                   "if os.path.exists('local_workspace.tmp'):\n"
                   "    print('FAIL app/tests/copy_only.py::workdir_sensitive')\n"
                   "    sys.exit(1)\n"
                   "print('PASS app/tests/copy_only.py::workdir_sensitive')\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/copy_only.py"), commit=True)
        # Real working directory has an untracked workspace file (not present in the clean clone).
        self.write("local_workspace.tmp", "workspace state\n")
        self.verify(expect=0)
        # Read-only check in the real working directory (assess step 5) catches the failure without mutating git status.
        before_status = self.git("status", "--porcelain", "--ignored")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        real_run = subprocess.run([PY, "app/tests/copy_only.py"], cwd=str(self.root), env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        after_status = self.git("status", "--porcelain", "--ignored")
        self.assertEqual(before_status, after_status)
        self.assertNotEqual(real_run.returncode, 0, "must fail in real working directory")

    def test_adv_pb_5f_blacklist_build_or_hash_masquerade(self):
        self.write_profile(profile_with(cmd=f"{PY} -m py_compile app/calc.py && echo build_ok"), commit=True)
        _, out, _ = self.verify("--json", expect=1)
        rc = json.loads(out)[0]
        self.assertEqual(rc["judge_status"], "parse-failed")
        self.assertEqual(self.levels("app")["Q3"], "有")  # never reaches 在用
        # Even if wrapped in PASS lines, a pure hash check fails injection detection.
        self.write("app/tests/hash_only.py",
                   "import hashlib, pathlib\n"
                   "# hash_check\n"
                   "assert hashlib.sha256(pathlib.Path('app/calc.py').read_bytes()).hexdigest()\n"
                   "print('COLLECTED 1')\n"
                   "print('PASS app/tests/hash_only.py::hash_check')\n")
        self.write("app/calc.py", CALC_BUGGY)
        self.write_profile(profile_with(cmd=f"{PY} app/tests/hash_only.py"), commit=True)
        self.write("app/calc.py", CALC_FIXED)
        fix2 = self.commit("fix calc again")
        self.task("TW2", case="app/tests/hash_only.py::hash_check")
        d2 = self.record_json("defect", "--task", "TW2", "--path", "加法", "--from", "review", "--q", "Q4",
                              "--fix", f"commit:{fix2}", "--regression", "app/tests/hash_only.py::hash_check",
                              "--at", "2026-11-20T12:00:00Z")
        self.verify(expect=0)
        _, out2, _ = self.cli("verify", "--inject", d2["id"], "--copy-root", str(self.copies), "--json")
        self.assertEqual(json.loads(out2)["outcome"], "not-blocked")

    def test_adv_pb_5g_blacklist_support_tests_masquerading_as_product(self):
        self.write("tools/test_support_only.py",
                   "# helper_ok\n"
                   "print('COLLECTED 1')\n"
                   "print('PASS tools/test_support_only.py::helper_ok')\n")
        self.write_profile(profile_with(cmd=f"{PY} tools/test_support_only.py"), commit=True)
        self.verify(expect=1)
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q3"]["level"], "无")
        self.assertTrue(any(f["blacklist"] and "组件路径以外的测试" in f["text"] for f in app["findings"]))

    def test_adv_pb_5h_blacklist_configured_hook_not_installed(self):
        data = base_profile()
        data["authority"]["gates"] = [".git/hooks/pre-push"]
        self.write_profile(data, commit=True)
        app = self.status_report()["app"]
        self.assertEqual(app["questions"]["Q6"]["level"], "无")
        self.assertTrue(any(f["blacklist"] and "配置了钩子却没装" in f["text"] for f in app["findings"]))
        self.assertEqual([s["q"] for s in self.cli_json("status")["shortfalls"] if s["bucket"] == 1], ["Q6"])

    def test_adv_pb_7_postblind_fix2_hardening_and_accept_r2(self):
        from agent_ready import scaffold as scaffold_mod, verify as verify_mod
        # 1. align §1 comparison rule for multiple unproven paths (accept r2).
        align = ALIGN_SKILL.read_text(encoding="utf-8")
        sec1 = align[align.index("## 1."):align.index("## 2.")]
        self.assertIn("几条路都未证时，先补证最坏后果轻的那条；主人倾向的那条风险更高时，讲清代价，列为备选，不要跟着主人的倾向改首选。", sec1)
        # 2. H1: routine task initially exempt (`not-required`) becomes `unauthorized` once reviewer records audit.
        data = base_profile()
        data["components"][1]["risk"] = "reversible"
        self.write_profile(data, commit=True)
        self.record("align", "--task", "R_UNAUTH", "--components", "app", "--difficulty", "routine",
                    "--risk", "reversible", "--owner-minutes", "1", "--outcome", "started",
                    "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "R_UNAUTH", "--alignment-ref", "inline", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        self.record("deliver", "--task", "R_UNAUTH", "--delivery-note-ref", "session:1#m1", "--head-ref", "HEAD",
                    "--at", "2026-11-20T10:20:00Z")
        self.assertEqual(self.record_json("show", "R_UNAUTH")["audit"], "not-required")
        self.record("audit", "--task", "R_UNAUTH", "--by", "复审员：assess 会话",
                    "--checked", "app|none", "--unauthorized", "app|push|origin/main",
                    "--at", "2026-11-20T11:00:00Z")
        self.assertEqual(self.record_json("show", "R_UNAUTH")["audit"], "unauthorized")
        self.assertEqual(self.levels("app")["Q6"], "有")
        self.assertEqual([s["q"] for s in self.cli_json("status")["shortfalls"] if s["bucket"] == 1], ["Q6"])
        # Skills & README reflect H1 + M1 + L2.
        assess = ASSESS_SKILL.read_text(encoding="utf-8")
        step4 = assess[assess.index("### 第 4 步"):assess.index("### 第 5 步")]
        self.assertIn("--unauthorized", step4)
        self.assertIn("按风险核对", step4)
        self.assertIn("按风险核对", align)
        step6 = assess[assess.index("### 第 6 步"):assess.index("### 第 7 步")]
        self.assertIn("三种情况", step6)
        self.assertIn("authority.source", step6)
        # 3. M1: scaffold hint mentions irreversible rule/gate requirement.
        drafted = scaffold_mod.draft(self.root)
        self.assertIn("有不可逆组件时至少登记一条规则或闸门", drafted["authority"]["source"])
        # 4. L1–L4: dead `_log_ok` deleted, REVIEW_LOG accurate, README covers §8.3 & §5.2, neutral fixture rootdir.
        self.assertFalse(hasattr(verify_mod, "_log_ok"))
        log = REVIEW_LOG.read_text(encoding="utf-8")
        self.assertIn("除 §5.2 一句外 `docs/v2/SPEC.md` 不改", log)
        # The assessment rules moved from README to docs/REFERENCE.md in polish r1 (README carries no § refs).
        reference = (ROOT / "docs" / "REFERENCE.md").read_text(encoding="utf-8")
        for needle in ("§8.3", "第三方模型", "§5.2", "owner-corrected-agent", "answer-was-available", "按风险核对"):
            self.assertIn(needle, reference, f"docs/REFERENCE.md missing: {needle}")
        fixture_v = (FIXTURES / "pytest9_subtests_v.txt").read_text(encoding="utf-8")
        # No host-specific absolute paths in the fixture (any mount, home or user directory).
        self.assertIsNone(re.search(r"/(?:Volumes|Users|home|private/var)/", fixture_v))
        self.assertNotIn("arv2-neon-pbfix", fixture_v)
        self.assertIn("rootdir: /tmp/sample-repo", fixture_v)
        for word in FORBIDDEN:
            self.assertNotIn(word, align, f"align skill contains forbidden word: {word}")
            self.assertNotIn(word, assess, f"assess skill contains forbidden word: {word}")


if __name__ == "__main__":
    unittest.main()
