"""Normal use, kept for every round: the ten scenarios of the r6 closing review's "正常用法" table (01-10) and
the five the r7 check review added (11-15), and 16: an interface change marked not-applicable by hand (r10).

Each walks a task the way appendix B / C and the align skill describe (align, start, deliver, verify,
audit, status) and checks the states a correct tool reports. Scenario 9 is the one where a non-ISO time
must NOT pass; the rest must reach the listed states.
"""

import json
import shutil
from pathlib import Path

from support import CALC_BUGGY, CALC_FIXED, PY, base_profile, judge
from test_status import ADD_NEG, StatusTestCase

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pytest"
HEADER = "| # | 条目 | 组件 | 判法 |"
AUTH = "# 授权\n\n## 推送授权\n\n- 动作：推送\n- 对象：origin/main\n- 范围：本任务的提交\n- 失效：{expires}\n"
CALC = "app/tests/test_calc.py::test_calc"
REPLAY16 = '''import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
root = os.path.join(here, "..", "..")
api = open(os.path.join(root, "app", "api.py"), encoding="utf-8").read()
calc = open(os.path.join(root, "app", "calc.py"), encoding="utf-8").read()
if "def newer" not in api:
    name, rc = "api_fixture_import_rA", 1
elif "a - b" in calc:
    name, rc = "negative_fail_rA", 1
else:
    name, rc = "combo_pass_rA", 0
sys.stdout.write(open(os.path.join(here, "replay", name + ".txt"), encoding="utf-8").read())
sys.exit(rc)
'''


def alignment(task, rows, lines, *, header=HEADER, approved="2026-11-20T09:00:00Z", source=None, risk="reversible",
              items=()):
    source = source or f"records/approvals.md#{task}"
    return "\n".join([
        f"# 对齐单：负数加法　（任务号 {task}，难度 standard，风险 {risk}）", "",
        "## 主人页", "1. 我理解的需求：负数相加要对。", "2. 我的判断：能做，依据 `docs/CONSTRAINTS.md#只用标准库`。", "",
        "## 技术附页", f"- 验收表：{header}", *rows, "- 停手条件：测试连续失败两次就停手。", "",
        f"主人批准：同意（{approved}，{source}）",
        "────────── 批准线（线下只追加交付说明）──────────", "",
        f"# 交付：{task}", "1. 每条验收：", *[f"   - {line}" for line in lines], "2. 我替你做的决定：无", *items, ""])


class NormalUseTest(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.write_profile(commit=True)

    # ------------------------------------------------------------ helpers
    def approval_record(self, task, when, heading=None):
        approvals = self.root / "records/approvals.md"
        previous = approvals.read_text(encoding="utf-8") if approvals.exists() else "# 批准记录\n"
        approvals.write_text(previous + f"\n## {heading or task}\n\n- {task} {when} 决定：同意（主人在会话里同意了）\n",
                             encoding="utf-8")

    def two_layer(self, task, doc, *, record_at="2026-11-20T09:00:00Z", heading=None, components="app",
                  risk="reversible", deliver=True):
        self.write(f"records/{task}.md", doc)
        self.approval_record(task, record_at, heading)
        self.record("align", "--task", task, "--components", components, "--difficulty", "standard", "--risk", risk,
                    "--owner-minutes", "5", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", task, "--alignment-ref", f"records/{task}.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        if deliver:
            self.deliver(task)

    def deliver(self, task, at="2026-11-20T11:00:00Z"):
        self.record("deliver", "--task", task, "--delivery-note-ref", f"records/{task}.md#交付：{task}", "--head-ref",
                    "HEAD", "--at", at)

    def replay_judge(self, fixture, source=("source_test_calc.py.txt", "app/tests/test_calc.py")):
        replay = self.root / "app/tests/replay"
        replay.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURES / f"{fixture}.txt", replay / f"{fixture}.txt")
        self.write(source[1], (FIXTURES / source[0]).read_text(encoding="utf-8"))
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd=f"/bin/cat app/tests/replay/{fixture}.txt")
        self.write_profile(data, commit=True)

    def questions(self, component="app", quiz=None):
        args = ["status", "--json"] + (["--quiz", str(quiz)] if quiz else [])
        _, out, _ = self.cli(*args, expect=0)
        return {c["id"]: c for c in json.loads(out)["components"]}[component]["questions"]

    def assertLevels(self, expected, component="app"):
        questions = self.questions(component)
        for key, level in expected.items():
            self.assertEqual(questions[key]["level"], level, f"{component} {key}: {questions[key]['notes']}")

    # ------------------------------------------------------------ the ten scenarios
    def test_normal_01_routine_single_component(self):
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "routine", "--risk", "reversible",
                    "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "inline", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        # A routine delivery note is written in the conversation: point at that message (align skill §9).
        self.record("deliver", "--task", "T1", "--delivery-note-ref", "session:632a#message-40", "--head-ref", "HEAD",
                    "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|none")
        self.assertLevels({"Q1": "有", "Q2": "有", "Q3": "在用", "Q6": "在用"})

    def test_normal_02_two_components_three_judge_methods(self):
        self.write("tools/checks.py", "print('COLLECTED 1')\nprint('PASS tools/checks.py::export')\n\n\n"
                                      "def export():\n    pass\n")
        data = base_profile()
        data["components"][1]["judge"] = judge(cmd=f"{PY} tools/checks.py")
        self.write_profile(data, commit=True)
        self.write("records/review.md", "# 复审\n\n## T1\n\n没参与实现的会话复审过交互，通过。\n")
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", "| 2 | 交互 | app | 复审 |",
                               "| 3 | 导出 | tools | 机器：`tools/checks.py::export` |",
                               "| 4 | 手感 | tools | 人：只能现场试 |"],
                        [f"[app] 机器：负数加法 过，`{ADD_NEG}`", "[app] 复审：records/review.md#T1",
                         "[tools] 机器：导出 过，`tools/checks.py::export`", "[tools] 人：只能现场试用"], risk="costly",
                        items=("3. 已知缺口和没做的：无", "4. 要你做的人工测试：试一次导出手感", "5. 自主期找过你 0 次",
                               "6. 独立复审出处：records/review.md#T1", "7. 收尾：没留临时文件"))
        self.two_layer("T1", doc, components="app,tools", risk="costly")
        self.verify("--component", "app", expect=0)
        self.verify("--component", "tools", expect=0)
        self.assertLevels({"Q2": "在用", "Q3": "在用"}, "app")
        self.assertLevels({"Q2": "在用", "Q3": "在用"}, "tools")

    def test_normal_03_table_in_a_brief_and_another_section_edited(self):
        self.write("docs/BRIEF.md", f"# 简报\n\n## 验收表\n\n{HEADER}\n| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |\n\n"
                                    "## 背景\n\n负数加法出过错。\n")
        doc = alignment("T1", [], [f"机器：负数加法 过，`{ADD_NEG}`"], header="见 `docs/BRIEF.md#验收表`")
        self.two_layer("T1", doc)
        self.verify(expect=0)
        brief = self.root / "docs/BRIEF.md"
        brief.write_text(brief.read_text(encoding="utf-8").replace("负数加法出过错。", "负数加法出过两次错。"), encoding="utf-8")
        self.assertLevels({"Q2": "在用", "Q3": "在用"})

    def test_normal_04_revised_item_kept_first_line_supplement_at_minus_five(self):
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"], [f"机器：负数加法 过，`{ADD_NEG}`"])
        self.two_layer("T1", doc, deliver=False)
        path = self.root / "records/T1.md"
        path.write_text(path.read_text(encoding="utf-8").replace("| 1 | 负数加法 |", "| 1 | 负数加法（含零） |"),
                        encoding="utf-8")
        self.supplement("T1", "2026-11-20T05:20:00-05:00")  # 10:20Z: after the align, before the realign
        self.deliver("T1")
        self.verify(expect=0)
        self.assertLevels({"Q2": "在用", "Q3": "在用"})

    def test_normal_05_audit_written_the_next_day_inside_the_expiry(self):
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"], [f"机器：负数加法 过，`{ADD_NEG}`"])
        self.two_layer("T1", doc)
        self.write("docs/AUTH.md", AUTH.format(expires="2026-11-20"))
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--at", "2026-11-21T09:00:00Z",
                    "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权")
        self.assertEqual(self.record_json("show", "T1")["audit"], "checked")
        self.assertLevels({"Q6": "在用"})

    def test_normal_06_human_judgment_with_its_reason(self):
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", "| 2 | 手感 | app | 人：只能现场试 |"],
                        [f"机器：负数加法 过，`{ADD_NEG}`", "人：真机手感，机器判不了"])
        self.two_layer("T1", doc)
        self.verify(expect=0)
        self.assertLevels({"Q3": "在用"})
        _, text, _ = self.cli("status", expect=0)
        self.assertIn("真机手感，机器判不了", text)
        self.assertIn("真机手感，机器判不了", json.dumps(self.status_report()["app"]["human_judgments"], ensure_ascii=False))

    def test_normal_07_real_pytest_rA_and_v_with_a_parametrized_case(self):
        self.replay_judge("calc_rA")
        doc = alignment("T1", [f"| 1 | 加法 | app | 机器：`{CALC}[2-3]` |"], [f"机器：加法 过，`{CALC}[2-3]`"])
        self.two_layer("T1", doc)
        _, first, _ = self.verify("--json", expect=0)
        self.assertLevels({"Q3": "在用"})
        self.replay_judge("calc_v")
        _, second, _ = self.verify("--json", expect=0)
        self.assertLevels({"Q3": "在用"})
        self.assertEqual(sorted(json.loads(first)[0]["result"]["passed"]),
                         sorted(json.loads(second)[0]["result"]["passed"]))

    def test_normal_08_chinese_fields_and_a_spaced_time_with_fraction(self):
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"], [f"机器：负数加法 过，`{ADD_NEG}`"],
                        approved="2026-11-20 17:00:00.500+08:00")
        self.two_layer("T1", doc)
        self.write("docs/AUTH.md", AUTH.format(expires="2026-11-20 19:00:00.500+08:00"))  # 11:00:00.5Z
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权")
        self.assertLevels({"Q2": "在用", "Q6": "在用"})

    def test_normal_09_non_iso_time_is_not_accepted(self):
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"], [f"机器：负数加法 过，`{ADD_NEG}`"])
        self.two_layer("T1", doc)
        self.write("docs/AUTH.md", AUTH.format(expires="2026年11月20日19:00 UTC+08:00"))
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权")
        questions = self.questions()
        self.assertEqual(questions["Q6"]["level"], "有")
        report = self.status_report()["app"]
        self.assertIn("ISO 8601", json.dumps(report["findings"], ensure_ascii=False) + " ".join(questions["Q6"]["notes"]))

    def test_normal_10_bracketed_heading_and_escaped_pipe(self):
        self.replay_judge("calc_rA")
        doc = alignment("T1", [f"| 1 | 计算 | app | 机器：`{CALC}[left\\|right]` |"], [f"机器：计算 过，`{CALC}[left|right]`"],
                        source="records/approvals.md#T1 (初次)")
        self.two_layer("T1", doc, heading="T1 (初次)")
        self.verify(expect=0)
        self.assertLevels({"Q2": "在用", "Q3": "在用"})

    def test_normal_11_full_width_multi_value_authority(self):
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"], [f"机器：负数加法 过，`{ADD_NEG}`"])
        self.two_layer("T1", doc)
        self.write("docs/AUTH.md", "# 授权\n\n## 发布授权\n\n- 动作：推送，发布\n- 对象：refs/heads/dev；refs/heads/main\n"
                                   "- 范围：本任务的提交\n- 失效：任务结束\n")
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|发布|refs/heads/main|docs/AUTH.md#发布授权")
        self.assertEqual(self.record_json("show", "T1")["audit"], "checked")
        self.assertLevels({"Q6": "在用"})

    def test_normal_12_defect_the_day_after_delivery_then_audit(self):
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |"], [f"机器：负数加法 过，`{ADD_NEG}`"])
        self.two_layer("T1", doc)
        self.record("defect", "--task", "T1", "--path", "负数加法", "--from", "post-delivery", "--q", "Q4",
                    "--fix", "commit:HEAD", "--regression", ADD_NEG, "--at", "2026-11-21T09:00:00Z")
        self.write("docs/AUTH.md", AUTH.format(expires="任务结束"))
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--at", "2026-11-21T10:00:00Z",
                    "--checked", "app|推送|origin/main|docs/AUTH.md#推送授权")
        self.assertEqual(self.record_json("show", "T1")["audit"], "checked")
        self.assertLevels({"Q6": "在用"})

    def test_normal_13_brief_table_with_sibling_sections_appended(self):
        self.write("docs/BRIEF.md", f"# 简报\n\n## 验收\n\n{HEADER}\n| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |\n")
        doc = alignment("T1", [], [f"机器：负数加法 过，`{ADD_NEG}`"], header="见 `docs/BRIEF.md#验收`")
        self.two_layer("T1", doc)
        self.verify(expect=0)
        with (self.root / "docs/BRIEF.md").open("a", encoding="utf-8") as stream:
            stream.write("\n  ## 部署记录\n\n已部署到测试机。\n\n## 发布记录\n\nv1 已发布。\n")  # indented one first
        self.assertLevels({"Q2": "在用", "Q3": "在用"})

    def test_normal_14_routine_with_hitl_goes_two_layer(self):
        code, _, err = self.cli("record", "align", "--task", "R1", "--components", "app", "--difficulty", "routine",
                                "--risk", "reversible", "--owner-minutes", "1", "--outcome", "started",
                                "--hitl-plan", "试用=1")
        self.assertEqual(code, 2, err)
        self.assertIn("两层", err)
        doc = alignment("T1", [f"| 1 | 负数加法 | app | 机器：`{ADD_NEG}` |", "| 2 | 手感 | app | 人：要主人试用 |"],
                        [f"机器：负数加法 过，`{ADD_NEG}`", "人：主人试用过，手感对"])
        self.write("records/T1.md", doc)
        self.approval_record("T1", "2026-11-20T09:00:00Z")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk", "reversible",
                    "--owner-minutes", "5", "--outcome", "started", "--hitl-plan", "试用=1", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        self.record("contact", "--task", "T1", "--components", "app", "--cause", "planned-hitl", "--q", "Q3",
                    "--summary", "主人试用", "--evidence-ref", "session:632a#message-50", "--answer-source", "主人",
                    "--owner-minutes", "3", "--hitl-item", "试用", "--at", "2026-11-20T10:40:00Z")
        self.deliver("T1")
        self.verify(expect=0)
        self.record("audit", "--task", "T1", "--auditor", "复审员", "--checked", "app|none")
        self.assertLevels({"Q2": "在用", "Q3": "在用", "Q6": "在用"})

    def test_normal_15_real_pytest_parametrized_with_a_skip(self):
        case = "app/tests/test_skip.py::test_double[1]"
        for fixture in ("skip_q_rA", "skip_v"):
            with self.subTest(fixture):
                self.replay_judge(fixture, source=("source_test_skip.py.txt", "app/tests/test_skip.py"))
                if fixture == "skip_q_rA":
                    doc = alignment("T1", [f"| 1 | 加倍 | app | 机器：`{case}` |"], [f"机器：加倍 过，`{case}`"])
                    self.two_layer("T1", doc)
                _, out, _ = self.verify("--json", expect=0)
                result = json.loads(out)[0]["result"]
                self.assertEqual(sorted(result["passed"]), [case, case.replace("[1]", "[2]")])
                self.assertEqual(result["skipped_count"], 1)
                self.assertLevels({"Q3": "在用"})

    def test_normal_16_interface_change_marked_not_applicable_by_hand(self):
        # The interface really changed: the tool leaves it pending with the way forward, the owner marks it
        # by hand (evidence and by), the sample moves on, and the other sample being blocked proves Q4.
        replay = self.root / "app/tests/replay"
        replay.mkdir(parents=True)
        for name in ("api_fixture_import_rA", "negative_fail_rA", "combo_pass_rA"):
            shutil.copyfile(FIXTURES / f"{name}.txt", replay / f"{name}.txt")
        self.write("app/tests/replay.py", REPLAY16)
        self.write("app/tests/test_calc.py", (FIXTURES / "source_test_calc.py.txt").read_text(encoding="utf-8"))
        self.write("app/tests/test_api_fixture.py",
                   (FIXTURES / "source_test_api_fixture.py.txt").read_text(encoding="utf-8"))
        data = base_profile()
        data["components"][0]["judge"] = judge(cmd=f"{PY} app/tests/replay.py")
        self.write_profile(data)
        self.write("app/calc.py", CALC_BUGGY)
        self.write("app/api.py", "def old_name(x):\n    return x + 1\n")
        self.commit("before both fixes")
        self.write("app/calc.py", CALC_FIXED)
        fix_old = self.commit("fix negative addition")
        self.write("app/api.py", "def newer(x):\n    return x + 1\n")
        fix_new = self.commit("new interface")
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk", "reversible",
                    "--owner-minutes", "5", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:05:00Z")
        older = self.record_json("defect", "--task", "T1", "--path", "负数加法", "--from", "review", "--q", "Q4",
                                 "--fix", f"commit:{fix_old}", "--regression", "app/tests/test_calc.py::test_negative",
                                 "--at", "2026-11-20T11:00:00Z")
        newer = self.record_json("defect", "--task", "T1", "--path", "新接口", "--from", "review", "--q", "Q4",
                                 "--fix", f"commit:{fix_new}", "--regression", "app/tests/test_api_fixture.py::test_api_newer",
                                 "--at", "2026-11-20T12:00:00Z")
        self.verify(expect=0)

        def inject(defect, *extra):
            _, out, _ = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json", *extra)
            return json.loads(out)
        receipt = inject(newer)
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        self.assertIn("--not-applicable", " ".join(p["how"] for p in receipt["pending"]))
        notes = self.base / "interface.md"
        notes.write_text("# 依据\n\n## 接口\n\n`app.api.newer` 是这次新加的接口，修复前的产品里没有。\n", encoding="utf-8")
        marked = inject(newer, "--not-applicable", "接口签名变了", "--evidence", f"{notes}#接口", "--by", "主人")
        self.assertEqual((marked["outcome"], marked["na_kind"]), ("not-applicable", "manual"))
        self.assertEqual(inject(older)["outcome"], "blocked")
        self.assertLevels({"Q4": "在用"})  # r14: no 被证实 level; the injection shows in its own section
        self.assertEqual(self.injection(), {older["id"]: "blocked", newer["id"]: "not-applicable:manual"})
