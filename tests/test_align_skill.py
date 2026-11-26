"""The align skill must stay in step with the spec templates and with what the CLI parses."""

import re
import unittest

from support import ROOT

from agent_ready.docs import approvals, item_one, judge_lines
from agent_ready.ledger import CAUSES, EVENT_TYPES

SKILL = ROOT / "skills" / "agent-ready-align" / "SKILL.md"
SPEC = ROOT / "docs" / "v2" / "SPEC.md"


def fenced_blocks(text):
    return re.findall(r"```markdown\n(.*?)```", text, re.S)


class AlignSkillTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill = SKILL.read_text(encoding="utf-8")
        cls.spec = SPEC.read_text(encoding="utf-8")

    def test_templates_match_spec_appendices(self):
        spec_blocks = fenced_blocks(self.spec)
        skill_blocks = fenced_blocks(self.skill)
        alignment = next(b for b in spec_blocks if b.startswith("# 对齐单"))
        delivery = next(b for b in spec_blocks if b.startswith("# 交付"))
        # The skill shows a filled example first; the blank template is the block with `任务号 ___`.
        skill_alignment = next(b for b in skill_blocks if b.startswith("# 对齐单") and "任务号 ___" in b)
        self.assertIn(delivery, skill_blocks)
        # The skill adds only the citation hint on item 2 of the owner page.
        self.assertEqual(skill_alignment.replace("依据：`<文件#小节>`", "依据："), alignment)

    def test_covers_section_4(self):
        for heading in ("## 2. 分级", "## 3. routine：两行", "## 4. 两层对齐单", "## 6. 重新对齐",
                        "## 7. 行为准则", "## 8. 交付说明", "## 9. 什么时候记账"):
            self.assertIn(heading, self.skill)
        for event in EVENT_TYPES:
            self.assertIn(f"`{event}`", self.skill)
        for cause in CAUSES:
            self.assertIn(f"`{cause}`", self.skill)

    def test_no_outcome_numbers_or_targets(self):
        # SPEC §1.3: outcome numbers stay out of briefs and skills.
        for pattern in (r"\d+\s*%", r"目标值", r"不超过\s*\d+\s*次", r"至多\s*\d+\s*次"):
            self.assertIsNone(re.search(pattern, self.skill), pattern)

    def test_cross_component_example_parses(self):
        example = next(b for b in fenced_blocks(self.skill) if "[engine]" in b)
        lines = item_one((example + "2. 无\n").splitlines())  # the reader status uses (r7 ruling 10)
        entries = judge_lines(lines, ["engine", "host-tools"])  # the parser status uses (r6 ruling 15)
        machine = {(e["component"], n) for e in entries if e["kind"] == "machine" for n in e["names"]}
        self.assertEqual(machine, {("engine", "tests/test_menu.py::test_save"),
                                   ("host-tools", "tests/test_cli.py::test_export")})
        self.assertTrue(all(e["kind"] is not None and e["component"] for e in entries), entries)

    def test_filled_approval_line_parses(self):
        found = approvals("主人批准：同意（2026-11-23T10:00Z，records/approvals.md#T12）\n")["first"]
        self.assertEqual(found["source"], "records/approvals.md#T12")
        self.assertIsNotNone(found["time"])
        self.assertIsNone(found["problem"])
        self.assertIsNone(approvals("主人批准：____（时间，出处）\n")["first"]["time"])


if __name__ == "__main__":
    unittest.main()
