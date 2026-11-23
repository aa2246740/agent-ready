import json
import os
import time
import unittest

from support import RepoTestCase, base_profile


class EntropyTest(RepoTestCase):
    def test_counts_and_budgets(self):
        temp = self.base / "scratch"
        (temp / "old").mkdir(parents=True)
        (temp / "new.txt").write_text("x", encoding="utf-8")
        old = time.time() - 10 * 86400
        os.utime(temp / "old", (old, old))
        data = base_profile(temp_roots=[str(temp), str(self.base / "missing")],
                            budgets={"must_read_bytes": 10, "untracked_max": 1, "worktrees_max": 0})
        self.write_profile(data, commit=True)
        self.git("branch", "merged-one")
        self.git("checkout", "-q", "-b", "open-work")
        self.write("app/wip.py", "x = 1\n")
        self.commit("wip")
        self.git("checkout", "-q", "main")
        other = self.base / "wt"
        self.git("worktree", "add", "-q", "--detach", str(other))
        self.addCleanup(self.git, "worktree", "remove", "--force", str(other))
        self.write("notes.txt", "a")
        self.write("scratch-dir/a.txt", "a")
        self.write("scratch-dir/b.txt", "b")

        record = self.cli_json("entropy")
        self.assertEqual(record["untracked_entries"], 2)
        self.assertEqual(record["worktrees"]["linked"], 1)
        self.assertEqual(record["branches"]["merged"], 1)
        self.assertEqual(record["branches"]["unmerged"], 1)
        self.assertEqual(record["must_read"]["bytes"], (self.root / "AGENTS.md").stat().st_size)
        temp_row, missing_row = record["temp_roots"]
        self.assertEqual(temp_row["entries"], 2)
        self.assertGreaterEqual(temp_row["oldest_days"], 9.9)
        self.assertFalse(missing_row["exists"])
        over = {item["budget"] for item in record["over_budget"]}
        self.assertEqual(over, {"must_read_bytes", "untracked_max", "worktrees_max"})
        self.assertTrue(any("超出预算" in item for item in record["findings"]))
        # Measuring writes only to the state directory.
        self.assertEqual(sorted(line[3:] for line in self.git("status", "--porcelain").splitlines()),
                         ["notes.txt", "scratch-dir/"])


class InitValidateTest(RepoTestCase):
    def test_init_drafts_without_overwriting(self):
        self.write("pytest.ini", "[pytest]\n")
        self.commit("pytest config")
        code, out, _ = self.cli("init")
        self.assertEqual(code, 0)
        self.assertIn("未生效", out)
        draft = json.loads((self.root / ".agent-ready/profile.json").read_text(encoding="utf-8"))
        self.assertEqual(draft["version"], 2)
        self.assertEqual({c["id"] for c in draft["components"]}, {"app", "data", "docs", "tools"})
        self.assertIn("python3 -m pytest -q -rA", draft["components"][0]["judge"]["cmd"])
        self.assertIs(draft["components"][0]["judge"]["safe_in_copy"], False)
        self.assertEqual(draft["must_read"], ["AGENTS.md"])
        # Only the profile was written into the repository.
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "?? .agent-ready/profile.json")
        code, out, _ = self.cli("validate")
        self.assertEqual(code, 1)
        self.assertIn("含 TODO，待主人确认", out)
        before = (self.root / ".agent-ready/profile.json").read_bytes()
        code, _, err = self.cli("init")
        self.assertEqual(code, 2)
        self.assertIn("已存在，init 不覆盖", err)
        self.assertEqual((self.root / ".agent-ready/profile.json").read_bytes(), before)

    def test_init_lists_installed_hooks_as_gates(self):
        hook = self.root / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        hook.chmod(0o755)
        self.cli("init", expect=0)
        draft = json.loads((self.root / ".agent-ready/profile.json").read_text(encoding="utf-8"))
        self.assertEqual(draft["authority"]["gates"], [".git/hooks/pre-push"])

    def test_validate_passes_and_reports_unowned_share(self):
        self.write_profile(commit=True)
        code, out, _ = self.cli("validate")
        self.assertEqual(code, 0, out)
        self.assertIn("无归属的已跟踪文件：3/8", out)
        self.assertIn("validate: 通过", out)

    def test_validate_without_profile(self):
        code, _, err = self.cli("validate")
        self.assertEqual(code, 1)
        self.assertIn("先运行 init", err)

    def test_commands_refuse_invalid_profile(self):
        self.write_profile(base_profile(version=1))
        code, _, err = self.cli("status")
        self.assertEqual(code, 2)
        self.assertIn("profile.version: 必须是 2", err)


if __name__ == "__main__":
    unittest.main()
