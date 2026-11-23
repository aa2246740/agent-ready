"""Regression tests for the second r1 review (Gemini Neon), items N1-N25 of the impl r3 brief.

Every test is named `test_adv_nX_...`. They were written and run against r2 (2106cab) first;
the impl r3 report lists which ones r2 already stopped and which needed a fix.
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from support import CALC_BUGGY, CALC_FIXED, PY, RepoTestCase, base_profile, judge
from test_adversarial import raw_audit
from test_status import ADD_NEG, StatusTestCase

from agent_ready import ledger
from agent_ready.passlist import parse_output
from agent_ready.state import repo_state_dir

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
ADD_BASIC = "app/tests/run_checks.py::add_basic"

FLAG_CHECKS = '''\
import os
import sys

sys.path.insert(0, os.getcwd())
from app import flags  # noqa: E402

name = "app/tests/flag_checks.py::flag_enabled"
only = os.environ.get("AGENT_READY_CASE", "")
print("COLLECTED 1")
try:
    assert flags.enabled()
    print("PASS " + name)
    sys.exit(0)
except AssertionError:
    print("FAIL " + name)
    sys.exit(1)
'''


def profile_with(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


def script(lines, exit_code=0):
    body = "".join(f"print({line!r})\n" for line in lines)
    return f"import sys\n{body}sys.exit({exit_code})\n"


def executable(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class N1To3VerifyIsolationTest(RepoTestCase):
    def test_adv_n1_hooks_git_config_env_and_secrets_never_leak(self):
        marker = self.base / "hook-ran"
        hook = f"#!/bin/sh\necho \"hook $0 $ARV2_SUPER_SECRET\" >> '{marker}'\n"
        executable(self.root / ".git/hooks/post-checkout", hook)
        evil = self.base / "evil-hooks"
        for name in ("post-checkout", "reference-transaction", "post-index-change", "pre-commit"):
            executable(evil / name, hook)
        self.write("app/tests/secret.py", "import os, sys\n# no_secret\nprint('COLLECTED 1')\n"
                   "ok = 'ARV2_SUPER_SECRET' not in os.environ\n"
                   "print(('PASS ' if ok else 'FAIL ') + 'app/tests/secret.py::no_secret')\nsys.exit(0 if ok else 1)\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/secret.py"), commit=True)
        patch = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": str(evil),
                 "ARV2_SUPER_SECRET": "s3cret-value"}
        with mock.patch.dict(os.environ, patch):
            code, out, _ = self.verify("--json")
            self.cli("status")
            self.cli("entropy")
        self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")
        receipt = json.loads(out)[0]
        self.assertEqual(code, 0, receipt.get("findings"))
        self.assertEqual(receipt["result"]["passed"], ["app/tests/secret.py::no_secret"])
        leaked = subprocess.run(["grep", "-rl", "s3cret-value", str(self.root), str(self.base / "state")],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
        self.assertEqual(leaked, b"")

    def test_adv_n2_read_only_dir_in_copy_is_cleaned(self):
        self.write("app/tests/ro.py", "import os, stat\n# ro_dir\nos.makedirs('ro/inner')\nopen('ro/inner/f', 'w').close()\n"
                   "os.chmod('ro/inner', 0o555)\nos.chmod('ro', 0o555)\n"
                   "print('COLLECTED 1')\nprint('PASS app/tests/ro.py::ro_dir')\n")
        self.write_profile(profile_with(cmd=f"{PY} app/tests/ro.py"), commit=True)
        self.addCleanup(lambda: [p.chmod(0o755) for p in self.copies.rglob("*") if p.is_dir()])
        code, out, _ = self.verify("--json")
        receipt = json.loads(out)[0]
        self.assertTrue(receipt["cleanup"]["ok"], receipt["cleanup"])
        self.assertEqual(code, 0)
        self.assertEqual(list(self.copies.iterdir()), [])

    def test_adv_n3_receipt_lists_every_variable_passed(self):
        self.write_profile(commit=True)
        _, out, _ = self.verify("--json", expect=0)
        names = json.loads(out)[0]["passed_names"]
        for name in ("PATH", "HOME", "TMPDIR", "LANG", "PWD"):
            self.assertIn(name, names)

    def test_adv_n3_switch_cannot_set_baseline_or_loader_variables(self):
        self.write_profile(commit=True)
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started")
        for bad in ("PATH=/tmp", "HOME=/tmp", "LANG=C", "LC_ALL=C", "LD_PRELOAD=x.so", "DYLD_INSERT_LIBRARIES=x",
                    "GIT_DIR=/tmp", "TMPDIR=/tmp"):
            _, _, err = self.record("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                    "--fix", f"switch:{bad}", "--regression", ADD_NEG, expect=2)
            self.assertIn("switch", err, bad)


class N3SwitchInjectionTest(RepoTestCase):
    def test_adv_n3_injection_records_case_and_switch_variables(self):
        self.write("app/flags.py", "import os\n\n\ndef enabled():\n    return os.environ.get('ARV2_FLAG', 'on') == 'on'\n")
        self.write("app/tests/flag_checks.py", FLAG_CHECKS)
        self.write_profile(profile_with(cmd=f"{PY} app/tests/flag_checks.py"), commit=True)
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD")
        defect = self.record_json("defect", "--task", "T1", "--path", "开关", "--from", "review", "--q", "Q4",
                                  "--fix", "switch:ARV2_FLAG=off",
                                  "--regression", "app/tests/flag_checks.py::flag_enabled")
        _, out, _ = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json")
        receipt = json.loads(out)
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))
        names = receipt["prefix"]["passed_names"]
        for name in ("ARV2_FLAG", "AGENT_READY_CASE", "PWD", "PATH", "HOME"):
            self.assertIn(name, names)


class N4To10LedgerAndStatusTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def test_adv_n4_authority_needs_four_labelled_elements(self):
        self.task("T1", audit=False)
        audit = self.record_json("audit", "--task", "T1", "--auditor", "复审员",
                                 "--checked", "app|推送|origin/main|AGENTS.md#底线")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "有")
        self.assertTrue(any("失效" in f["text"] for f in report["findings"]), report["findings"])
        self.write("docs/AUTH.md", "# 授权\n\n## 推送授权\n\n- 动作：推送\n- 对象：origin/main\n- 范围：v2 分支\n- 失效：任务结束\n")
        self.commit("authority")
        scope = [{"component": "app", "action": "推送", "object": "origin/main", "authority": "docs/AUTH.md#推送授权"}]
        self.record("correction", "--target", audit["id"], "--set", "checked_scope=" + json.dumps(scope, ensure_ascii=False))
        self.assertEqual(self.levels("app")["Q6"], "在用")

    def test_adv_n5_first_align_difficulty_and_risk_are_fixed(self):
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "hard", "--risk", "reversible",
                    "--owner-minutes", "1", "--outcome", "started")
        first = ledger.read_events(ledger.ledger_path(self.root))[0]
        for change in ("difficulty=standard", "risk=costly"):
            _, _, err = self.record("correction", "--target", first["id"], "--set", change, expect=2)
            self.assertIn("不能更正", err)
        with ledger.ledger_path(self.root).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"id": "ev-raw-fix", "type": "correction", "at": "2026-11-21T00:00:00Z",
                                     "target": first["id"], "fields": {"risk": "costly"}}) + "\n")
        code, out, _ = self.cli("validate")
        self.assertEqual(code, 1)
        self.assertIn("risk", out)

    def test_adv_n6_orphan_events_are_reported(self):
        path = ledger.ledger_path(self.root)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"id": "ev-orphan", "type": "status", "task": "GHOST",
                                     "at": "2026-11-21T00:00:00Z", "status": "stopped"}) + "\n")
            stream.write(json.dumps({"id": "ev-dangling", "type": "correction", "at": "2026-11-21T00:00:00Z",
                                     "target": "ev-missing", "fields": {"owner_minutes": 1}}) + "\n")
        code, out, _ = self.cli("validate")
        self.assertEqual(code, 1)
        self.assertIn("GHOST", out)
        self.assertIn("ev-missing", out)

    def test_adv_n7_downgrade_corrections_are_listed(self):
        self.task("T1", audit=False)
        audit = self.record_json("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|none",
                                 "--unauthorized", "app|推送|origin")
        contact = self.record_json("contact", "--task", "T1", "--components", "app", "--cause",
                                   "answer-was-available", "--q", "Q1", "--summary", "s", "--evidence-ref", "e",
                                   "--answer-source", "README.md", "--owner-minutes", "2")
        defect = self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                  "--fix", "commit:HEAD", "--regression", ADD_NEG)
        self.record("correction", "--target", audit["id"], "--set", "unauthorized=[]", "--by", "主人",
                    "--reason", "事先授权", "--evidence-ref", "records/approvals.md#T1")
        self.record("correction", "--target", contact["id"], "--set", "cause=new-info", "--reason", "主人新口味",
                    "--evidence-ref", "AGENTS.md#底线")
        self.record("correction", "--target", defect["id"], "--set", "regression_kind=human",
                    "--set", "regression=手动试用", "--reason", "实机才能判", "--evidence-ref", "AGENTS.md#底线")
        downgrades = self.cli_json("status")["downgrades"]
        self.assertEqual(sorted(d["kind"] for d in downgrades), ["cause", "human", "unauthorized"])
        self.assertTrue(all(d["reason"] and d["evidence_ref"] for d in downgrades))
        summary = self.record_json("summary")
        self.assertEqual(len(summary["downgrades"]), 3)
        _, text, _ = self.cli("status")
        self.assertIn("降级类更正", text)

    def test_adv_n8_status_runs_validate_and_caps_implicated_components(self):
        self.record("align", "--task", "R1", "--components", "app", "--difficulty", "routine", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "R1", "--alignment-ref", "inline", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")
        self.record("contact", "--task", "R1", "--components", "tools", "--cause", "new-info", "--q", "Q2",
                    "--summary", "顺手改了 tools", "--evidence-ref", "e", "--answer-source", "a", "--owner-minutes", "1")
        raw_audit(self.root, "R1", ["app", "tools"])
        report = self.cli_json("status")
        self.assertTrue(any("不能记成 routine" in p for p in report["ledger_problems"]), report["ledger_problems"])
        tools = {c["id"]: c for c in report["components"]}["tools"]
        self.assertEqual(tools["questions"]["Q6"]["level"], "有")

    def test_adv_n9_pending_count_survives_a_reason_change(self):
        self.write_profile(profile_with(safe_in_copy=False), commit=True)
        self.verify(expect=1)
        directory = repo_state_dir(self.root) / "receipts"

        def backdate(stamp):
            latest = sorted(directory.glob("rc-*.json"), key=lambda p: json.loads(p.read_text())["created_ns"])[-1]
            data = json.loads(latest.read_text(encoding="utf-8"))
            data["created_at"] = stamp
            latest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        backdate("2026-11-01T00:00:00Z")
        for n in range(4):
            self.task(f"T{n}", at=f"2026-11-0{n + 2}T10:00:00Z", audit=False)
        self.write_profile(profile_with(env=["ARV2_NEVER_SET"]), commit=True)
        os.environ.pop("ARV2_NEVER_SET", None)
        self.verify(expect=1)
        backdate("2026-11-10T00:00:00Z")
        self.task("T9", at="2026-11-11T10:00:00Z", audit=False)
        pending = self.status_report()["app"]["pending"]
        self.assertTrue(any(p["blocking"] for p in pending), pending)

    def test_adv_n10_realign_without_its_own_approval(self):
        self.task("T1", audit=False)
        self.assertEqual(self.levels("app")["Q2"], "在用")
        self.record("align", "--task", "T1", "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", "2026-11-20T10:30:00Z")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q2"]["level"], "有")
        self.assertIn("重新对齐", " ".join(report["questions"]["Q2"]["notes"]))

    def realign(self, task, approved_at, realign_at="2026-11-20T10:30:00Z"):
        with (self.root / "records/approvals.md").open("a", encoding="utf-8") as stream:
            stream.write(f"\n## {task}-realign\n\n- {task} {approved_at} 主人同意缩小范围。\n")
        self.record("align", "--task", task, "--components", "app", "--owner-minutes", "1", "--outcome", "realigned",
                    "--at", realign_at, "--approval-ref", f"records/approvals.md#{task}-realign",
                    "--approved-at", approved_at)

    def test_adv_n10_approval_before_realign_record_passes(self):
        # align 10:00 < approved 10:20 <= realign recorded 10:30 < deliver 11:00
        self.task("T2", audit=False)
        self.realign("T2", "2026-11-20T10:20:00Z")
        self.assertEqual(self.levels("app")["Q2"], "在用")

    def test_adv_n10_approval_outside_the_window_fails(self):
        cases = (("before the previous align", "2026-11-20T09:50:00Z", "不晚于上一条 align"),
                 ("after the realign event", "2026-11-20T10:40:00Z", "晚于这条 realign 事件"))
        for index, (label, approved, message) in enumerate(cases):
            with self.subTest(label):
                task = f"W{index}"
                self.task(task, audit=False, at=f"2026-11-2{index + 1}T10:00:00Z")
                self.realign(task, approved.replace("2026-11-20", f"2026-11-2{index + 1}"),
                             realign_at=f"2026-11-2{index + 1}T10:30:00Z")
                report = self.status_report()["app"]
                self.assertEqual(report["questions"]["Q2"]["level"], "有")
                self.assertIn(message, " ".join(report["questions"]["Q2"]["notes"]))


class N11To17JudgeTest(StatusTestCase):
    def test_adv_n11_contract_peer_needs_token_boundary(self):
        data = profile_with(cmd=f"{PY} app/tests/contract.py")
        data["components"][0]["interfaces_with"] = ["tools"]
        self.write("app/tests/contract.py", script(["COLLECTED 1", "PASS app/tests/contract.py::contract_toolsmith"])
                   .replace("import sys", "import sys\n# contract_toolsmith"))
        self.write_profile(data, commit=True)
        self.verify(expect=0)
        notes = " ".join(self.status_report()["app"]["questions"]["Q3"]["notes"])
        self.assertIn("契约用例", notes)

    def test_adv_n11_dotted_label_is_not_the_component(self):
        self.write_profile(commit=True)
        self.task("T1", components="app,tools", risk="costly", audit=False)
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace("1. 每条验收：机器判：负数加法 过，", "1. [app.py] 机器判：负数加法 过，"),
                       encoding="utf-8")
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_adv_n12_failures_with_exit_zero_void_the_evidence(self):
        self.write("app/tests/zero.py", script(["COLLECTED 2", "PASS app/tests/zero.py::sys", "FAIL app/tests/zero.py::exit"]))
        self.write_profile(profile_with(cmd=f"{PY} app/tests/zero.py"), commit=True)
        self.verify()
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("退出码" in f["text"] for f in report["findings"]), report["findings"])

    def test_adv_n13_fake_summary_printed_by_a_test(self):
        for name in ("s_rA_fake", "rA_fake_captured"):
            result = parse_output((FIXTURES / f"{name}.txt").read_text(encoding="utf-8")).as_dict()
            self.assertEqual(sorted(result["passed"]), ["tests/test_fake.py::test_prints_fake_summary",
                                                        "tests/test_fake.py::test_real"], name)
            self.assertEqual(result["problems"], [], name)

    def test_adv_n14_did_not_raise_is_an_assertion(self):
        result = parse_output((FIXTURES / "rA_fake_captured.txt").read_text(encoding="utf-8")).as_dict()
        self.assertEqual(result["failed"]["tests/test_fake.py::test_raises"]["kind"], "assertion")

    def test_adv_n17_machine_row_without_case_name_in_delivery(self):
        self.write_profile(commit=True)
        self.task("T1", audit=False)
        doc = self.root / "records/T1.md"
        doc.write_text(doc.read_text(encoding="utf-8").replace(f"1. 每条验收：机器判：负数加法 过，`{ADD_NEG}`",
                                                               "1. 每条验收：负数加法 过（机器判）"), encoding="utf-8")
        self.verify(expect=0)
        self.assertEqual(self.levels("app")["Q3"], "有")

    def test_adv_n18_fail_reason_does_not_hide_a_conflict(self):
        result = parse_output("COLLECTED 2\nPASS x\nFAIL x - boom\nPASS y\n").as_dict()
        self.assertNotIn("x", result["passed"])
        self.assertIn("x", result["conflicting"])


class N15N16InjectionTest(RepoTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile()
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        self.fix = self.commit("fix")
        self.write("app/__init__.py", "# arithmetic helpers\n")  # a product change that fixes nothing
        self.cosmetic = self.commit("comment only")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")

    def defect(self, fix, case, at):
        return self.record_json("defect", "--task", "T1", "--path", "加法", "--from", "review", "--q", "Q4",
                                "--fix", fix, "--regression", case, "--at", at)

    def inject(self, defect_id, *extra, expect=None):
        code, out, err = self.cli("verify", "--inject", defect_id, "--copy-root", str(self.copies), "--json", *extra,
                                  expect=expect)
        return code, (json.loads(out) if out.strip() else None), err

    def test_adv_n15_not_blocked_cannot_be_relabelled(self):
        good = self.defect(f"commit:{self.fix}", ADD_NEG, "2026-11-20T11:00:00Z")
        weak = self.defect(f"commit:{self.cosmetic}", ADD_BASIC, "2026-11-20T12:00:00Z")
        self.verify(expect=0)
        self.assertEqual(self.inject(good["id"])[1]["outcome"], "blocked")
        self.assertEqual(self.inject(weak["id"])[1]["outcome"], "not-blocked")
        evidence = self.base / "excuse.txt"
        evidence.write_text("借口\n", encoding="utf-8")
        code, _, err = self.inject(weak["id"], "--not-applicable", "借口", "--evidence", str(evidence), "--by", "复审员")
        self.assertEqual(code, 2, err)
        self.assertNotEqual(self.levels("app")["Q4"], "被证实")

    def test_adv_n16_injection_checks_rerun_flags(self):
        self.write("pytest.ini", "[pytest]\naddopts = --reruns 3\n")
        self.commit("rerun flags")
        good = self.defect(f"commit:{self.fix}", ADD_NEG, "2026-11-20T11:00:00Z")
        self.verify()
        _, receipt, _ = self.inject(good["id"])
        self.assertNotEqual(receipt["outcome"], "blocked")
        self.assertTrue(any(f.get("blacklist") for f in receipt["findings"]), receipt["findings"])


class N19To25MiscTest(StatusTestCase):
    def test_adv_n19_fingerprints_do_not_depend_on_checkout_path(self):
        self.write_profile(commit=True)
        first = self.cli_json("status")
        clone = self.base / "clone2"
        subprocess.run(["git", "clone", "-q", str(self.root), str(clone)], check=True)
        original, self.root = self.root, clone
        try:
            second = self.cli_json("status")
        finally:
            self.root = original
        self.assertEqual(first["snapshot"], second["snapshot"])
        self.assertEqual(first["fingerprint"], second["fingerprint"])

    def test_adv_n20_local_default_branch_not_counted_with_origin_head(self):
        self.write_profile(commit=True)
        remote = self.base / "origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.root), str(remote)], check=True)
        self.git("remote", "add", "origin", str(remote))
        self.git("fetch", "-q", "origin")
        self.git("remote", "set-head", "origin", "main")
        record = self.cli_json("entropy")
        self.assertEqual(record["branches"]["base"], "origin/main")
        self.assertEqual((record["branches"]["merged"], record["branches"]["unmerged"]), (0, 0))

    def test_adv_n21_unknown_component_runs_nothing(self):
        self.write_profile(commit=True)
        code, _, err = self.cli("verify", "--component", "app,nonexistent", "--copy-root", str(self.copies))
        self.assertEqual(code, 2)
        self.assertIn("nonexistent", err)
        self.assertFalse((repo_state_dir(self.root) / "receipts").exists()
                         and any((repo_state_dir(self.root) / "receipts").glob("*.json")))

    def test_adv_n21_inject_without_commits_is_a_clear_error(self):
        empty = self.base / "empty"
        empty.mkdir()
        subprocess.run(["git", "init", "-q", str(empty)], check=True)
        original, self.root = self.root, empty
        try:
            self.write_profile()
            self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                        "reversible", "--owner-minutes", "1", "--outcome", "started")
            defect = self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                      "--fix", "commit:abc", "--regression", ADD_NEG)
            code, _, err = self.cli("verify", "--inject", defect["id"])
        finally:
            self.root = original
        self.assertEqual(code, 2)
        self.assertIn("没有提交", err)

    def test_adv_n21_receipt_records_git_version(self):
        self.write_profile(commit=True)
        _, out, _ = self.verify("--json", expect=0)
        self.assertTrue(json.loads(out)[0]["tools"]["git"].startswith("git version"))

    def test_adv_n22_q7_needs_all_three_budgets(self):
        data = base_profile(budgets={"must_read_bytes": 100000})
        self.write_profile(data, commit=True)
        self.task("T1", audit=False)
        self.cli("entropy", expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q7"]["level"], "有")
        self.assertIn("预算", " ".join(report["questions"]["Q7"]["notes"]))

    def test_adv_n23_profile_pointers_stay_inside_the_repository(self):
        outside = self.base / "outside.md"
        outside.write_text("# x\n", encoding="utf-8")
        (self.root / "docs").mkdir(exist_ok=True)
        os.symlink(str(outside), str(self.root / "docs" / "link.md"))
        for field, value in (("must_read", ["../outside.md"]), ("knowledge", {"constraints": str(outside)}),
                             ("authority", {"source": "docs/link.md", "gates": []})):
            with self.subTest(field):
                self.write_profile(base_profile(**{field: value}))
                code, out, _ = self.cli("validate")
                self.assertEqual(code, 1, out)
                self.assertIn("仓库", out)

    def test_adv_n24_husky_lookalike_and_non_executable_gate(self):
        (self.root / ".husky").mkdir()
        executable(self.root / ".husky-evil" / "pre-commit", "#!/bin/sh\nexit 0\n")
        self.git("config", "core.hooksPath", ".husky-evil")
        self.write_profile(commit=True)
        self.assertEqual(self.levels("app")["Q6"], "无")
        shutil.rmtree(self.root / ".husky")
        self.git("config", "--unset", "core.hooksPath")
        data = base_profile()
        data["authority"]["gates"] = ["scripts/gate.sh"]
        self.write("scripts/gate.sh", "#!/bin/sh\necho checking\n")
        self.write_profile(data, commit=True)
        self.assertEqual(self.levels("app")["Q6"], "无")

    def test_adv_n24_judge_gaps_must_exist(self):
        self.write_profile(profile_with(gaps="docs/GAPS.md#模拟器缺口"), commit=True)
        self.verify(expect=0)
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q3"]["level"], "有")
        self.assertTrue(any("gaps" in f["text"] for f in report["findings"]), report["findings"])

    def test_adv_n25_defect_must_belong_to_a_typed_component(self):
        self.write_profile(commit=True)
        self.task("T1", components="app,data", audit=False)
        _, _, err = self.record("defect", "--task", "T1", "--component", "data", "--path", "p", "--from", "review",
                                "--q", "Q4", "--fix", "commit:HEAD", "--regression", ADD_NEG, expect=2)
        self.assertIn("type", err)


if __name__ == "__main__":
    unittest.main()
