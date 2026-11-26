"""projectRicoh pilot fixes (SPEC v0.8.2, v0.8.3): F1 uncommitted paths by owner, F2 cleanup checks only the copy,
F3 judge defer exit codes, F4 judge tiers, F5 judge.inputs, and three hints.

Every fix has its counterexamples: a defer code never hides a failure, a change inside the component under
test stays pending, tier receipts of different commits are never combined, and old profiles behave as before.
"""

import json
import shutil
import unittest
from unittest import mock

from support import PY, RepoTestCase, base_profile, judge

from agent_ready import verify as verify_mod
from agent_ready.profile import validate_profile_data
from agent_ready.state import repo_state_dir

from test_status import ALIGNMENT, StatusTestCase

ADD_NEG = "app/tests/run_checks.py::add_negative"
DEEP = "app/tests/run_full.py::deep"

FULL_CHECKS = '''\
import sys
print("COLLECTED 1")
print("PASS app/tests/run_full.py::deep")


def deep():
    return True


sys.exit(0)
'''


def script(*lines, code=0):
    return "import sys\n" + "".join(f"print({line!r})\n" for line in lines) + f"sys.exit({code})\n"


def profile_with(**judge_changes):
    data = base_profile()
    data["components"][0]["judge"] = judge(**judge_changes)
    return data


def tier_profile(full=None, **judge_changes):
    data = profile_with(**judge_changes)
    data["components"][0]["judge"]["tiers"] = {"full": full or judge(cmd=f"{PY} app/tests/run_full.py")}
    return data


class Base(StatusTestCase):
    def receipts(self, *args, expect=None):
        code, out, err = self.verify("--json", *args, expect=expect)
        return code, json.loads(out) if out.strip() else None, err

    def stored(self, receipt_id):
        return repo_state_dir(self.root) / "receipts" / f"{receipt_id}.json"

    def q3(self, component="app"):
        return self.status_report()[component]["questions"]["Q3"]

    def all_findings(self, component="app"):
        return self.status_report()[component]["findings"]


# ---------------------------------------------------------------- F3: defer exit codes

class DeferExitTest(Base):
    def defer_judge(self, *lines, code=75, defer=(75,)):
        self.write("app/tests/defer.py", script(*lines, code=code))
        extra = {"defer_exit": list(defer)} if defer is not None else {}
        self.write_profile(profile_with(cmd=f"{PY} app/tests/defer.py", **extra), commit=True)

    def test_pure_defer_code_is_pending_and_no_q3_finding(self):
        self.defer_judge("# loadgate deferred (exit 75): host busy")
        code, receipts, _ = self.receipts()
        self.assertEqual(code, 1)
        receipt = receipts[0]
        self.assertEqual(receipt["outcome"], "pending")
        self.assertEqual(receipt["judge_status"], "deferred")
        self.assertEqual(receipt["findings"], [])
        reasons = " ".join(p["reason"] for p in receipt["pending"])
        self.assertIn("延后", reasons)
        # The parser's own record of the raw output stays in `result` (it is re-derived from the log); the
        # receipt's conclusions, the status notes and the CLI never call it a protocol problem.
        self.assertNotIn("识别不了通过名单协议", json.dumps([receipt["pending"], receipt["findings"]], ensure_ascii=False))
        q3 = self.q3()
        self.assertEqual(q3["level"], "有")
        self.assertIn("裁判延后（退出码 75", " ".join(q3["notes"]))
        self.assertFalse([f for f in self.all_findings() if f["q"] == "Q3"])
        self.assertNotIn("识别不了通过名单协议", json.dumps(self.status_report()["app"], ensure_ascii=False))
        _, out, _ = self.verify()
        self.assertIn("延后，待重跑", out)
        self.assertNotIn("识别不了通过名单协议", out)

    def test_defer_code_with_pass_lines_and_no_failure_is_deferred(self):
        self.defer_judge("COLLECTED 2", f"PASS {ADD_NEG}", "# loadgate deferred at group boundary (exit 75)")
        receipt = self.receipts()[1][0]
        self.assertEqual(receipt["judge_status"], "deferred")
        self.assertEqual(receipt["findings"], [])
        self.assertEqual(self.q3()["level"], "有")

    def assert_failed(self, receipt):
        self.assertEqual(receipt["outcome"], "failed")
        self.assertEqual(receipt["judge_status"], "exec-failed")
        texts = [f["text"] for f in receipt["findings"] if f["q"] == "Q3"]
        self.assertIn("裁判退出码 75", texts)
        self.assertTrue(any("不算延后" in t for t in texts), texts)

    def test_fail_line_then_defer_code_is_failure(self):
        self.defer_judge(f"FAIL {ADD_NEG}")
        self.assert_failed(self.receipts()[1][0])
        self.assertTrue([f for f in self.all_findings() if f["q"] == "Q3"])

    def test_pass_protocol_failure_then_defer_code_is_failure(self):
        self.defer_judge("COLLECTED 2", f"PASS {ADD_NEG}", "FAIL app/tests/run_checks.py::add_basic")
        self.assert_failed(self.receipts()[1][0])

    def test_pytest_failure_lines_then_defer_code_are_failure(self):
        for lines in (["FAILED tests/test_x.py::test_a - assert 1 == 2"],
                      ["tests/test_x.py::test_a FAILED [ 50%]"],
                      ["ERROR tests/test_x.py::test_b"],
                      ["SUBFAILED[0] tests/test_x.py::test_c - boom"],
                      ["==== 1 failed, 2 passed in 0.10s ===="]):
            with self.subTest(lines=lines):
                self.defer_judge(*lines)
                self.assert_failed(self.receipts()[1][0])

    def test_code_outside_list_still_fails(self):
        self.defer_judge("# busy", code=1)
        receipt = self.receipts()[1][0]
        self.assertEqual(receipt["outcome"], "failed")
        self.assertIn("裁判退出码 1", [f["text"] for f in receipt["findings"]])

    def test_without_defer_exit_75_is_failure_as_before(self):
        self.defer_judge("# loadgate deferred", defer=None)
        receipt = self.receipts()[1][0]
        self.assertEqual(receipt["outcome"], "failed")
        self.assertEqual(receipt["judge_status"], "exec-failed")
        self.assertIn("裁判退出码 75", [f["text"] for f in receipt["findings"]])
        self.assertIn("识别不了通过名单协议", [p["reason"] for p in receipt["pending"]])
        self.assertNotIn("defer_exit", receipt["judge"])

    def test_receipt_claiming_defer_without_log_support_is_void(self):
        self.defer_judge(f"FAIL {ADD_NEG}")
        receipt = self.receipts()[1][0]
        path = self.stored(receipt["id"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(outcome="pending", judge_status="deferred", findings=[],
                    evidence={"ok": False, "problems": []},
                    pending=[{"reason": "裁判延后", "how": "重跑"}])
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        notes = " ".join(self.q3()["notes"])
        self.assertIn("收据记为延后，但原始日志不支持", notes)

    def test_defer_exit_validation(self):
        for bad in ([0], ["75"], [75, 75], 75, [True], [256]):
            with self.subTest(bad=bad):
                problems = validate_profile_data(profile_with(defer_exit=bad))
                self.assertTrue(any("defer_exit" in p for p in problems), problems)
        self.assertEqual(validate_profile_data(profile_with(defer_exit=[75, 99])), [])

    def test_defer_exit_changes_judge_key_only_when_set(self):
        plain = judge()
        self.assertEqual(verify_mod.judge_key(plain), verify_mod.judge_key(dict(plain, defer_exit=[])))
        self.assertNotEqual(verify_mod.judge_key(plain), verify_mod.judge_key(dict(plain, defer_exit=[75])))


# ---------------------------------------------------------------- F2: cleanup checks only the copy

GIT_ID = "-c user.name=t -c user.email=t@example.invalid"


class CleanupScopeTest(Base):
    def judge_doing(self, shell):
        self.write_profile(profile_with(cmd=f"{shell} && {PY} app/tests/run_checks.py"), commit=True)

    def test_commit_on_main_worktree_during_verify_is_environment_change(self):
        self.judge_doing(f"git -C '{self.root}' {GIT_ID} commit -q --allow-empty -m during-verify")
        code, receipts, _ = self.receipts()
        receipt = receipts[0]
        self.assertTrue(receipt["cleanup"]["ok"], receipt["cleanup"])
        self.assertEqual(receipt["cleanup"]["problems"], [])
        self.assertTrue(any("HEAD 变了" in c for c in receipt["cleanup"]["environment_changes"]))
        self.assertFalse([f for f in receipt["findings"] if f["q"] == "Q6"])
        self.assertNotEqual(code, 3)
        # The receipt is for the old HEAD: it simply no longer counts, as before.
        self.assertIn("提交变了", " ".join(self.q3()["notes"]))
        self.assertFalse([f for f in self.all_findings() if f["q"] == "Q6" and "清理" in f["text"]])

    def test_unrelated_worktrees_added_and_removed_are_environment_changes(self):
        old = self.base / "wt-old"
        self.git("worktree", "add", "-q", "--detach", str(old))
        new = self.base / "wt-new"
        self.judge_doing(f"git -C '{self.root}' worktree remove --force '{old}' && "
                         f"git -C '{self.root}' worktree add -q --detach '{new}'")
        code, receipts, _ = self.receipts()
        cleanup = receipts[0]["cleanup"]
        self.assertTrue(cleanup["ok"], cleanup)
        changes = " ".join(cleanup["environment_changes"])
        self.assertIn("多了和副本无关的 worktree", changes)
        self.assertIn("少了和副本无关的 worktree", changes)
        self.assertEqual(code, 0)
        self.git("worktree", "remove", "--force", str(new))
        self.git("worktree", "add", "-q", "--detach", str(old))
        _, out, _ = self.verify(expect=0)
        self.assertIn("环境变化（不算 Q6）", out)

    def test_unrelated_config_edit_is_environment_change(self):
        self.judge_doing(f"git -C '{self.root}' config arv2.note other-agent")
        cleanup = self.receipts()[1][0]["cleanup"]
        self.assertTrue(cleanup["ok"], cleanup)
        self.assertIn("源仓库的 .git/config 有和副本无关的改动", cleanup["environment_changes"])

    def test_worktree_registered_into_the_copy_is_q6(self):
        self.judge_doing(f"git -C '{self.root}' worktree add -q --detach \"$TMPDIR/inside\"")
        code, receipts, _ = self.receipts()
        receipt = receipts[0]
        self.assertEqual(code, 3)
        self.assertFalse(receipt["cleanup"]["ok"])
        self.assertTrue(any("指向副本目录的 worktree 登记" in p for p in receipt["cleanup"]["problems"]))
        self.assertTrue([f for f in receipt["findings"] if f["q"] == "Q6"])
        self.assertIn("副本清理失败", " ".join(self.q3()["notes"]))

    def test_config_naming_the_copy_is_q6(self):
        self.judge_doing(f"git -C '{self.root}' config arv2.copy \"$TMPDIR\"")
        code, receipts, _ = self.receipts()
        self.assertEqual(code, 3)
        self.assertIn("源仓库的 .git/config 里写进了副本目录的路径", receipts[0]["cleanup"]["problems"])

    def test_copy_left_behind_is_q6(self):
        self.write_profile(commit=True)
        real = shutil.rmtree

        def refuse(path, *args, **kwargs):
            if "agent-ready-run-" in str(path) and not str(path).endswith("template"):
                raise OSError("busy")
            return real(path, *args, **kwargs)
        with mock.patch.object(verify_mod.shutil, "rmtree", side_effect=refuse):
            code, receipts, _ = self.receipts()
        cleanup = receipts[0]["cleanup"]
        self.assertEqual(code, 3)
        self.assertFalse(cleanup["ok"])
        self.assertTrue(any("副本目录还在" in p for p in cleanup["problems"]), cleanup)
        self.assertTrue([f for f in receipts[0]["findings"] if f["q"] == "Q6"])

    def test_registry_changes_classifier(self):
        run_dir = self.base / "copies" / "agent-ready-run-x"
        before = {"worktree_list": f"worktree {self.root}\nHEAD aaaa\nbranch refs/heads/main\n"}
        after = {"worktree_list": f"worktree {self.root}\nHEAD bbbb\nbranch refs/heads/main\n\n"
                                  f"worktree {run_dir}/repo/wt\nHEAD bbbb\ndetached\n"}
        problems, changes = verify_mod.registry_changes(before, after, run_dir)
        self.assertEqual(len(problems), 1)
        self.assertIn("HEAD 变了", changes[0])


# ---------------------------------------------------------------- F1: uncommitted paths by owner

class DirtyPathsTest(Base):
    def test_unrelated_edits_do_not_make_pending_and_are_listed(self):
        self.write_profile(commit=True)
        self.write("AGENTS.md", (self.root / "AGENTS.md").read_text(encoding="utf-8") + "\n- 新规矩\n")
        self.write("tools/helper.py", "print('changed')\n")
        self.write("data/sample.txt", "y\n")
        code, receipts, _ = self.receipts()
        receipt = receipts[0]
        self.assertEqual(code, 0)
        self.assertEqual(receipt["outcome"], "ran")
        self.assertEqual(receipt["pending"], [])
        self.assertNotIn("dirty", receipt)
        self.assertEqual(receipt["unrelated_dirty"], ["AGENTS.md", "data/sample.txt", "tools/helper.py"])
        self.assertEqual(self.q3()["level"], "在用")
        _, out, _ = self.verify()
        self.assertIn("无关的未提交改动（不影响结论）", out)
        # Further unrelated edits leave the receipt usable (scoped snapshot, SPEC §2.5.9).
        self.write("AGENTS.md", (self.root / "AGENTS.md").read_text(encoding="utf-8") + "\n- 又一条\n")
        self.assertEqual(self.q3()["level"], "在用")

    def test_edit_inside_component_under_test_stays_pending(self):
        self.write_profile(commit=True)
        self.write("app/calc.py", "def add(a, b):\n    return b + a\n")
        receipt = self.receipts()[1][0]
        self.assertTrue(receipt["dirty"])
        self.assertTrue(any("app/calc.py" in p["reason"] for p in receipt["pending"]))
        self.assertEqual(self.q3()["level"], "有")

    def test_staged_only_edit_inside_component_stays_pending(self):
        self.write_profile(commit=True)
        self.write("app/extra.py", "x = 1\n")
        self.git("add", "app/extra.py")
        receipt = self.receipts()[1][0]
        self.assertTrue(receipt["dirty"])

    def test_edit_in_another_product_component_stays_pending(self):
        data = base_profile()
        data["components"][1]["product"] = True
        self.write_profile(data, commit=True)
        self.write("tools/helper.py", "print('changed')\n")
        receipt = self.receipts()[1][0]
        self.assertTrue(receipt["dirty"])
        self.assertNotIn("unrelated_dirty", receipt)

    def test_rename_touching_component_counts_both_paths(self):
        self.write_profile(commit=True)
        self.git("mv", "data/sample.txt", "app/sample.txt")
        receipt = self.receipts()[1][0]
        self.assertTrue(receipt["dirty"])
        self.assertIn("data/sample.txt", receipt["unrelated_dirty"])
        self.git("reset", "-q", "--hard")
        self.git("mv", "app/calc.py", "data/calc.py")
        receipt = self.receipts()[1][0]
        self.assertTrue(receipt["dirty"], receipt)

    def test_later_edit_inside_component_voids_receipt(self):
        self.write_profile(commit=True)
        self.verify(expect=0)
        self.write("app/calc.py", "def add(a, b):\n    return b + a\n")
        self.assertIn("快照变了", " ".join(self.q3()["notes"]))

    def test_old_receipt_without_scope_keeps_whole_repo_snapshot(self):
        self.write_profile(commit=True)
        receipt = self.receipts(expect=0)[1][0]
        path = self.stored(receipt["id"])
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("snapshot_scope", "scoped_snapshot", "tier"):
            data.pop(key)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.q3()["level"], "在用")
        self.write("AGENTS.md", "# 规矩\n\n## 底线\n\n- 改了\n")
        self.assertIn("快照变了（HEAD、索引、已跟踪文件的改动或 profile）", " ".join(self.q3()["notes"]))


# ---------------------------------------------------------------- F4: judge tiers

class TiersTest(Base):
    def setUp(self):
        super().setUp()
        self.write("app/tests/run_full.py", FULL_CHECKS)
        self.commit("full tier")

    def test_old_profile_has_only_default_tier(self):
        self.write_profile(commit=True)
        receipt = self.receipts(expect=0)[1][0]
        self.assertEqual(receipt["tier"], "default")
        self.assertEqual(self.receipts("--component", "app", "--tier", "default", expect=0)[1][0]["tier"], "default")
        code, _, err = self.verify("--component", "app", "--tier", "full")
        self.assertEqual(code, 2)
        self.assertIn("组件 app 没有裁判层 full（已登记：default", err)
        self.task("T1")
        self.assertEqual(self.q3()["level"], "在用")

    def test_tier_flag_needs_exactly_one_component(self):
        self.write_profile(tier_profile(), commit=True)
        code, _, err = self.verify("--tier", "full")
        self.assertEqual(code, 2)
        self.assertIn("正好一个 --component", err)

    def test_each_tier_issues_its_own_receipt(self):
        self.write_profile(tier_profile(), commit=True)
        full = self.receipts("--component", "app", "--tier", "full", expect=0)[1][0]
        self.assertEqual(full["tier"], "full")
        self.assertEqual(full["result"]["passed"], [DEEP])
        default = self.receipts(expect=0)[1][0]
        self.assertEqual(default["tier"], "default")
        self.assertNotIn(DEEP, default["result"]["passed"])
        # A later default receipt does not replace the full tier's, and vice versa.
        self.task("T1", case=f"full:{DEEP}")
        self.assertEqual(self.q3()["level"], "在用", self.q3())

    def test_machine_case_with_tier_prefix_needs_that_tier(self):
        self.write_profile(tier_profile(), commit=True)
        self.task("T1", case=f"full:{DEEP}")
        self.verify(expect=0)
        q3 = self.q3()
        self.assertEqual(q3["level"], "有")
        self.assertIn("没有 full 层的 verify 收据", " ".join(q3["notes"]))
        self.verify("--component", "app", "--tier", "full", expect=0)
        self.assertEqual(self.q3()["level"], "在用")

    def test_tier_case_must_be_in_that_tiers_pass_list(self):
        self.write_profile(tier_profile(), commit=True)
        self.task("T1", case=f"full:{ADD_NEG}")
        self.verify(expect=0)
        self.verify("--component", "app", "--tier", "full", expect=0)
        q3 = self.q3()
        self.assertEqual(q3["level"], "有")
        self.assertIn(f"不在 full 层的通过名单里：{ADD_NEG}", " ".join(q3["notes"]))

    def test_tier_receipts_of_different_commits_are_not_combined(self):
        self.write_profile(tier_profile(), commit=True)
        self.task("T1", case=f"full:{DEEP}")
        self.verify("--component", "app", "--tier", "full", expect=0)
        self.write("app/other.py", "x = 1\n")
        self.commit("new candidate")
        self.verify(expect=0)
        q3 = self.q3()
        self.assertEqual(q3["level"], "有")
        self.assertIn("full 层最新的收据不能用：提交变了", " ".join(q3["notes"]))

    def test_tier_receipt_with_forged_commit_is_not_combined(self):
        self.write_profile(tier_profile(), commit=True)
        self.task("T1", case=f"full:{DEEP}")
        full = self.receipts("--component", "app", "--tier", "full", expect=0)[1][0]
        first_head = full["commit"]
        self.write("app/other.py", "x = 1\n")
        self.commit("new candidate")
        self.verify(expect=0)
        path = self.stored(full["id"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["commit"] = self.git("rev-parse", "HEAD")  # claims the new commit; its log header still says the old
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertNotEqual(first_head, data["commit"])
        self.assertEqual(self.q3()["level"], "有")

    def test_unknown_tier_prefix_is_a_clear_note(self):
        self.write_profile(tier_profile(), commit=True)
        self.task("T1", case=f"ful:{DEEP}")
        self.verify(expect=0)
        notes = " ".join(self.q3()["notes"])
        self.assertIn("`ful` 不是组件 app 登记的裁判层，已登记：default、full", notes)
        code, _, err = self.verify("--component", "app", "--tier", "ful")
        self.assertEqual(code, 2)
        self.assertIn("没有裁判层 ful（已登记：default、full", err)

    def test_default_tier_names_with_double_colon_are_unchanged(self):
        self.assertEqual(verify_split("full:" + DEEP), ("full", DEEP))
        self.assertEqual(verify_split(DEEP), ("default", DEEP))
        self.assertEqual(verify_split("full::x"), ("default", "full::x"))
        self.assertEqual(verify_split("other:x"), ("default", "other:x"))
        self.assertEqual(verify_split("default:x"), ("default", "default:x"))

    def test_tier_validation(self):
        bad = tier_profile()
        bad["components"][0]["judge"]["tiers"] = {"default": judge()}
        self.assertTrue(any("层名 default 留给" in p for p in validate_profile_data(bad)))
        nested = tier_profile(full=dict(judge(), tiers={}))
        self.assertTrue(any("tiers.full.tiers" in p for p in validate_profile_data(nested)))
        named = tier_profile()
        named["components"][0]["judge"]["tiers"] = {"-x": judge()}
        self.assertTrue(any("层名必须是" in p for p in validate_profile_data(named)))
        partial = tier_profile(full={"cmd": "x"})
        self.assertTrue(any("tiers.full.timeout_s: 缺少字段" in p for p in validate_profile_data(partial)))
        self.assertEqual(validate_profile_data(tier_profile()), [])

    def test_adding_a_tier_keeps_default_receipts_valid(self):
        self.write_profile(commit=True)
        before = self.receipts(expect=0)[1][0]["judge_key"]
        self.write_profile(tier_profile())
        self.assertEqual(verify_mod.judge_key(tier_profile()["components"][0]["judge"]), before)


def verify_split(name):
    from agent_ready.status import split_tier_case
    return split_tier_case(name, ["default", "full"])


# ---------------------------------------------------------------- hints

class HintsTest(Base):
    def test_second_owner_approval_line_hint(self):
        self.write_profile(commit=True)
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            "────────── 批准线", "主人批准：同意（2026-11-20T09:30:00Z，records/approvals.md#T1）\n────────── 批准线")
        self.task("T1", doc=doc)
        notes = " ".join(self.status_report()["app"]["questions"]["Q2"]["notes"])
        self.assertIn("不止一行 `主人批准：`", notes)
        self.assertIn("补充批准请写 `补充批准：`", notes)

    def test_q1_missing_citation_hint_names_knowledge_sources(self):
        self.write_profile(commit=True)
        doc = ALIGNMENT.format(task="T1", case=ADD_NEG, approved="2026-11-20T09:00:00Z").replace(
            "`docs/CONSTRAINTS.md#只用标准库`", "经验")
        self.task("T1", doc=doc)
        notes = " ".join(self.status_report()["app"]["questions"]["Q1"]["notes"])
        self.assertIn("没有用 `文件#小节` 引用现行约束", notes)
        self.assertIn("profile.knowledge 登记的文件 docs/CONSTRAINTS.md", notes)
        self.assertIn("小节标题一字不差", notes)


# ---------------------------------------------------------------- F5: judge.inputs

class InputsTest(Base):
    INPUTS = ["app/calc.py", "app/tests/"]

    def setUp(self):
        super().setUp()
        self.write("app/tests/notes.txt", "fixture\n")
        self.write("app/tests/run_full.py", FULL_CHECKS)
        self.commit("inputs fixtures")

    def profile(self, inputs=None, **extra):
        return profile_with(inputs=list(inputs or self.INPUTS), **extra)

    def test_without_inputs_any_commit_voids_as_before(self):
        self.write_profile(commit=True)
        self.verify(expect=0)
        self.write("AGENTS.md", "# 规矩\n\n## 底线\n\n- 只改了看板\n")
        self.commit("state: board only")
        self.assertIn("提交变了", " ".join(self.q3()["notes"]))

    def test_unrelated_commit_keeps_receipt(self):
        self.write_profile(self.profile(), commit=True)
        receipt = self.receipts(expect=0)[1][0]
        self.assertEqual(receipt["snapshot_scope"], "inputs")
        self.assertEqual(receipt["inputs"], ["app/calc.py", "app/tests"])
        self.write("AGENTS.md", "# 规矩\n\n## 底线\n\n- 只改了看板\n")
        self.commit("state: board only")
        self.write("data/sample.txt", "z\n")
        self.commit("state: data only")
        self.assertEqual(self.q3()["level"], "在用", self.q3())

    def test_changed_input_file_voids(self):
        self.write_profile(self.profile(), commit=True)
        self.verify(expect=0)
        self.write("app/calc.py", "def add(a, b):\n    return b + a\n")
        self.commit("touch an input")
        notes = " ".join(self.q3()["notes"])
        self.assertIn("裁判输入（judge.inputs）的内容变了", notes)

    def test_one_byte_in_an_input_directory_voids(self):
        self.write_profile(self.profile(), commit=True)
        self.verify(expect=0)
        self.write("app/tests/notes.txt", "fixture!\n")
        self.commit("one byte")
        self.assertIn("内容变了", " ".join(self.q3()["notes"]))

    def test_deleted_file_inside_input_voids(self):
        self.write_profile(self.profile(), commit=True)
        self.verify(expect=0)
        self.git("rm", "-q", "app/tests/notes.txt")
        self.commit("delete inside an input")
        self.assertIn("内容变了", " ".join(self.q3()["notes"]))

    def test_uncommitted_edit_on_input_voids(self):
        self.write_profile(self.profile(), commit=True)
        self.verify(expect=0)
        self.write("app/tests/notes.txt", "edited\n")
        self.assertIn("内容变了", " ".join(self.q3()["notes"]))

    def test_input_missing_at_verify_is_an_error(self):
        self.write_profile(self.profile(["app/calc.py", "app/nope.py"]), commit=True)
        code, _, err = self.verify()
        self.assertEqual(code, 2)
        self.assertIn("judge.inputs 里的路径在候选提交里不存在：app/nope.py", err)
        self.assertFalse((repo_state_dir(self.root) / "receipts").is_dir()
                         and list((repo_state_dir(self.root) / "receipts").glob("*.json")))
        code, out, _ = self.cli("validate")
        self.assertEqual(code, 1)
        self.assertIn("judge.inputs 路径在 HEAD 里不存在：app/nope.py", out)

    def test_input_path_removed_later_is_not_unchanged(self):
        self.write("app/extra.py", "x = 1\n")
        self.commit("extra")
        self.write_profile(self.profile(["app/calc.py", "app/extra.py"]), commit=True)
        self.verify(expect=0)
        self.git("rm", "-q", "app/extra.py")
        self.commit("remove an input path")
        notes = " ".join(self.q3()["notes"])
        self.assertIn("judge.inputs 里的路径在当前提交里不存在：app/extra.py（不当成没变）", notes)

    def test_dirty_input_outside_components_is_pending(self):
        self.write_profile(self.profile(["app/calc.py", "data/sample.txt"]), commit=True)
        self.write("data/sample.txt", "dirty\n")
        receipt = self.receipts()[1][0]
        self.assertTrue(receipt["dirty"])
        self.assertTrue(any("data/sample.txt" in p["reason"] for p in receipt["pending"]))

    def test_receipt_does_not_move_to_another_tier(self):
        data = self.profile()
        data["components"][0]["judge"]["tiers"] = {"full": judge(inputs=list(self.INPUTS))}
        self.write_profile(data, commit=True)
        full = self.receipts("--component", "app", "--tier", "full", expect=0)[1][0]
        self.assertIn("没有 verify 收据", " ".join(self.q3()["notes"]))
        path = self.stored(full["id"])
        forged = json.loads(path.read_text(encoding="utf-8"))
        forged["tier"] = "default"
        path.write_text(json.dumps(forged, ensure_ascii=False), encoding="utf-8")
        self.assertIn("内容变了", " ".join(self.q3()["notes"]))
        profile = verify_mod.Profile(data, self.root / ".agent-ready/profile.json")
        here = verify_mod.inputs_digest(self.root, profile, "app", "full", self.INPUTS)[0]
        self.assertNotEqual(here, verify_mod.inputs_digest(self.root, profile, "tools", "full", self.INPUTS)[0])
        self.assertNotEqual(here, verify_mod.inputs_digest(self.root, profile, "app", "default", self.INPUTS)[0])

    def test_tiers_of_different_commits_still_not_combined(self):
        data = self.profile()
        data["components"][0]["judge"]["tiers"] = {"full": judge(cmd=f"{PY} app/tests/run_full.py",
                                                                 inputs=list(self.INPUTS))}
        self.write_profile(data, commit=True)
        self.task("T1", case=f"full:{DEEP}")
        self.verify("--component", "app", "--tier", "full", expect=0)
        self.write("AGENTS.md", "# 规矩\n\n## 底线\n\n- 只改了看板\n")
        self.commit("state: board only")
        self.verify(expect=0)
        q3 = self.q3()
        self.assertEqual(q3["level"], "有")
        self.assertIn("不是同一个提交", " ".join(q3["notes"]))
        self.verify("--component", "app", "--tier", "full", expect=0)
        self.assertEqual(self.q3()["level"], "在用")

    def test_inputs_validation(self):
        for bad in ([], "app/", ["/abs"], ["../x"], ["."], ["app/", "app"], [3]):
            with self.subTest(bad=bad):
                problems = validate_profile_data(profile_with(inputs=bad))
                self.assertTrue(any("inputs" in p for p in problems), problems)
        self.assertEqual(validate_profile_data(self.profile()), [])
        self.assertEqual(verify_mod.judge_key(judge()), verify_mod.judge_key(dict(judge(), inputs=[])))
        self.assertNotEqual(verify_mod.judge_key(judge()), verify_mod.judge_key(judge(inputs=["app/"])))


# ---------------------------------------------------------------- hint: environment of status

class EnvHintTest(Base):
    def test_only_judge_variables_differ(self):
        self.write_profile(profile_with(env=["ARV2_NEEDED"]), commit=True)
        with mock.patch.dict("os.environ", {"ARV2_NEEDED": "/private/root"}):
            self.verify(expect=0)
            self.assertEqual(self.q3()["level"], "在用")
        notes = " ".join(self.q3()["notes"])
        self.assertIn("只差裁判需要的环境变量", notes)
        self.assertIn("请用和 verify 相同的环境变量运行 status", notes)
        self.assertIn("ARV2_NEEDED", notes)


if __name__ == "__main__":
    unittest.main()
