import json
import unittest
from pathlib import Path

from support import RepoTestCase

from agent_ready import ledger
from agent_ready.profile import load_profile

T0 = "2026-11-20T10:00:00Z"


class LedgerTest(RepoTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)
        self.base_sha = self.git("rev-parse", "HEAD")

    def align(self, task, components="app", difficulty="standard", risk="reversible", outcome="started",
              at=T0, expect=0, minutes="5"):
        args = ["align", "--task", task, "--components", components, "--owner-minutes", minutes,
                "--outcome", outcome, "--at", at]
        if difficulty:
            args += ["--difficulty", difficulty]
        if risk:
            args += ["--risk", risk]
        return self.record(*args, expect=expect)

    def start(self, task, ref="records/T.md", at="2026-11-20T10:05:00Z", expect=0):
        return self.record("start", "--task", task, "--alignment-ref", ref, "--base-ref", "HEAD", "--at", at,
                           expect=expect)

    def events(self):
        return ledger.read_events(ledger.ledger_path(self.root))

    def show(self, task):
        return self.record_json("show", task)

    def test_ledger_is_outside_repo_and_shared_by_worktrees(self):
        self.align("T1")
        path = ledger.ledger_path(self.root)
        self.assertNotIn(str(self.root), str(path))
        self.assertTrue(str(path).startswith(str(self.base / "state" / "agent-ready")))
        other = self.base / "wt"
        self.git("worktree", "add", "-q", "--detach", str(other))
        self.addCleanup(self.git, "worktree", "remove", "--force", str(other))
        self.assertEqual(ledger.ledger_path(other), path)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_events_have_ids_and_times_and_are_append_only(self):
        self.align("T1")
        self.start("T1")
        events = self.events()
        self.assertEqual(len({e["id"] for e in events}), 2)
        self.assertTrue(all(e["at"].endswith("Z") for e in events))
        first_line = ledger.ledger_path(self.root).read_text(encoding="utf-8").splitlines()[0]
        self.record("correction", "--target", events[0]["id"], "--set", "owner_minutes=8")  # raising needs no evidence
        self.assertEqual(ledger.ledger_path(self.root).read_text(encoding="utf-8").splitlines()[0], first_line)

    def test_start_requires_align(self):
        _, _, err = self.start("T9", expect=2)
        self.assertIn("还没有 align 事件", err)

    def test_inline_iff_routine(self):
        self.align("R1", difficulty="routine")
        _, _, err = self.start("R1", ref="records/R1.md", expect=2)
        self.assertIn("routine 任务的 alignment_ref 必须是 inline", err)
        self.start("R1", ref="inline")
        self.align("S1", difficulty="standard")
        _, _, err = self.start("S1", ref="inline", expect=2)
        self.assertIn("inline 只能用于 routine 任务", err)

    def test_routine_requires_reversible_components(self):
        _, _, err = self.align("R2", components="app,tools", difficulty="routine", expect=2)
        self.assertIn("组件 tools 是 costly，不能记成 routine", err)
        _, _, err = self.align("R3", difficulty="routine", risk="costly", expect=2)
        self.assertIn("routine 任务的风险必须是 reversible", err)

    def test_required_fields(self):
        self.align("T1")
        _, _, err = self.record("contact", "--task", "T1", "--components", "app", "--cause", "owner-change",
                                "--summary", "改了需求", "--evidence-ref", "thread#3", "--answer-source", "主人",
                                "--owner-minutes", "4", expect=2)
        self.assertIn("计入未预约接触的类别必须写归属哪一问", err)
        _, _, err = self.record("status", "--task", "T1", "--status", "delivered", expect=2)
        self.assertIn("交付用 deliver 事件记", err)
        _, _, err = self.record("align", "--task", "T2", "--components", "nope", "--owner-minutes", "1",
                                "--outcome", "started", "--difficulty", "hard", "--risk", "costly", expect=2)
        self.assertIn("profile 里没有组件 nope", err)
        _, _, err = self.record("align", "--task", "T3", "--components", "app", "--owner-minutes", "1",
                                "--outcome", "started", expect=2)
        self.assertIn("difficulty: 首次 align 必须写", err)

    def test_correction_overrides_target(self):
        self.align("T1")
        self.start("T1")
        contact = self.record_json("contact", "--task", "T1", "--components", "app", "--cause", "uncertain",
                                   "--q", "Q1", "--summary", "问了构建入口", "--evidence-ref", "thread#9",
                                   "--answer-source", "README", "--owner-minutes", "10")
        before = self.show("T1")
        self.assertEqual(before["contacts"]["undecided"], 1)
        self.record("correction", "--target", contact["id"], "--set", "cause=answer-was-available",
                    "--set", "owner_minutes=3", "--reason", "规矩里写着构建入口", "--evidence-ref", "AGENTS.md#底线")
        after = self.show("T1")
        self.assertEqual(after["contacts"]["avoidable"], 1)
        self.assertEqual(after["contacts"]["undecided"], 0)
        self.assertEqual(after["owner_minutes_estimate"], 5 + 3)
        self.assertEqual(len(after["corrected"]), 1)

    def test_bad_corrections_rejected(self):
        self.align("T1")
        events = self.events()
        _, _, err = self.record("correction", "--target", events[0]["id"], "--set", "id=x", expect=2)
        self.assertIn("不能更正", err)
        _, _, err = self.record("correction", "--target", events[0]["id"], "--set", "outcome=finished", expect=2)
        self.assertIn("更正后", err)
        self.record("correction", "--target", events[0]["id"], "--set", "owner_minutes=9")
        correction = self.events()[-1]
        _, _, err = self.record("correction", "--target", correction["id"], "--set", "owner_minutes=2", expect=2)
        self.assertIn("不能指向另一条更正", err)
        self.start("T1")
        _, _, err = self.record("correction", "--target", events[0]["id"], "--set", "difficulty=routine",
                                expect=2)
        self.assertIn("不能更正", err)  # first-align difficulty is fixed (impl r3 N5)

    def test_realign_union_and_narrowing_keeps_history(self):
        self.align("T1", components="app,tools", risk="costly")
        self.start("T1")
        self.align("T1", components="app", difficulty=None, risk=None, outcome="realigned",
                   at="2026-11-20T12:00:00Z")
        summary = self.show("T1")
        self.assertEqual(summary["accepted_components"], ["app"])
        self.assertEqual(summary["touched_components"], ["app", "tools"])
        self.assertEqual(summary["risk"], "costly")
        tasks, _ = ledger.fold(self.events())
        self.assertEqual([t.id for t in ledger.recent_tasks(tasks, "tools", "audit")], ["T1"])

    def test_realign_cannot_change_difficulty(self):
        self.align("T1")
        _, _, err = self.align("T1", difficulty="hard", risk=None, outcome="realigned", expect=2)
        self.assertIn("difficulty 以首次 align 为准", err)
        _, _, err = self.align("T1", expect=2)
        self.assertIn("已有首次 align", err)

    def test_contact_components_count_as_touched(self):
        self.align("T1")
        self.start("T1")
        self.record("contact", "--task", "T1", "--components", "tools", "--cause", "owner-corrected-agent",
                    "--q", "Q6", "--summary", "主人纠正了对 tools 的改动", "--evidence-ref", "thread#4",
                    "--answer-source", "AGENTS.md#底线", "--owner-minutes", "6")
        tasks, _ = ledger.fold(self.events())
        self.assertIn("T1", [t.id for t in ledger.recent_tasks(tasks, "tools", "audit")])

    def test_defect_component_autofill_and_residual_names(self):
        self.align("T1")
        self.start("T1")
        defect = self.record_json("defect", "--task", "T1", "--path", "加法", "--from", "review", "--q", "Q4",
                                  "--fix", "commit:HEAD", "--regression", "app/tests/run_checks.py::add_basic")
        self.assertEqual(defect["component"], "app")
        self.assertEqual(defect["regression_kind"], "test")
        _, _, err = self.record("defect", "--task", "T1", "--path", "手感", "--from", "hitl", "--q", "Q3",
                                "--fix", "commit:HEAD", "--regression", "没登记的名字", "--human-residual", expect=2)
        self.assertIn("没有登记在组件 app 的 human_residuals 里", err)
        _, _, err = self.record("defect", "--task", "T1", "--path", "手感", "--from", "hitl", "--q", "Q3",
                                "--fix", "commit:HEAD", "--regression", "手动试用", expect=2)
        self.assertIn("要按人判残余记", err)
        self.record("defect", "--task", "T1", "--path", "手感", "--from", "hitl", "--q", "Q3",
                    "--fix", "commit:HEAD", "--regression", "手动试用", "--human-residual")
        _, _, err = self.record("defect", "--task", "T1", "--path", "x", "--from", "review", "--q", "Q4",
                                "--fix", "HEAD", "--regression", "a", expect=2)
        self.assertIn("fix: 写成 commit:", err)

    def test_defect_needs_component_on_multi_component_task(self):
        self.align("T1", components="app,tools", risk="costly")
        _, _, err = self.record("defect", "--task", "T1", "--path", "x", "--from", "review", "--q", "Q4",
                                "--fix", "commit:HEAD", "--regression", "a", expect=2)
        self.assertIn("defect 要写 --component", err)

    def test_deliver_computes_duration_and_entropy(self):
        self.align("T1")
        self.start("T1", at="2026-11-20T10:00:00Z")
        self.write("app/new.py", "x = 1\n" * 10)
        self.git("rm", "-q", "data/sample.txt")
        self.write("app/calc.py", "def add(a, b):\n    return a + b  # same\n")
        self.commit("work")
        event = self.record_json("deliver", "--task", "T1", "--delivery-note-ref", "records/T.md#交付",
                                 "--head-ref", "HEAD", "--at", "2026-11-20T11:30:00Z")
        computed = event["computed"]
        self.assertEqual(computed["duration_s"], 5400)
        delta = computed["entropy"]
        self.assertEqual((delta["added_files"], delta["added_bytes"]), (1, 60))
        self.assertEqual((delta["deleted_files"], delta["deleted_bytes"]), (1, 2))
        self.assertEqual(delta["residual_files"], 0)
        self.assertEqual(delta["residual_bytes"], 60 - 2 + len("  # same"))
        _, _, err = self.record("deliver", "--task", "T1", "--delivery-note-ref", "x", "--head-ref", "nope-ref",
                                expect=2)
        self.assertIn("head_ref 解析不到提交", err)

    def test_observation_window(self):
        self.align("T1")
        self.start("T1")
        self.record("deliver", "--task", "T1", "--delivery-note-ref", "records/T.md", "--head-ref", "HEAD",
                    "--at", "2026-11-20T12:00:00Z")
        for at in ("2026-11-23T00:00:00Z", "2026-11-28T00:00:00Z"):
            self.record("defect", "--task", "T1", "--path", "加法", "--from", "post-delivery", "--q", "Q3",
                        "--fix", "commit:HEAD", "--regression", "app/tests/run_checks.py::add_basic", "--at", at)
        summary = self.show("T1")
        self.assertEqual(summary["post_delivery_rework"], {"in_observation": 1, "outside_observation": 1})
        self.assertEqual(summary["observation_end"], "2026-11-27T12:00:00Z")
        self.assertEqual(summary["state"], "delivered")

    def test_validate_reports_ledger_problems(self):
        self.align("T1")
        path = ledger.ledger_path(self.root)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"id": "ev-x", "type": "status", "task": "T1", "at": T0,
                                     "status": "delivered"}) + "\n")
        code, out, _ = self.cli("validate")
        self.assertEqual(code, 1)
        self.assertIn("交付用 deliver 事件记", out)

    def test_profile_loads(self):
        self.assertIn("app", load_profile(Path(self.root)).components)


if __name__ == "__main__":
    unittest.main()
