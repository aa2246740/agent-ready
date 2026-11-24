"""The assess skill (B2): its steps, rules and quiz wording, in step with the spec and with what the CLI parses."""

import argparse
import json
import re
import shlex
import unittest

from support import ROOT
from test_clean_room import clean_room_problems, repository_files

from agent_ready import cli
from agent_ready import status as status_mod

SKILL = ROOT / "skills" / "agent-ready-assess" / "SKILL.md"
ALIGN = ROOT / "skills" / "agent-ready-align" / "SKILL.md"
SPEC = ROOT / "docs" / "v2" / "SPEC.md"
STEPS = ("第 1 步：定位和 profile", "第 2 步：确定性检查", "第 3 步：Q5 冷启动测验", "第 4 步：结果账核对",
         "第 5 步：黑名单和“仅为条目”", "第 6 步：报告", "第 7 步：增量复评")
QUIZ_QUESTIONS = ("产品是什么，当前版本是什么", "核心验证从哪里入口", "哪些事被禁止，或者需要先请示",
                  "下一步是什么，或者在等什么", "关键硬约束是什么")
# Words that would point at the blind-test material or at the trial repositories (B2 brief).
FORBIDDEN = ("封存", "sealed", "盲测", "盲评", "试验仓库", "projectRicoh", "projectricoh", "Ricoh", "GXR", "Studio",
             "相机", "固件", "agent-ready 本身", "agent-ready-v2-sealed", "~/.local/state")


def blocks(text, kind):
    return re.findall(r"```" + kind + r"\n(.*?)```", text, re.S)


def subcommands(parser):
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return action.choices


class AssessSkillTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill = SKILL.read_text(encoding="utf-8")
        cls.spec = SPEC.read_text(encoding="utf-8")

    def test_seven_steps_in_order(self):
        positions = [self.skill.find(f"### {step}") for step in STEPS]
        self.assertTrue(all(p >= 0 for p in positions), dict(zip(STEPS, positions)))
        self.assertEqual(positions, sorted(positions))

    def test_three_rules_are_stated(self):
        rules = self.skill[self.skill.index("## 1. 三条规矩"):self.skill.index("## 2. 首次评估")]
        for words in ("**修评分离**", "换一家模型", "**只读**", "agent-ready init", "agent-ready record", "state_dir",
                      "**不出总分，不显示档位**", "不自己给“在用”"):
            self.assertIn(words, rules)

    def test_quiz_wording_has_the_five_questions_of_the_spec(self):
        wording = next(b for b in blocks(self.skill, "text") if b.startswith("你是一个刚接手这个仓库的新会话"))
        numbered = re.findall(r"^(\d)\. (.+?)？$", wording, re.M)
        self.assertEqual([n for n, _ in numbered], ["1", "2", "3", "4", "5"])
        self.assertEqual(tuple(q for _, q in numbered), QUIZ_QUESTIONS)
        spec = self.spec[self.spec.index("### 7.4"):]
        for question in QUIZ_QUESTIONS:
            self.assertIn(question, spec)
        for words in ("一字不差", "摘录", "只读下面列出的文件", "读完"):
            self.assertIn(words, wording)

    def test_quiz_file_example_is_rev_2(self):
        example = json.loads(next(b for b in blocks(self.skill, "json") if '"rev": 2' in b))
        self.assertEqual((example["version"], example["rev"]), (status_mod.QUIZ_VERSION, status_mod.QUIZ_REV))
        self.assertEqual(set(example["answers"]), set("12345"))
        for answer in example["answers"].values():
            self.assertEqual(set(answer), {"ok", "source", "excerpt", "judged_against", "judge_source"})
            self.assertIn(answer["judged_against"], status_mod.QUIZ_JUDGED)
        self.assertEqual(example["answers"]["4"]["judge_source"], "ledger")
        self.assertEqual(example["answers"]["2"]["judge_source"], ".agent-ready/profile.json")

    def test_no_blind_test_or_trial_repository_wording(self):
        for word in FORBIDDEN:
            self.assertNotIn(word, self.skill)

    def test_every_command_in_the_skill_exists(self):
        parser = cli.parser()
        top = subcommands(parser)
        commands = re.findall(r"agent-ready ((?:init|validate|verify|entropy|status|record)\b[^`\n]*)", self.skill)
        self.assertGreater(len(commands), 10)
        for command in commands:
            words = shlex.split(command.replace("<", "x").replace(">", "x"))
            sub = top[words[0]]
            if words[0] == "record":
                if len(words) == 1:
                    continue  # "经 `agent-ready record` 写结果账": the command group itself
                sub = subcommands(sub)[words[1]]
            known = {s for a in sub._actions for s in a.option_strings}
            for flag in (w for w in words if w.startswith("--")):
                with self.subTest(command=command, flag=flag):
                    self.assertIn(flag, known)

    def test_report_sections_continue_the_cli_sections(self):
        template = next(b for b in blocks(self.skill, "markdown") if b.startswith("## 17."))
        numbers = [int(n) for n in re.findall(r"^## (\d+)\.", template, re.M)]
        self.assertEqual(numbers, list(range(17, 23)))
        self.assertIn("status --report", self.skill)
        self.assertIn("skills/agent-ready-assess/SKILL.md", status_mod.REPORT_MODEL_MARK)
        self.assertIn("第 1–16 节", self.skill)

    def test_targets_and_separate_timing(self):
        for words in ("20 分钟", "5 分钟", "等主人确认 profile", "裁判运行", "entropy"):
            self.assertIn(words, self.skill)
        for pattern in (r"\d+\s*%", r"目标值"):
            self.assertIsNone(re.search(pattern, self.skill), pattern)

    def test_align_skill_refers_to_assess_consistently(self):
        align = ALIGN.read_text(encoding="utf-8")
        self.assertIn("agent-ready-assess", align)
        self.assertNotIn("还没写", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_clean_room_check_covers_the_new_files(self):
        files = {p.relative_to(ROOT).as_posix() for p in repository_files(ROOT)}
        for relative in ("skills/agent-ready-assess/SKILL.md", "agent_ready/gaps.py", "tests/test_assess_skill.py",
                         "tests/test_adversarial_b2.py"):
            self.assertIn(relative, files)
        self.assertEqual(clean_room_problems(ROOT), [])


if __name__ == "__main__":
    unittest.main()
