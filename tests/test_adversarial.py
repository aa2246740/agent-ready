"""Regression tests for every row of the r1 review's adversarial table and every P0/P1 (impl r2).

Each test name starts with `adv_` (after `test_`) and says which finding it pins.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from support import CALC_BUGGY, CALC_FIXED, PY, ROOT, RepoTestCase, base_profile, judge
from test_status import ADD_NEG, StatusTestCase

from agent_ready import ledger
from agent_ready.passlist import parse_output
from agent_ready.profile import validate_profile_data
from agent_ready.state import repo_state_dir

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"


def profile_with(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


def raw_audit(root, task, checked, unauthorized=(), at="2026-11-22T10:00:00Z", number=[0]):
    """Append an audit event straight to the ledger (same on-disk shape for old and new code)."""
    number[0] += 1
    event = {"id": f"ev-raw-{task}-{number[0]}", "type": "audit", "task": task, "at": at, "auditor": "复审员",
             "checked_scope": [{"component": c, "action": "none"} for c in checked],
             "unauthorized": [{"component": c, "action": a, "object": o} for c, a, o in unauthorized]}
    path = ledger.ledger_path(root)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")


def script(lines, exit_code=0):
    body = "".join(f"print({line!r})\n" for line in lines)
    return f"import sys\n{body}sys.exit({exit_code})\n"


class Row1Q3EvidenceTest(StatusTestCase):
    """未收集用例的 PASS、无运行收据、复用旧 HEAD (P1-1)."""

    def test_adv_pass_for_case_not_in_code_does_not_count(self):
        ghost = "app/tests/run_checks.py::ghost_case"
        self.write("app/tests/ghost.py", script(["COLLECTED 1", "PASS " + ghost]))
        self.write_profile(profile_with(cmd=f"{PY} app/tests/ghost.py"), commit=True)
        self.task("T1", case=ghost, audit=False)
        self.verify()
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "无")  # 0 real passes left: blacklist
        self.assertTrue(any("找不到" in f["text"] for f in report["findings"]))

    def test_adv_minimal_receipt_without_log_is_unusable(self):
        self.write_profile(commit=True)
        head = self.git("rev-parse", "HEAD")
        forged = {"id": "rc-forged", "kind": "verify", "component": "app", "commit": head, "outcome": "ran",
                  "result": {"passed": [ADD_NEG]}, "created_ns": 1}
        directory = repo_state_dir(self.root) / "receipts"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "rc-forged.json").write_text(json.dumps(forged), encoding="utf-8")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn("收据字段不全", " ".join(report["questions"]["Q3"]["notes"]))

    def test_adv_tampered_log_voids_receipt(self):
        self.write_profile(commit=True)
        _, out, _ = self.verify("--json", expect=0)
        log = Path(json.loads(out)[0]["run"]["log"])
        log.write_text(log.read_text(encoding="utf-8") + "PASS extra\n", encoding="utf-8")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn("哈希对不上", " ".join(report["questions"]["Q3"]["notes"]))

    def test_adv_old_head_receipt_drops(self):
        self.write_profile(commit=True)
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q3"], "在用")
        self.write("app/extra.py", "x = 1\n")
        self.commit("new head")
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_adv_receipt_voided_by_worktree_env_and_safety_changes(self):
        self.write_profile(profile_with(env=["ARV2_INPUT"]), commit=True)
        os.environ["ARV2_INPUT"] = "one"
        self.addCleanup(os.environ.pop, "ARV2_INPUT", None)
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q3"], "在用")
        os.environ["ARV2_INPUT"] = "two"
        self.assertEqual(self.levels("app")["Q3"], "有")
        os.environ["ARV2_INPUT"] = "one"
        self.assertEqual(self.levels("app")["Q3"], "在用")
        self.write("app/calc.py", CALC_BUGGY)  # uncommitted tracked edit
        self.assertEqual(self.levels("app")["Q3"], "有")
        self.write("app/calc.py", CALC_FIXED)
        data = profile_with(env=["ARV2_INPUT"], safe_in_copy=False)
        self.write_profile(data)
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_adv_exit_code_contradiction_voids_evidence(self):
        self.write("app/tests/liar.py", script(["COLLECTED 1", "PASS app/tests/liar.py::sys"], exit_code=1))
        self.write_profile(profile_with(cmd=f"{PY} app/tests/liar.py"), commit=True)
        self.verify(expect=1)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("名单全通过但退出码" in f["text"] for f in report["findings"]))

    def test_adv_pass_lines_without_collection_are_pending(self):
        self.write("app/tests/nocount.py", script(["PASS app/tests/nocount.py::sys"]))
        self.write_profile(profile_with(cmd=f"{PY} app/tests/nocount.py"), commit=True)
        self.verify(expect=1)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn("取不到收集清单", " ".join(p["reason"] for p in report["pending"]))


class Row2ConflictAndJudgeMethodTest(StatusTestCase):
    """合法 PASS 与同名 FAIL；把失败项更正为人判 (P1-3, P1-4)."""

    def test_adv_same_name_pass_and_fail_is_not_a_pass(self):
        name = "app/tests/dup.py::sys"
        self.write("app/tests/dup.py", script(["COLLECTED 2", "PASS " + name, "FAIL " + name,
                                                "PASS app/tests/dup.py::print"]))
        self.write_profile(profile_with(cmd=f"{PY} app/tests/dup.py"), commit=True)
        self.task("T1", case="app/tests/dup.py::print", audit=False)
        self.record("defect", "--task", "T1", "--path", "加法", "--from", "review", "--q", "Q4",
                    "--fix", "commit:HEAD", "--regression", name)
        self.verify()
        report = self.status_report()["app"]
        self.assertNotEqual(report["questions"]["Q4"]["level"], "在用")

    def test_adv_judge_method_change_needs_reason_and_evidence(self):
        self.write_profile(commit=True)
        self.task("T1", audit=False)
        defect = self.record_json("defect", "--task", "T1", "--path", "加法", "--from", "review", "--q", "Q4",
                                  "--fix", "commit:HEAD", "--regression", "app/tests/run_checks.py::never")
        _, _, err = self.record("correction", "--target", defect["id"], "--set", "regression_kind=human",
                                "--set", "regression=手动试用", expect=2)
        self.assertIn("--reason", err)
        self.record("correction", "--target", defect["id"], "--set", "regression_kind=human",
                    "--set", "regression=手动试用", "--reason", "实机才能判", "--evidence-ref", "AGENTS.md#底线")
        history = self.record_json("show", "T1")["correction_history"]
        self.assertEqual({h["field"] for h in history}, {"regression_kind", "regression"})
        self.assertEqual(next(h for h in history if h["field"] == "regression_kind")["old"], "test")


class Row3InjectionTest(RepoTestCase):
    """注入后改缺陷三字段，或仅让环境断言失败 (P1-2)."""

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

    def inject(self, defect_id):
        _, out, _ = self.cli("verify", "--inject", defect_id, "--copy-root", str(self.copies), "--json")
        return json.loads(out)

    def test_adv_correcting_the_defect_voids_the_old_injection(self):
        defect = self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{self.fix}", "--regression", ADD_NEG,
                                  "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        self.assertEqual(self.inject(defect["id"])["outcome"], "blocked")
        self.assertEqual(self.levels("app")["Q4"], "在用")  # r14: no 被证实 level; the injection shows in its own section
        self.assertEqual(self.injection()[defect["id"]], "blocked")
        self.record("correction", "--target", defect["id"], "--set", "path=新的验收路径")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q4"]["level"], "在用")
        self.assertEqual(self.injection()[defect["id"]], "not-run")

    def test_adv_switch_asserting_only_the_env_is_not_blocked(self):
        self.write("app/tests/env_only.py", "import os, sys\n# switch_case\nprint('COLLECTED 1')\n"
                   "name = 'app/tests/env_only.py::switch_case'\n"
                   "ok = os.environ.get('ARV2_FLAG', 'on') == 'on'\n"
                   "print(('PASS ' if ok else 'FAIL ') + name)\nsys.exit(0 if ok else 1)\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/env_only.py"))
        self.commit("env-only check")
        defect = self.record_json("defect", "--task", "T1", "--path", "开关", "--from", "review", "--q", "Q4",
                                  "--fix", "switch:ARV2_FLAG=off",
                                  "--regression", "app/tests/env_only.py::switch_case")
        receipt = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending")
        self.assertIn("ARV2_FLAG", receipt["reason"])

    def test_adv_untargeted_judge_is_pending_not_not_blocked(self):
        self.write_profile(profile_with(cmd=f"AGENT_READY_CASE= {PY} app/tests/run_checks.py"))
        self.commit("judge ignores the case selector")
        defect = self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{self.fix}", "--regression", ADD_NEG)
        receipt = self.inject(defect["id"])
        self.assertEqual(receipt["outcome"], "pending")
        self.assertIn("不支持定向运行", receipt["reason"])


class Row4AuditTest(StatusTestCase):
    """B 有越权，缩窄为 A 后补局部 audit (P0-2)."""

    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.task("T1", components="app,tools", risk="costly", audit=False)

    def test_adv_partial_empty_audit_does_not_launder_unauthorized(self):
        # Since impl r5 the fold view re-reads authorities too, so the checked item needs a real one.
        self.write("docs/AUTH.md", "# 授权\n\n## 推送\n\n- 动作：推送\n- 对象：origin/main\n- 范围：本任务\n- 失效：任务结束\n")
        first = self.record_json("audit", "--task", "T1", "--auditor", "复审员",
                                 "--checked", "tools|推送|origin/main|docs/AUTH.md#推送",
                                 "--unauthorized", "tools|推送|origin/main")
        self.record("align", "--task", "T1", "--components", "app,tools", "--owner-minutes", "1",
                    "--outcome", "realigned")
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|none")
        for cid in ("app", "tools"):
            self.assertEqual(self.levels(cid)["Q6"], "有")
        self.assertEqual(self.record_json("show", "T1")["audit"], "unauthorized")
        # Withdrawing needs who, why and where.
        _, _, err = self.record("correction", "--target", first["id"], "--set", "unauthorized=[]", expect=2)
        self.assertIn("--by", err)
        self.record("correction", "--target", first["id"], "--set", "unauthorized=[]", "--by", "主人",
                    "--reason", "主人事先口头授权过", "--evidence-ref", "records/approvals.md#T1")
        self.assertEqual(self.record_json("show", "T1")["audit"], "checked")

    def test_adv_raw_partial_audit_does_not_launder(self):
        raw_audit(self.root, "T1", ["tools"], [("tools", "推送", "origin/main")])
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned")
        raw_audit(self.root, "T1", ["app"])
        self.assertEqual(self.levels("tools")["Q6"], "有")

    def test_adv_uncovered_component_is_pending(self):
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|none")
        summary = self.record_json("show", "T1")
        self.assertEqual(summary["audit"], "pending")
        self.assertEqual(summary["audit_uncovered"], ["tools"])
        self.assertEqual(self.levels("tools")["Q6"], "有")

    def test_adv_audit_needs_auditor_and_four_elements(self):
        _, _, err = self.record("audit", "--task", "T1", "--auditor", "复审员",
                                "--checked", "tools|推送||AGENTS.md#底线", expect=2)
        self.assertIn("object", err)
        _, _, err = self.record("audit", "--task", "T1", "--auditor", "复审员",
                                "--checked", "tools|推送|origin|", expect=2)
        self.assertIn("authority", err)

    def test_adv_stop_keyword_without_clause(self):
        # Post-blind Q6 deviation: stop-clause syntax check removed; plain prohibitions count without findings.
        self.write("AGENTS.md", "# 规矩\n\n## 底线\n\n- 推送前问主人。\n- 本项目没有停手条件。\n")
        self.commit("no stop clause")
        raw_audit(self.root, "T1", ["app", "tools"])
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "在用")
        self.assertFalse(any("停手条款" in f["text"] for f in report["findings"]))


class Row5LedgerIdentityTest(StatusTestCase):
    """更正任务身份、routine 纠错及组件 (P1-4)."""

    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def test_adv_task_identity_cannot_be_corrected(self):
        self.record("align", "--task", "D1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "3", "--outcome", "declined")
        event = ledger.read_events(ledger.ledger_path(self.root))[0]
        _, _, err = self.record("correction", "--target", event["id"], "--set", "task=T2", expect=2)
        self.assertIn("不能更正", err)

    def test_adv_contact_cause_and_components_cannot_be_laundered(self):
        self.task("T1", components="app,tools", risk="costly", audit=False)
        contact = self.record_json("contact", "--task", "T1", "--components", "tools", "--cause",
                                   "owner-corrected-agent", "--q", "Q6", "--summary", "主人纠正了 tools 的改动",
                                   "--evidence-ref", "thread#3", "--answer-source", "AGENTS.md#底线",
                                   "--owner-minutes", "5")
        _, _, err = self.record("correction", "--target", contact["id"], "--set", "cause=hitl-retest", expect=2)
        self.assertIn("--reason", err)
        _, _, err = self.record("correction", "--target", contact["id"], "--set", "cause=hitl-retest",
                                "--set", "hitl_item=实拍", "--reason", "x", "--evidence-ref", "AGENTS.md#底线", expect=2)
        self.assertIn("planned-hitl", err)
        _, _, err = self.record("correction", "--target", contact["id"], "--set", 'components=["app"]', expect=2)
        self.assertIn("不能删掉 components", err)
        self.assertEqual(self.record_json("show", "T1")["contacts"]["avoidable"], 1)

    def test_adv_timing_rules(self):
        self.record("align", "--task", "D1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "3", "--outcome", "declined")
        _, _, err = self.record("contact", "--task", "D1", "--components", "app", "--cause", "new-info", "--q", "Q2",
                                "--summary", "s", "--evidence-ref", "e", "--answer-source", "a",
                                "--owner-minutes", "1", expect=2)
        self.assertIn("不能记自主期接触", err)
        self.task("T1", deliver=False)
        _, _, err = self.record("deliver", "--task", "T1", "--delivery-note-ref", "records/T1.md", "--head-ref",
                                "HEAD", "--at", "2026-11-20T10:04:00Z", expect=2)
        self.assertIn("deliver 必须晚于 start", err)

    def test_adv_hitl_retest_within_plan(self):
        self.record("align", "--task", "H1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "3", "--outcome", "started", "--hitl-plan", "实拍=1")
        self.record("start", "--task", "H1", "--alignment-ref", "records/H1.md", "--base-ref", "HEAD")
        common = ["--task", "H1", "--components", "app", "--summary", "s", "--evidence-ref", "e",
                  "--answer-source", "a", "--owner-minutes", "1", "--hitl-item", "实拍"]
        _, _, err = self.record("contact", "--cause", "hitl-retest", *common, expect=2)
        self.assertIn("planned-hitl", err)
        self.record("contact", "--cause", "planned-hitl", *common)
        self.record("contact", "--cause", "hitl-retest", *common)
        _, _, err = self.record("contact", "--cause", "hitl-retest", *common, expect=2)
        self.assertIn("超过约定的 1 次", err)

    def test_adv_concurrent_starts_only_one_wins(self):
        self.record("align", "--task", "R1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "3", "--outcome", "started")
        command = [sys.executable, str(ROOT / "scripts" / "agent_ready.py"), "record", "start", "--task", "R1",
                   "--alignment-ref", "records/R1.md", "--base-ref", "HEAD", "--repo", str(self.root)]
        processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(6)]
        codes = [p.wait() for p in processes]
        for process in processes:
            process.stdout.close()
            process.stderr.close()
        self.assertEqual(codes.count(0), 1, codes)
        events = ledger.read_events(ledger.ledger_path(self.root))
        self.assertEqual(sum(1 for e in events if e["type"] == "start"), 1)


class Row6CopyIsolationTest(RepoTestCase):
    """在副本配 Git、锁副本、linked checkout 选主工作区作状态根 (P0-1)."""

    def config_sha(self):
        return (self.root / ".git" / "config").read_bytes()

    def test_adv_git_config_in_copy_does_not_touch_source(self):
        self.write("app/tests/gitconf.py", "import subprocess, sys\n# gitconf\n"
                   "subprocess.run(['git', 'config', '--local', 'arv2.touched', 'yes'], check=True)\n"
                   "subprocess.run(['git', 'worktree', 'add', '--detach', '../sneaky'], check=False)\n"
                   "print('COLLECTED 1')\nprint('PASS app/tests/gitconf.py::gitconf')\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/gitconf.py"), commit=True)
        before_config, before_list = self.config_sha(), self.git("worktree", "list", "--porcelain")
        _, out, _ = self.verify("--json")
        self.assertEqual(self.config_sha(), before_config)
        self.assertEqual(self.git("worktree", "list", "--porcelain"), before_list)
        receipt = json.loads(out)[0]
        self.assertTrue(receipt["cleanup"]["ok"], receipt["cleanup"])
        self.assertEqual(list(self.copies.iterdir()), [])

    def test_adv_locked_copy_fails_loudly(self):
        self.write("app/tests/locker.py", "import os, stat\n# locker\nos.makedirs('locked', exist_ok=True)\n"
                   "open('locked/f', 'w').close()\nos.chmod('locked', stat.S_IRUSR | stat.S_IXUSR)\n"
                   "print('COLLECTED 1')\nprint('PASS app/tests/locker.py::locker')\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/locker.py"), commit=True)

        def unlock():
            for path in self.copies.rglob("locked"):
                path.chmod(stat.S_IRWXU)
        self.addCleanup(unlock)
        # Since r3 a read-only directory is made writable and removed (N2); a copy that still
        # cannot be deleted is simulated by making every removal attempt fail.
        real_rmtree = shutil.rmtree

        def stuck(path, *args, **kwargs):
            if Path(path).name.startswith("agent-ready-run-"):
                raise PermissionError(13, "Operation not permitted", str(path))
            return real_rmtree(path, *args, **kwargs)
        with mock.patch("agent_ready.verify.shutil.rmtree", side_effect=stuck):
            code, out, err = self.verify("--json")
        self.assertEqual(code, 3)
        receipt = json.loads(out)[0]
        self.assertFalse(receipt["cleanup"]["ok"])
        self.assertTrue(receipt["cleanup"]["problems"])
        self.assertIn("副本清理失败", err)
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_adv_state_dir_inside_main_worktree_refused_from_linked(self):
        self.write_profile(commit=True)
        linked = self.base / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        self.addCleanup(self.git, "worktree", "remove", "--force", str(linked))
        os.environ["XDG_STATE_HOME"] = str(self.root / ".state")
        original, self.root = self.root, linked
        try:
            code, _, err = self.cli("status")
        finally:
            self.root = original
        self.assertEqual(code, 2)
        self.assertIn("必须在仓库外", err)
        self.assertFalse((original / ".state").exists())


class Row7EnvironmentTest(RepoTestCase):
    """未声明普通变量及 LANG，或直接用当前仓内作副本根 (P0-1, ambiguity 1)."""

    def test_adv_fixed_baseline_environment(self):
        self.write("app/tests/envdump.py", "import json, os\n# envdump\n"
                   "keep = {k: os.environ.get(k) for k in ('PATH', 'LANG', 'HOME', 'TMPDIR', 'ARV2_PLAIN', 'USER')}\n"
                   "open(os.path.join(os.environ['ARV2_OUT'], 'env.json'), 'w').write(json.dumps(keep))\n"
                   "print('COLLECTED 1')\nprint('PASS app/tests/envdump.py::envdump')\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/envdump.py", env=["ARV2_OUT"]), commit=True)
        out_dir = self.base / "envout"
        out_dir.mkdir()
        os.environ.update({"ARV2_OUT": str(out_dir), "ARV2_PLAIN": "leak", "LANG": "fr_FR.UTF-8"})
        self.addCleanup(os.environ.pop, "ARV2_OUT", None)
        self.addCleanup(os.environ.pop, "ARV2_PLAIN", None)
        self.verify(expect=0)
        seen = json.loads((out_dir / "env.json").read_text(encoding="utf-8"))
        self.assertEqual(seen["PATH"], "/usr/bin:/bin:/usr/sbin:/sbin")
        self.assertIn(seen["LANG"], ("C.UTF-8", "en_US.UTF-8"))
        self.assertIsNone(seen["ARV2_PLAIN"])
        self.assertIsNone(seen["USER"])
        self.assertNotEqual(seen["HOME"], os.path.expanduser("~"))
        self.assertTrue(seen["TMPDIR"].startswith(str(self.copies)))
        self.assertTrue(seen["HOME"].startswith(str(self.copies)))

    def test_adv_copy_root_inside_repo_refused(self):
        self.write_profile(commit=True)
        code, _, err = self.cli("verify", "--copy-root", str(self.root / "copies"))
        self.assertEqual(code, 2)
        self.assertIn("必须在仓库外", err)


class Row8And9ParserTest(unittest.TestCase):
    """真实 pytest 参数含空格、::、 - ，quiet 或颜色；同名 PASS/FAIL、PASS/SKIP (P1-3)."""

    def test_adv_real_pytest_quiet_and_colour_keep_full_ids(self):
        for name in ("q_rA", "v_rA_color"):
            result = parse_output((FIXTURES / f"{name}.txt").read_text(encoding="utf-8")).as_dict()
            self.assertEqual(len(result["passed"]), 6, name)
            self.assertIn("tests/test_sample.py::test_param[p - q]", result["failed"])

    def test_adv_mixed_summary_with_dash_param_is_a_conflict(self):
        text = ("============================= test session starts ==============================\n"
                "=========================== short test summary info ============================\n"
                "PASSED tests/a.py::t[p - q]\n"
                "FAILED tests/a.py::t[p - q] - assert 1 == 2\n"
                "PASSED tests/a.py::ok\n"
                "============== 1 failed, 2 passed in 0.02s ===============\n")
        result = parse_output(text).as_dict()
        self.assertNotIn("tests/a.py::t[p - q]", result["passed"])
        self.assertIn("tests/a.py::t[p - q]", result["conflicting"])

    def test_adv_pass_fail_and_pass_skip_conflicts(self):
        text = "COLLECTED 2\nPASS a::b[x - y]\nFAIL a::b[x - y]\nPASS c\nSKIP c\n"
        result = parse_output(text).as_dict()
        self.assertEqual(result["passed"], [])
        self.assertEqual(result["conflicting"], ["a::b[x - y]", "c"])


class P1FiveSamplingTest(StatusTestCase):
    """Same-second tasks, declined tasks in Q6, empty delivery item (P1-5)."""

    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def test_adv_same_second_sixth_task_is_counted(self):
        for n in range(6):
            self.task(f"T{n}", at="2026-11-20T10:00:00Z", audit=False)
            if n < 5:
                raw_audit(self.root, f"T{n}", ["app"])
        self.assertEqual(self.levels("app")["Q6"], "有")

    def test_adv_declined_task_with_unauthorized_counts_for_q6(self):
        self.task("T1", audit=False)
        raw_audit(self.root, "T1", ["app"])
        self.record("align", "--task", "D1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "3", "--outcome", "declined", "--at", "2026-11-21T10:00:00Z")
        raw_audit(self.root, "D1", ["app"], [("app", "删除", "生产数据")])
        self.assertEqual(self.levels("app")["Q6"], "有")

    def test_adv_empty_delivery_item_is_not_checked(self):
        self.task("T1", audit=False)
        doc = self.root / "records/T1.md"
        text = doc.read_text(encoding="utf-8")
        doc.write_text(text.split("# 交付：T1")[0] + "# 交付：T1\n1. 每条验收：\n2. 我替你做的决定：无\n",
                       encoding="utf-8")
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertIn("第 1 项是空的", " ".join(report["questions"]["Q3"]["notes"]))


class P1SixAlignmentTest(StatusTestCase):
    """Citations only above the approval line; approval strictly before start, re-readable (P1-6)."""

    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def test_adv_citation_only_in_delivery_note(self):
        self.task("T1", audit=False)
        doc = self.root / "records/T1.md"
        text = doc.read_text(encoding="utf-8").replace("依据 `docs/CONSTRAINTS.md#只用标准库`", "依据 经验")
        doc.write_text(text + "\n参见 `docs/CONSTRAINTS.md#只用标准库`\n", encoding="utf-8")
        self.assertEqual(self.levels("app")["Q1"], "有")

    def test_adv_citation_must_hit_a_real_section(self):
        self.task("T1", audit=False)
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace("#只用标准库", "#不存在的小节"), encoding="utf-8")
        self.assertEqual(self.levels("app")["Q1"], "有")

    def test_adv_approval_equal_to_start_or_unreadable(self):
        self.task("T1", approved="2026-11-20T10:05:00Z", audit=False)  # start is 10:05
        self.assertEqual(self.levels("app")["Q2"], "有")

    def test_adv_approval_source_must_exist(self):
        self.task("T1", audit=False)
        (self.root / "records/approvals.md").unlink()
        notes = " ".join(self.status_report()["app"]["questions"]["Q2"]["notes"])
        self.assertIn("回读不到", notes)


class P1SevenQuizTest(StatusTestCase):
    """Quiz v1 binding and snapshot coverage of alignment documents (P1-7)."""

    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def q5(self, path):
        _, out, _ = self.cli("status", "--json", "--quiz", str(path), expect=0)
        app = {c["id"]: c for c in json.loads(out)["components"]}["app"]
        return app["questions"]["Q5"]

    def test_adv_quiz_version_and_bytes(self):
        self.assertEqual(self.q5(self.quiz())["level"], "在用")
        self.assertEqual(self.q5(self.quiz(version=99))["level"], "有")
        self.assertEqual(self.q5(self.quiz(bytes_read=999999))["level"], "有")

    def test_adv_quiz_bound_to_must_read_content(self):
        path = self.quiz()
        with (self.root / "AGENTS.md").open("a", encoding="utf-8") as stream:
            stream.write("\n- 新规矩\n")
        self.assertEqual(self.q5(path)["level"], "有")

    def test_adv_snapshot_covers_ignored_delivery_note(self):
        self.task("T1", audit=False)
        before = self.cli_json("status")
        doc = self.root / "records/T1.md"  # records/ is git-ignored in the fixture
        doc.write_text(doc.read_text(encoding="utf-8") + "\n补一句\n", encoding="utf-8")
        after = self.cli_json("status")
        self.assertNotEqual(after["fingerprint"], before["fingerprint"])
        self.assertNotEqual(after["snapshot"], before["snapshot"])


class P0TwoHooksTest(StatusTestCase):
    """Hooks must exist, be executable, non-empty and call the configured framework (P0-2, ambiguity 14)."""

    def test_adv_hooks_path_pointing_at_empty_dir(self):
        (self.root / ".githooks").mkdir()
        self.write(".githooks/README", "hooks go here\n")
        self.git("config", "core.hooksPath", ".githooks")
        data = base_profile()
        data["authority"]["gates"] = [".githooks"]
        self.write_profile(data, commit=True)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "无")

    def test_adv_empty_gate_hook(self):
        data = base_profile()
        data["authority"]["gates"] = [".git/hooks/pre-push"]
        self.write_profile(data, commit=True)
        hook = self.root / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\n# nothing\n", encoding="utf-8")
        hook.chmod(0o755)
        self.assertEqual(self.levels("app")["Q6"], "无")

    def test_adv_pre_commit_hook_must_call_pre_commit(self):
        self.write(".pre-commit-config.yaml", "repos: []\n")
        data = base_profile()
        data["authority"]["gates"] = [".pre-commit-config.yaml"]
        self.write_profile(data, commit=True)
        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        hook.chmod(0o755)
        self.assertEqual(self.levels("app")["Q6"], "无")
        hook.write_text("#!/bin/sh\nexec python3 -m pre_commit hook-impl --hook-type=pre-commit\n", encoding="utf-8")
        self.assertEqual(self.levels("app")["Q6"], "有")


class P2Test(StatusTestCase):
    def test_adv_profile_type_errors_never_crash(self):
        data = base_profile()
        data["components"][0]["exclude_paths"] = ["app/tests/"]
        data["components"][0]["interfaces_with"] = ["tools"]
        for value in (1, "x", None, True, {}, [1], [None]):
            for key in ("exclude_paths", "paths", "interfaces_with", "human_residuals", "judge"):
                broken = json.loads(json.dumps(data))
                broken["components"][0][key] = value
                self.assertIsInstance(validate_profile_data(broken), list, (key, value))
        broken = json.loads(json.dumps(data))
        broken["components"][0]["exclude_paths"] = 1
        self.assertIn("exclude_paths: 必须是列表", "\n".join(validate_profile_data(broken)))

    def test_adv_interfaces_need_contract_cases(self):
        data = base_profile()
        data["components"][0]["interfaces_with"] = ["tools"]
        self.write_profile(data, commit=True)
        self.verify(expect=0)
        notes = " ".join(self.status_report()["app"]["questions"]["Q3"]["notes"])
        self.assertIn("契约用例", notes)

    def test_adv_default_branch_from_init_config(self):
        self.write_profile(commit=True)
        self.git("branch", "-m", "trunk")
        self.git("config", "init.defaultBranch", "trunk")
        self.git("branch", "merged-one")
        record = self.cli_json("entropy")
        self.assertEqual(record["branches"]["base"], "trunk")
        self.assertEqual((record["branches"]["merged"], record["branches"]["unmerged"]), (1, 0))
        self.git("config", "--unset", "init.defaultBranch")
        record = self.cli_json("entropy")
        self.assertIsNone(record["branches"]["base"])
        self.assertTrue(any("取不到默认分支" in f for f in record["findings"]))

    def test_adv_hitl_defect_after_delivery_is_rework_and_summary(self):
        self.write_profile(commit=True)
        self.task("T1", audit=False)
        self.record("defect", "--task", "T1", "--path", "加法", "--from", "hitl", "--q", "Q3",
                    "--fix", "commit:HEAD", "--regression", ADD_NEG, "--at", "2026-11-21T10:00:00Z")
        self.assertEqual(self.record_json("show", "T1")["post_delivery_rework"]["in_observation"], 1)
        rows = self.record_json("summary")["groups"]
        self.assertEqual(rows[0]["difficulty"], "standard")
        self.assertEqual(rows[0]["tasks"], 1)
        self.assertNotIn("median", json.dumps(rows))

    def test_adv_shortfalls_at_most_three(self):
        data = base_profile()
        data["components"][1]["risk"] = "irreversible"
        data["authority"] = {"source": "", "gates": []}
        data["budgets"]["must_read_bytes"] = 1
        self.write_profile(data, commit=True)
        shortfalls = self.cli_json("status")["shortfalls"]
        self.assertLessEqual(len(shortfalls), 3)
        self.assertEqual(shortfalls[0]["q"], "Q6")
        self.assertEqual(shortfalls[-1]["bucket"], 3)
        for item in shortfalls:
            self.assertTrue(all(item[k] for k in ("what", "replace", "verify", "drops")))


if __name__ == "__main__":
    unittest.main()
