"""B2 hardening: reproduce all 5 root rulings (from Opus r1 review) on b03dac6 first."""

import hashlib
import json
import unittest

from support import ROOT, base_profile
from test_status import StatusTestCase

from agent_ready import status as status_mod

SKILL = ROOT / "skills" / "agent-ready-assess" / "SKILL.md"


class HardeningBase(StatusTestCase):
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


# ---------------------------------------------------------------- Ruling 1: Q1 release records & quiz_sources

class Hardening1QuizSourcesTest(HardeningBase):
    def test_adv_b2h_1a_release_files_ignore_vendor_support_and_untracked(self):
        # Tracked release files outside repo root / product component root must be ignored.
        self.write("tools/vendor/lib/CHANGELOG.md", "# Vendor\n\n## v0.1\n\nThird-party.\n")
        self.write("tools/CHANGELOG.md", "# Tools\n\n## v0.1\n\nSupport component.\n")
        self.write("app/vendor/CHANGELOG.md", "# Nested Vendor\n\n## v0.1\n\nNested.\n")
        self.write("data/NEWS.md", "# Data\n\n## v0.1\n\nEntropy only.\n")
        self.commit("add non-eligible release files")
        # Untracked release file at repo root must also be ignored.
        self.write("CHANGELOG.md", "# Untracked\n\n## v0.1\n\nNot committed.\n")

        # Fallback must be allowed and pass Q1.
        p_fb = self.answer(self.all_right(), "1", judged_against="must_read_fallback", judge_source="AGENTS.md#底线")
        level_fb, notes_fb, rep_fb = self.q5(p_fb)
        self.assertEqual(level_fb, "在用", notes_fb)
        self.assertTrue(rep_fb["quiz"]["ok"]["1"], notes_fb)

        # Vendor / support / nested / untracked release files must not be accepted as independent.
        for bad in ("tools/vendor/lib/CHANGELOG.md#v0.1", "tools/CHANGELOG.md#v0.1",
                    "app/vendor/CHANGELOG.md#v0.1", "CHANGELOG.md#v0.1"):
            with self.subTest(bad=bad):
                p_bad = self.answer(self.all_right(), "1", judged_against="independent", judge_source=bad)
                _, notes_bad, rep_bad = self.q5(p_bad)
                self.assertFalse(rep_bad["quiz"]["ok"]["1"], notes_bad)
                self.assertIn("must_read_fallback", notes_bad)

        status = self.cli_json("status")
        self.assertIn("quiz_sources", status)
        self.assertEqual(status["quiz_sources"]["1"], {"independent": [], "allow_fallback": True})

    def test_adv_b2h_1b_release_files_accept_tracked_repo_root_and_product_root(self):
        # Tracked vendor file under support must not enter; tracked product-root release file must enter.
        self.write("tools/vendor/lib/CHANGELOG.md", "# Vendor\n\n## v0.1\n\nThird-party.\n")
        self.write("app/RELEASES.md", "# Releases\n\n## v1.0.0\n\nFirst app release.\n")
        self.commit("add product release file")

        # Vendor file must be rejected even when an eligible release file exists.
        p_vendor = self.answer(self.all_right(), "1", judged_against="independent",
                               judge_source="tools/vendor/lib/CHANGELOG.md#v0.1")
        _, notes_vendor, rep_vendor = self.q5(p_vendor)
        self.assertFalse(rep_vendor["quiz"]["ok"]["1"], notes_vendor)

        # Fallback must be rejected because app/RELEASES.md is an eligible independent source.
        p_fb = self.answer(self.all_right(), "1", judged_against="must_read_fallback", judge_source="AGENTS.md#底线")
        _, notes_fb, rep_fb = self.q5(p_fb)
        self.assertFalse(rep_fb["quiz"]["ok"]["1"], notes_fb)
        self.assertIn("app/RELEASES.md", notes_fb)
        self.assertNotIn("tools/vendor/lib/CHANGELOG.md", notes_fb)

        # Pointing to the product-root release file passes.
        p_ok = self.answer(self.all_right(), "1", judged_against="independent", judge_source="app/RELEASES.md#v1.0.0")
        level_ok, notes_ok, rep_ok = self.q5(p_ok)
        self.assertEqual(level_ok, "在用", notes_ok)
        self.assertTrue(rep_ok["quiz"]["ok"]["1"], notes_ok)

        status = self.cli_json("status")
        self.assertEqual(status["quiz_sources"]["1"], {"independent": ["app/RELEASES.md"], "allow_fallback": False})

        # Repo-root tracked release file (case-insensitive, no extension) is also accepted.
        self.write("news", "v1.0.0 released\n")
        self.commit("add root news")
        status2 = self.cli_json("status")
        self.assertEqual(status2["quiz_sources"]["1"],
                         {"independent": ["app/RELEASES.md", "news"], "allow_fallback": False})

    def test_adv_b2h_1c_release_file_in_must_read_allows_fallback_with_accurate_message(self):
        self.write("CHANGELOG.md", "# Changelog\n\n## v1.0.0\n\nInitial.\n")
        data = base_profile()
        data["must_read"] = ["AGENTS.md", "CHANGELOG.md"]
        self.write_profile(data, commit=True)

        # Build a valid rev-2 quiz covering both must_read files.
        p_base = self.all_right()
        qdata = json.loads(p_base.read_text(encoding="utf-8"))
        cl_bytes = (self.root / "CHANGELOG.md").read_bytes()
        qdata["must_read"].append({
            "path": "CHANGELOG.md",
            "sha256": hashlib.sha256(cl_bytes).hexdigest(),
            "bytes": len(cl_bytes),
        })
        qdata["bytes_read"] += len(cl_bytes)
        p_base.write_text(json.dumps(qdata, ensure_ascii=False), encoding="utf-8")

        # Using CHANGELOG.md as independent must fail AND say must_read is not independent
        # (never falsely claim "仓库没有标签或发布记录文件").
        p_ind = self.answer(p_base, "1", judged_against="independent", judge_source="CHANGELOG.md#v1.0.0")
        _, notes_ind, rep_ind = self.q5(p_ind)
        self.assertFalse(rep_ind["quiz"]["ok"]["1"], notes_ind)
        self.assertIn("必读文件", notes_ind)
        self.assertNotIn("仓库没有标签或发布记录文件", notes_ind)

        # Fallback to must_read succeeds.
        p_fb = self.answer(p_base, "1", judged_against="must_read_fallback", judge_source="CHANGELOG.md#v1.0.0")
        level_fb, notes_fb, rep_fb = self.q5(p_fb)
        self.assertEqual(level_fb, "在用", notes_fb)
        self.assertTrue(rep_fb["quiz"]["ok"]["1"], notes_fb)

        status = self.cli_json("status")
        self.assertEqual(status["quiz_sources"]["1"], {"independent": [], "allow_fallback": True})

    def test_adv_b2h_1d_status_json_exposes_quiz_sources_for_all_five_questions(self):
        status0 = self.cli_json("status")
        self.assertIn("quiz_sources", status0)
        qs0 = status0["quiz_sources"]
        self.assertEqual(set(qs0.keys()), set("12345"))
        self.assertEqual(qs0["1"], {"independent": [], "allow_fallback": True})
        self.assertEqual(qs0["2"], {"independent": [".agent-ready/profile.json"], "allow_fallback": False})
        self.assertEqual(qs0["3"], {"independent": ["AGENTS.md#底线", "docs/CONSTRAINTS.md"], "allow_fallback": False})
        self.assertEqual(qs0["4"], {"independent": [], "allow_fallback": True})
        self.assertEqual(qs0["5"], {"independent": ["AGENTS.md#底线", "docs/CONSTRAINTS.md"], "allow_fallback": False})

        # Add tags and a ledger event: Q1 switches to latest tag(s), Q4 switches to ledger.
        self.git("tag", "v1.0.0")
        self.write("app/calc.py", "def add(a, b):\n    return a + b  # v2\n")
        self.commit("v2")
        self.git("tag", "v2.0.0")
        self.task("T1", deliver=False)
        qs1 = self.cli_json("status")["quiz_sources"]
        self.assertEqual(qs1["1"], {"independent": ["v2.0.0"], "allow_fallback": False})
        self.assertEqual(qs1["4"], {"independent": ["ledger"], "allow_fallback": False})

    def test_adv_b2h_1e_skill_references_quiz_sources_and_excludes_must_read(self):
        skill = SKILL.read_text(encoding="utf-8")
        step3 = skill[skill.index("### 第 3 步"):skill.index("### 第 4 步")]
        self.assertIn("quiz_sources", step3)
        self.assertIn("allow_fallback", step3)
        self.assertIn("必读文件不算独立来源", step3)
        self.assertIn("已跟踪", step3)
        self.assertIn("产品组件根目录", step3)


# ---------------------------------------------------------------- Ruling 2: SKILL Q4 boundary

class Hardening2SkillQ4BoundaryTest(unittest.TestCase):
    def test_adv_b2h_2_skill_q4_unifies_undelivered_stopped_and_awaiting_hitl(self):
        skill = SKILL.read_text(encoding="utf-8")
        step3 = skill[skill.index("### 第 3 步"):skill.index("### 第 4 步")]
        self.assertIn("stopped", step3)
        self.assertIn("awaiting-hitl", step3)
        # Must not retain the conflicting phrasing "账上没有进行中的任务时".
        self.assertNotIn("账上没有进行中的任务时", step3)
        self.assertRegex(step3, r"只有账上.*没交付的任务都没有.*没有进行中的任务")


# ---------------------------------------------------------------- Ruling 3: SKILL CLI judge_source fix rule

class Hardening3SkillQuizSourceFixTest(unittest.TestCase):
    def test_adv_b2h_3_skill_specifies_only_fix_judge_source_never_session_answers(self):
        skill = SKILL.read_text(encoding="utf-8")
        step3 = skill[skill.index("### 第 3 步"):skill.index("### 第 4 步")]
        self.assertRegex(step3, r"只改.*judged_against.*judge_source")
        self.assertRegex(step3, r"新会话.*答案.*摘录.*出处.*不许改")


# ---------------------------------------------------------------- Ruling 4: stop_clauses negation rules

class Hardening4StopClauseNegationTest(HardeningBase):
    def test_adv_b2h_4a_stop_clauses_reject_negations_and_keep_r1_positives(self):
        # Post-blind Q6 deviation: stop-clause syntax check has been removed.
        self.assertFalse(hasattr(status_mod, "stop_clauses"))

    def test_adv_b2h_4b_q6_rejects_negated_stop_clause_in_authority_doc(self):
        # Post-blind Q6 deviation: stop-clause syntax check removed; audited tasks reach 在用 with no stop-clause finding.
        self.write("AGENTS.md",
                   "# 规矩\n\n## 底线\n\n"
                   "- 不要未授权推送。\n"
                   "- 除非机主要求，不覆盖真实数据。\n")
        self.commit("prohibitions without stop-clause syntax")
        self.task("T1")
        report = self.status_report()["app"]
        self.assertEqual(report["questions"]["Q6"]["level"], "在用")
        self.assertFalse(any("停手条款" in f["text"] for f in report["findings"]), report["findings"])


# ---------------------------------------------------------------- Ruling 5: layer 2 fallback reason wording

class Hardening5ShortfallLayer2ReasonTest(StatusTestCase):
    def test_adv_b2h_5_layer2_fallback_reason_explains_q6_already_in_layer1(self):
        data = base_profile()
        data["components"][0]["risk"] = "irreversible"
        data["components"][1]["risk"] = "reversible"
        self.write_profile(data, commit=True)
        # Five tasks so len(aligned) >= 5, plus defect/contact counts ONLY on Q6 for app (already in layer 1).
        self.task("T0", risk="irreversible", audit=False, at="2026-11-10T10:00:00Z")
        for i in range(1, 5):
            self.record("align", "--task", f"D{i}", "--components", "app", "--difficulty", "standard",
                        "--risk", "irreversible", "--owner-minutes", "1", "--outcome", "declined",
                        "--at", f"2026-11-1{i}T10:00:00Z")
        self.record("contact", "--task", "T0", "--components", "app", "--cause", "authorization",
                    "--q", "Q6", "--summary", "请示授权", "--evidence-ref", "thread#1",
                    "--answer-source", "AGENTS.md#底线", "--owner-minutes", "2")
        items = self.cli_json("status")["shortfalls"]
        layer1 = [s for s in items if s["bucket"] == 1]
        layer2 = [s for s in items if s["bucket"] == 2]
        self.assertTrue(layer1 and all(s["q"] == "Q6" for s in layer1), items)
        self.assertEqual([s["q"] for s in layer2], ["Q3"], items)
        why = layer2[0]["why"]
        self.assertNotIn("没有 defect 或 contact 计数", why)
        self.assertIn("第 1 层", why)
        self.assertIn("Q6", why)


if __name__ == "__main__":
    unittest.main()
