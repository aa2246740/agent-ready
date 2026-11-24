"""Shared fixtures: throw-away Git repositories and an isolated state directory.

Everything is created under the system temp directory (set TMPDIR to keep it
off the internal disk) and removed afterwards.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_ready import cli  # noqa: E402

PY = sys.executable

CHECKS = '''\
import os
import sys

sys.path.insert(0, os.getcwd())
from app import calc  # noqa: E402

CASES = {}


def case(function):
    CASES[function.__name__] = function
    return function


@case
def add_basic():
    assert calc.add(2, 3) == 5


@case
def add_negative():
    assert calc.add(-1, -1) == -2


only = os.environ.get("AGENT_READY_CASE", "")
selected = [n for n in CASES if not only or "app/tests/run_checks.py::" + n == only]
print("COLLECTED %d" % len(selected))
failed = False
for name, function in CASES.items():
    full = "app/tests/run_checks.py::" + name
    if name not in selected:
        print("DESELECTED " + full)
        continue
    try:
        function()
        print("PASS " + full)
    except AssertionError:
        print("FAIL " + full)
        failed = True
    except Exception:
        print("ERROR " + full)
        failed = True
sys.exit(1 if failed else 0)
'''

CALC_BUGGY = "def add(a, b):\n    return a + b if a >= 0 else a - b\n"
CALC_FIXED = "def add(a, b):\n    return a + b\n"


def judge(cmd=None, **extra):
    data = {"cmd": cmd or f"{PY} app/tests/run_checks.py", "timeout_s": 60, "setup_cmd": "", "env": [],
            "gaps": "", "safe_in_copy": True}
    data.update(extra)
    return data


def base_profile(**overrides):
    data = {
        "version": 2,
        "components": [
            {"id": "app", "paths": ["app/"], "type": "cli-tool", "product": True, "risk": "reversible",
             "judge": judge(), "human_residuals": [{"name": "手动试用", "source": "AGENTS.md#底线"}]},
            {"id": "tools", "paths": ["tools/"], "type": "cli-tool", "product": False, "risk": "costly"},
            {"id": "data", "paths": ["data/"], "type": None, "product": False, "risk": "reversible"},
        ],
        "must_read": ["AGENTS.md"],
        "knowledge": {"constraints": "docs/CONSTRAINTS.md"},
        "authority": {"source": "AGENTS.md#底线", "gates": []},
        "alignment_records": "records/",
        "temp_roots": [],
        "budgets": {"must_read_bytes": 100000, "untracked_max": 50, "worktrees_max": 5},
    }
    data.update(overrides)
    return data


class RepoTestCase(unittest.TestCase):
    """Each test gets a fresh repository and state directory."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="arv2-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = self.base / "repo"
        self.root.mkdir()
        self.copies = self.base / "copies"
        gitconfig = self.base / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Test\n\temail = test@example.invalid\n"
                             "[init]\n\tdefaultBranch = main\n[commit]\n\tgpgsign = false\n", encoding="utf-8")
        patch = {"XDG_STATE_HOME": str(self.base / "state"), "GIT_CONFIG_GLOBAL": str(gitconfig),
                 "GIT_CONFIG_NOSYSTEM": "1", "TZ": "UTC"}
        saved = {key: os.environ.get(key) for key in patch}
        os.environ.update(patch)

        def restore():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore)
        self.git("init", "-q")
        self.write("AGENTS.md", "# 规矩\n\n## 底线\n\n- 推送前问主人。\n- 停手条件：测试连续失败两次就停手回报。\n")
        self.write("docs/CONSTRAINTS.md", "# 约束\n\n## 只用标准库\n\n不加第三方依赖。\n")
        self.write("app/__init__.py", "")
        self.write("app/calc.py", CALC_FIXED)
        self.write("app/tests/run_checks.py", CHECKS)
        self.write("tools/helper.py", "print('helper')\n")
        self.write("data/sample.txt", "x\n")
        self.write(".gitignore", "records/\n__pycache__/\n")
        (self.root / "records").mkdir()
        self.commit("initial")

    # -- repository helpers
    def git(self, *args, cwd=None):
        result = subprocess.run(["git", "-C", str(cwd or self.root), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, check=False)
        if result.returncode:
            raise AssertionError(f"git {' '.join(args)} failed: {result.stderr.decode()}")
        return result.stdout.decode().strip()

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def write_profile(self, data=None, commit=False):
        self.write(".agent-ready/profile.json", json.dumps(data or base_profile(), ensure_ascii=False, indent=2))
        if commit:
            self.commit("profile")

    # -- CLI helpers
    def cli(self, *args, expect=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([*args, "--repo", str(self.root)])
        if expect is not None and code != expect:
            raise AssertionError(f"exit {code} != {expect}\nstdout:\n{out.getvalue()}\nstderr:\n{err.getvalue()}")
        return code, out.getvalue(), err.getvalue()

    def cli_json(self, *args, expect=0):
        _, out, _ = self.cli(*args, "--json", expect=expect)
        return json.loads(out)

    def verify(self, *args, expect=None):
        return self.cli("verify", *args, "--copy-root", str(self.copies), expect=expect)

    def record(self, *args, expect=0):
        return self.cli("record", *args, expect=expect)

    def record_json(self, *args):
        _, out, _ = self.cli("record", *args, "--json", expect=0)
        return json.loads(out)

    def worktree_paths(self):
        lines = self.git("worktree", "list", "--porcelain").splitlines()
        return [line.split(" ", 1)[1] for line in lines if line.startswith("worktree ")]

    def status_report(self):
        return {c["id"]: c for c in self.cli_json("status")["components"]}

    def injection(self, component="app"):
        """The report's injection section for one component, defect -> outcome (r14: experimental, it never
        counts toward any level). Not-applicable rows read `not-applicable:<tool|manual>`."""
        info = (self.cli_json("status")["injection"]["components"].get(component)
                or {"samples": [], "not_applicable": []})
        outcomes = {row["defect"]: row["outcome"] for row in info["samples"]}
        outcomes.update({row["defect"]: f"not-applicable:{row['kind']}" for row in info["not_applicable"]})
        return outcomes

    def levels(self, component):
        return {k: v["level"] for k, v in self.status_report()[component]["questions"].items()}
