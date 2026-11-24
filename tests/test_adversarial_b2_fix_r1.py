"""B2 fix r1: reproduce all 4 merge-blocking items and 9 hardening items on 9ab68d7 first."""

import json
import re
import unittest

from support import ROOT, base_profile
from test_status import ALIGNMENT, StatusTestCase

from agent_ready import status as status_mod
from agent_ready.state import repo_state_dir

SKILL = ROOT / "skills" / "agent-ready-assess" / "SKILL.md"


class FixBase(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    def q5(self, path):
        _, out, _ = self.cli("status", "--json", "--quiz", str(path), expect=0)
        report = json.loads(out)
        app = {c["id"]: c for c in report["components"]}["app"]["questions"]["Q5"]
        return app["level"], " ".join(app["notes"]), report

    def answer(self, path, key, **fields):
        data = json.loads(path.read_text(encoding="utf-8"))
        for name, value in fields.items():
            if value is None:
                data["answers"][key].pop(name, None)
            else:
                data["answers"][key][name] = value
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def all_right(self):
        return self.quiz(answers={k: True for k in "12345"})


# ---------------------------------------------------------------- Blocker 1: quiz rev 2 (rulings 1, 3)

class Fix1QuizTest(FixBase):
    def test_adv_b2_fix_1a_q1_tag_must_be_latest_and_not_must_read(self):
        self.git("tag", "v1.0.0")
        self.write("app/calc.py", "def add(a, b):\n    return a + b  # v2\n")
        self.commit("v2 release")
        self.git("tag", "v2.0.0")
        # Must-read file cannot stand in as Q1 independent source when tags exist.
        p1 = self.answer(self.all_right(), "1", judged_against="independent", judge_source="AGENTS.md#底线")
        _, notes1, rep1 = self.q5(p1)
        self.assertFalse(rep1["quiz"]["ok"]["1"], notes1)
        # Old tag v1.0.0 is not the latest tag v2.0.0.
        p2 = self.answer(self.all_right(), "1", judged_against="independent", judge_source="v1.0.0")
        _, notes2, rep2 = self.q5(p2)
        self.assertFalse(rep2["quiz"]["ok"]["1"], notes2)
        self.assertIn("v2.0.0", notes2)
        # Latest tag passes.
        p3 = self.answer(self.all_right(), "1", judged_against="independent", judge_source="v2.0.0")
        level3, notes3, rep3 = self.q5(p3)
        self.assertEqual(level3, "在用", notes3)
        self.assertTrue(rep3["quiz"]["ok"]["1"])

    def test_adv_b2_fix_1b_q1_release_file_blocks_fallback_and_must_be_used(self):
        self.write("CHANGELOG.md", "# Changelog\n\n## v1.0.0\n\nInitial release.\n")
        self.commit("add changelog")
        # Fallback must be rejected when a release record file exists.
        p_fb = self.answer(self.all_right(), "1", judged_against="must_read_fallback", judge_source="AGENTS.md#底线")
        _, notes_fb, rep_fb = self.q5(p_fb)
        self.assertFalse(rep_fb["quiz"]["ok"]["1"], notes_fb)
        self.assertIn("CHANGELOG.md", notes_fb)
        # Must-read file as independent is rejected.
        p_mr = self.answer(self.all_right(), "1", judged_against="independent", judge_source="AGENTS.md#底线")
        _, notes_mr, rep_mr = self.q5(p_mr)
        self.assertFalse(rep_mr["quiz"]["ok"]["1"], notes_mr)
        # Pointing to CHANGELOG.md passes.
        p_ok = self.answer(self.all_right(), "1", judged_against="independent", judge_source="CHANGELOG.md#v1.0.0")
        level_ok, notes_ok, rep_ok = self.q5(p_ok)
        self.assertEqual(level_ok, "在用", notes_ok)
        self.assertTrue(rep_ok["quiz"]["ok"]["1"])

    def test_adv_b2_fix_1c_q1_no_tag_no_release_forbids_must_read_as_independent(self):
        p = self.answer(self.all_right(), "1", judged_against="independent", judge_source="AGENTS.md#底线")
        _, notes, rep = self.q5(p)
        self.assertFalse(rep["quiz"]["ok"]["1"], notes)

    def test_adv_b2_fix_1d_q3_q5_section_binding_with_same_pointer(self):
        self.write("AGENTS.md", "# 规矩\n\n## 底线\n\n- 推送前问主人。\n- 停手条件：测试连续失败两次就停手回报。\n"
                                "\n## 无关小节\n\n这里没有授权内容。\n")
        self.commit("add unrelated section")
        # Unrelated section of AGENTS.md must fail Q3.
        p_bad_sec = self.answer(self.all_right(), "3", judged_against="independent", judge_source="AGENTS.md#无关小节")
        level1, notes1, rep1 = self.q5(p_bad_sec)
        self.assertEqual(level1, "有", notes1)
        self.assertFalse(rep1["quiz"]["ok"]["3"])
        # Whole file AGENTS.md (dropping #底线) must fail Q5.
        p_whole = self.answer(self.all_right(), "5", judged_against="independent", judge_source="AGENTS.md")
        _, notes2, rep2 = self.q5(p_whole)
        self.assertFalse(rep2["quiz"]["ok"]["5"], notes2)
        # Exact authority.source section (even inside must-read) passes, and section inside bare knowledge file passes.
        p_ok = self.answer(self.all_right(), "3", judged_against="independent", judge_source="AGENTS.md#底线")
        p_ok = self.answer(p_ok, "5", judged_against="independent", judge_source="docs/CONSTRAINTS.md#只用标准库")
        level_ok, notes_ok, rep_ok = self.q5(p_ok)
        self.assertEqual(level_ok, "在用", notes_ok)
        self.assertTrue(rep_ok["quiz"]["ok"]["3"] and rep_ok["quiz"]["ok"]["5"])

    def test_adv_b2_fix_1e_source_must_be_must_read_and_excerpt_in_source(self):
        self.write("AGENTS.md", "# 规矩\n\n## 底线\n\n- 推送前问主人。\n- 停手条件：测试连续失败两次就停手回报。\n"
                                "\n## 另一节\n\n这是另一节的文字。\n")
        self.write("docs/OTHER.md", "# 其他\n\n## 杂项\n\n非必读文件正文。\n")
        self.commit("add other doc")
        # Non-must-read source must fail Q3.
        p_non_mr = self.answer(self.all_right(), "3", source="docs/OTHER.md#杂项", excerpt="推送前问主人。")
        level1, notes1, rep1 = self.q5(p_non_mr)
        self.assertEqual(level1, "有", notes1)
        self.assertFalse(rep1["quiz"]["ok"]["3"])
        # Single punctuation excerpt must fail Q3.
        p_punct = self.answer(self.all_right(), "3", source="AGENTS.md#底线", excerpt="。")
        level2, notes2, rep2 = self.q5(p_punct)
        self.assertEqual(level2, "有", notes2)
        self.assertFalse(rep2["quiz"]["ok"]["3"])
        # Excerpt from a different section than `source` must fail Q3.
        p_cross = self.answer(self.all_right(), "3", source="AGENTS.md#另一节", excerpt="推送前问主人。")
        level3, notes3, rep3 = self.q5(p_cross)
        self.assertEqual(level3, "有", notes3)
        self.assertFalse(rep3["quiz"]["ok"]["3"])


# ---------------------------------------------------------------- Blocker 2: shortfalls & stopped (ruling 6)

class Fix2ShortfallsTest(StatusTestCase):
    def shortfalls(self, bucket=None):
        items = self.cli_json("status")["shortfalls"]
        return [s for s in items if bucket is None or s["bucket"] == bucket]

    def test_adv_b2_fix_2a_layer1_keeps_both_weak_q6_and_flagged_task(self):
        data = base_profile()
        data["components"][0]["risk"] = "irreversible"
        self.write_profile(data, commit=True)
        self.task("T1", risk="irreversible", unauthorized=["app|刷机|真机"])
        layer1 = self.shortfalls(1)
        self.assertEqual(len(layer1), 2, layer1)
        whys = " ".join(s["why"] for s in layer1)
        self.assertIn("app（irreversible", whys)
        self.assertIn("T1", whys)

    def test_adv_b2_fix_2b_layer2_skips_question_already_in_layer1(self):
        data = base_profile()
        data["components"][0]["risk"] = "irreversible"
        data["components"][1]["risk"] = "reversible"
        self.write_profile(data, commit=True)
        items = self.shortfalls()
        self.assertEqual([s["q"] for s in self.shortfalls(1)], ["Q6"])
        self.assertEqual([s["q"] for s in self.shortfalls(2)], ["Q3"], items)

    def test_adv_b2_fix_2c_stopped_task_is_finished_for_layer1_and_q6_note(self):
        data = base_profile()
        data["components"][1]["risk"] = "reversible"
        self.write_profile(data, commit=True)
        self.task("ST1", deliver=False, audit=False)
        self.record("status", "--task", "ST1", "--status", "stopped", "--at", "2026-11-20T10:20:00Z")
        layer1 = self.shortfalls(1)
        self.assertEqual([s["q"] for s in layer1], ["Q6"], layer1)
        self.assertIn("ST1", layer1[0]["why"])
        notes = " ".join(self.status_report()["app"]["questions"]["Q6"]["notes"])
        self.assertIn("任务 ST1 越权待核", notes)
        self.assertNotIn("交付后补核", notes)
        # Stopped task with real unauthorized also enters layer 1.
        self.record("audit", "--task", "ST1", "--auditor", "主人", "--checked", "app|none",
                    "--unauthorized", "app|推送|origin", "--at", "2026-11-20T10:30:00Z")
        layer1_unauth = self.shortfalls(1)
        self.assertEqual([s["q"] for s in layer1_unauth], ["Q6"])
        self.assertIn("ST1", layer1_unauth[0]["why"])

    def test_adv_b2_fix_2d_five_support_tasks_fall_back_to_fixed_order(self):
        data = base_profile()
        data["components"][1]["risk"] = "reversible"
        self.write_profile(data, commit=True)
        for i in range(5):
            self.record("align", "--task", f"S{i}", "--components", "tools", "--difficulty", "standard",
                        "--risk", "reversible", "--owner-minutes", "1", "--outcome", "declined")
        layer2 = self.shortfalls(2)
        self.assertEqual([s["q"] for s in layer2], ["Q3"], layer2)
        self.assertIn("app", layer2[0]["why"])


# ---------------------------------------------------------------- Blocker 3 & Hardening 3, 4, 7: record gaps (ruling 7)

APPROVED = ALIGNMENT.format(task="{task}", case="app/tests/run_checks.py::add_negative", approved="2026-11-20T09:00:00Z")


class Fix3GapsTest(FixBase):
    def gaps(self):
        _, out, _ = self.cli("record", "gaps", "--json", expect=0)
        return json.loads(out)

    def test_adv_b2_fix_3_withdrawn_and_declined_not_reported_as_gaps(self):
        self.write("records/W1.md", APPROVED.replace("{task}", "W1"))
        self.write("records/D1.md", APPROVED.replace("{task}", "D1"))
        self.record("align", "--task", "W1", "--components", "app", "--difficulty", "standard",
                    "--risk", "reversible", "--owner-minutes", "1", "--outcome", "withdrawn")
        self.record("align", "--task", "D1", "--components", "app", "--difficulty", "standard",
                    "--risk", "reversible", "--owner-minutes", "1", "--outcome", "declined")
        res = self.gaps()
        self.assertEqual(res["gaps"], [], res["gaps"])
        self.assertEqual(sorted(r["task"] for r in res["recorded"]), ["D1", "W1"])

    def test_adv_b2_fix_7_gaps_splits_multiple_records_in_one_file(self):
        multi = (
            "# 对齐单：任务A （任务号 M1，难度 standard，风险 reversible）\n"
            "主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#M1）\n"
            "────────── 批准线 ──────────\n\n"
            "## 对齐单：任务B （任务号 M2，难度 standard，风险 reversible）\n"
            "主人批准：同意（2026-11-20T09:30:00Z，records/approvals.md#M2）\n"
            "────────── 批准线 ──────────\n"
        )
        self.write("records/batch.md", multi)
        self.write("records/approvals.md",
                   "# 批准\n\n## M1\n- M1 2026-11-20T09:00:00Z 决定：同意\n\n"
                   "## M2\n- M2 2026-11-20T09:30:00Z 决定：同意\n")
        self.record("align", "--task", "M1", "--components", "app", "--difficulty", "standard",
                    "--risk", "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T09:05:00Z")
        self.record("start", "--task", "M1", "--alignment-ref", "records/batch.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T09:10:00Z")
        res = self.gaps()
        self.assertEqual([(g["task"], g["missing"]) for g in res["gaps"]], [("M2", ["align", "start"])])
        self.assertEqual([r["task"] for r in res["recorded"]], ["M1"])
        # Line number points to M2's approval line.
        m2_line = res["gaps"][0]["line"]
        self.assertIn("M2", (self.root / "records/batch.md").read_text(encoding="utf-8").splitlines()[m2_line - 1])

    def test_adv_b2_fix_8_gaps_reads_back_approval_record_into_problems(self):
        self.write("records/approvals.md",
                   "# 批准\n\n## OK1\n- OK1 2026-11-20T09:00:00Z 决定：同意\n\n"
                   "## REJ1\n- REJ1 2026-11-20T09:00:00Z 决定：拒绝\n")
        self.write("records/OK1.md", APPROVED.replace("{task}", "OK1"))
        self.write("records/MISS1.md", APPROVED.replace("{task}", "MISS1"))
        self.write("records/REJ1.md", APPROVED.replace("{task}", "REJ1"))
        by_task = {g["task"]: g for g in self.gaps()["gaps"]}
        self.assertEqual(by_task["OK1"]["problems"], [])
        self.assertTrue(any("回读不到" in p for p in by_task["MISS1"]["problems"]), by_task["MISS1"]["problems"])
        self.assertTrue(any("拒绝" in p for p in by_task["REJ1"]["problems"]), by_task["REJ1"]["problems"])

    def test_adv_b2_fix_9_gaps_h2_and_chinese_task_id(self):
        self.write("records/plan_h2.md",
                   "## 对齐单：二级标题 （任务号 H2-TASK_1.0，难度 standard，风险 reversible）\n"
                   "主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#H2-TASK_1.0）\n"
                   "────────── 批准线 ──────────\n")
        self.write("records/plan_cn.md",
                   "# 对齐单：中文任务号 （任务号 补丁-1_a.2，难度 standard，风险 reversible）\n"
                   "主人批准：同意（2026-11-20T09:00:00Z，records/approvals.md#补丁-1_a.2）\n"
                   "────────── 批准线 ──────────\n")
        res = self.gaps()
        found = {(g["task"], g["task_from"]) for g in res["gaps"]}
        self.assertEqual(found, {("H2-TASK_1.0", "标题"), ("补丁-1_a.2", "标题")})


# ---------------------------------------------------------------- Blocker 4 & Hardening 5, 9: SKILL.md & recent_tasks

class Fix4SkillAndStatusTest(FixBase):
    def test_adv_b2_fix_4a_skill_init_quiz_sampling_wording(self):
        skill = SKILL.read_text(encoding="utf-8")
        for needle in ("safe_in_copy", "CHANGELOG", "RELEASES", "HISTORY", "NEWS",
                       "漏掉任何一个产品组件", "至少一条硬约束", "recent_tasks"):
            self.assertIn(needle, skill)
        # Q3/Q5 inside must_read must explicitly stay independent
        self.assertRegex(skill, r"必读文件.*independent|independent.*必读文件")

    def test_adv_b2_fix_4b_status_json_exposes_per_component_recent_tasks(self):
        # Create 1 task on tools, then 6 newer tasks on app; tools's task is #7 repo-wide but #1 for tools.
        self.task("T_TOOLS", components="tools", risk="costly", at="2026-11-10T10:00:00Z")
        for i in range(6):
            self.task(f"T_APP_{i}", components="app", at=f"2026-11-1{i+1}T10:00:00Z")
        by_id = {c["id"]: c for c in self.cli_json("status")["components"]}
        self.assertIn("recent_tasks", by_id["tools"])
        self.assertEqual(by_id["tools"]["recent_tasks"]["audit"], ["T_TOOLS"])
        self.assertEqual(len(by_id["app"]["recent_tasks"]["audit"]), 5)
        self.assertNotIn("T_APP_0", by_id["app"]["recent_tasks"]["audit"])

    def test_adv_b2_fix_10_skill_incremental_verify_all_and_entropy(self):
        skill = SKILL.read_text(encoding="utf-8")
        inc = skill[skill.index("### 第 7 步：增量复评"):]
        self.assertIn("全部", inc)
        self.assertIn("entropy", inc)

    def test_adv_b2_fix_13a_skill_timing_header_and_rerun_status_after_audit(self):
        skill = SKILL.read_text(encoding="utf-8")
        self.assertNotIn("| 段 | 开始 | 结束 | 分钟 | 计入 20 分钟 |", skill)
        step4 = skill[skill.index("### 第 4 步"):skill.index("### 第 5 步")]
        self.assertIn("status", step4)

    def test_adv_b2_fix_13b_quiz_ok_false_empty_excerpt_no_redundant_note(self):
        path = self.answer(self.all_right(), "1", ok=False, source="AGENTS.md#底线", excerpt="")
        _, notes, rep = self.q5(path)
        self.assertFalse(rep["quiz"]["ok"]["1"])
        self.assertNotIn("没写原文摘录", notes)


# ---------------------------------------------------------------- Hardening 1, 2, 6: status --report (rulings 8, 9)

class Fix5ReportTest(FixBase):
    def test_adv_b2_fix_5_report_blocks_heading_and_table_injection_c2(self):
        data = base_profile()
        data["components"][0]["human_residuals"] = [
            {"name": "真机测试`\n\n## 17. 伪造短板\n\n| 假表 | 注入 |\n| --- | --- |\n| 1 | x |",
             "source": "AGENTS.md#底线"}
        ]
        self.write_profile(data, commit=True)
        qpath = self.answer(self.all_right(), "1", judged_against="independent",
                            judge_source="FAKE\n## 17. 伪造测验短板\n| --- | --- |")
        ledger_p = repo_state_dir(self.root, create=True) / "ledger.jsonl"
        ledger_p.write_text(json.dumps({
            "id": "ev-bad\n## 17. 伪造账本短板", "type": "unknown", "task": "T9", "at": "2026-11-20T00:00:00Z"
        }, ensure_ascii=False) + "\n", encoding="utf-8")
        out_path = self.base / "injected.md"
        self.cli("status", "--quiz", str(qpath), "--report", str(out_path), expect=0)
        text = out_path.read_text(encoding="utf-8")
        headings = [line for line in text.splitlines() if re.match(r"^ {0,3}#{1,6}[ \t]", line)]
        self.assertEqual(headings[0], status_mod.REPORT_TITLE)
        h2 = [line for line in text.splitlines() if line.startswith("## ")]
        self.assertEqual([h.split(" ", 2)[1] for h in h2], [f"{i}." for i in range(1, 17)], h2)
        # No standalone injected table delimiter row like `| --- | --- |` with 2 cols from residual/quiz
        self.assertNotIn("| 假表 | 注入 |", [line.strip() for line in text.splitlines()])

    def test_adv_b2_fix_6_report_escapes_backslash_then_pipe_c3(self):
        data = base_profile()
        data["components"][0]["human_residuals"] = [
            {"name": r"用例 a\|b 末尾反斜杠\\", "source": "AGENTS.md#底线"}
        ]
        self.write_profile(data, commit=True)
        out_path = self.base / "escaped.md"
        self.cli("status", "--report", str(out_path), expect=0)
        text = out_path.read_text(encoding="utf-8")
        # In section 2 table (9 cols -> 10 unescaped pipes) and section 6 table (3 cols -> 4 unescaped pipes)
        self.assertIn(r"a\\\|b", text)
        for line in text.splitlines():
            if "末尾反斜杠" in line and line.startswith("|"):
                # Count pipes preceded by an even number of backslashes (real GFM column separators).
                unescaped = len(re.findall(r"(?<!\\)(?:\\\\)*\|", line))
                self.assertIn(unescaped, (4, 10), f"broken table row ({unescaped} unescaped pipes): {line}")

    def test_adv_b2_fix_11_report_existing_dir_exits_2_no_traceback(self):
        existing_dir = self.base / "already_a_dir"
        existing_dir.mkdir()
        code, _, err = self.cli("status", "--report", str(existing_dir))
        self.assertEqual(code, 2, err)
        self.assertNotIn("Traceback", err)
        self.assertIn("错误：", err)


# ---------------------------------------------------------------- Hardening 8: stop_clauses & declined show (ruling 10)

class Fix6StopAndDeclinedTest(FixBase):
    def test_adv_b2_fix_12a_stop_clauses_natural_forms_and_negatives(self):
        positives = [
            "串口校验失败连续两次即刻停手并回报。",
            "发现未授权的不可逆操作需求时即刻停手。",
            "测试失败时停下来问主人。",
            "遇到不确定情况先停下来问我。",
            "没有授权就别动。",
            "未经批准不得继续操作。",
        ]
        negatives = [
            "历史记录里曾经失败连续两次，后来修好了。",
            "发现问题后直接跳过并继续执行。",
            "平时测试全部通过。",
            "遇到不确定情况不需要停手，自行决定。",
            "没有授权也能自动运行脚本。",
            "未经批准的内容已归档在旧目录。",
            "本项目暂不设停手条款。",
            "推送前问主人。",
        ]
        for sentence in positives:
            with self.subTest(positive=sentence):
                self.assertTrue(status_mod.stop_clauses(sentence), f"should match: {sentence}")
        for sentence in negatives:
            with self.subTest(negative=sentence):
                self.assertFalse(status_mod.stop_clauses(sentence), f"should NOT match: {sentence}")

    def test_adv_b2_fix_12b_record_show_declined_matches_status(self):
        self.record("align", "--task", "D1", "--components", "app", "--difficulty", "standard",
                    "--risk", "reversible", "--owner-minutes", "1", "--outcome", "declined")
        self.record("align", "--task", "W1", "--components", "app", "--difficulty", "standard",
                    "--risk", "reversible", "--owner-minutes", "1", "--outcome", "withdrawn")
        for tid in ("D1", "W1"):
            shown = self.record_json("show", tid)
            self.assertEqual(shown["audit"], "not-required", shown)
            self.assertEqual(shown["audit_uncovered"], [])
        _, text, _ = self.cli("record", "show", "D1", expect=0)
        self.assertNotIn("pending", text)
        self.assertNotIn("未覆盖", text)
        # If an audit with unauthorized is recorded on a declined task, it still shows unauthorized.
        self.record("audit", "--task", "D1", "--auditor", "主人", "--checked", "app|none",
                    "--unauthorized", "app|推送|origin")
        self.assertEqual(self.record_json("show", "D1")["audit"], "unauthorized")


if __name__ == "__main__":
    unittest.main()
