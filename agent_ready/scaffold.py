"""`init`: draft `.agent-ready/profile.json` for the owner to confirm (SPEC §2.1, §7.1).

Everything the scan cannot decide is written as a TODO string; `validate`
fails until the owner has replaced every TODO. An existing profile is never
overwritten. This is the only file the CLI writes inside a target repository.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from . import gitio
from .errors import AgentReadyError
from .profile import PROFILE_RELATIVE, profile_path
from .state import json_text, write_file

MUST_READ_CANDIDATES = ("AGENTS.md", "CLAUDE.md", "README.md")
_SKIP_TOP = {".agent-ready", ".github", ".gitlab", ".vscode", ".idea", ".devcontainer"}


def _top_dirs(files: List[str]) -> List[str]:
    tops = []
    for name in files:
        if "/" not in name:
            continue
        top = name.split("/", 1)[0]
        if top not in _SKIP_TOP and top not in tops:
            tops.append(top)
    return sorted(tops)


def _has_pytest(root: Path) -> bool:
    if (root / "pytest.ini").is_file() or (root / "conftest.py").is_file():
        return True
    for name, marker in (("pyproject.toml", "[tool.pytest"), ("setup.cfg", "[tool:pytest]"), ("tox.ini", "[pytest]")):
        path = root / name
        if path.is_file() and marker in path.read_text(encoding="utf-8", errors="replace"):
            return True
    return False


def _detected_gates(root: Path) -> List[str]:
    gates = []
    hooks = gitio.hooks_dir(root)
    if hooks.is_dir():
        for path in sorted(hooks.iterdir()):
            if path.is_file() and os.access(path, os.X_OK) and not path.name.endswith(".sample"):
                gate = ".git/hooks/" + path.name
                if gate not in gates:
                    gates.append(gate)
    return gates


TEST_DIRS = ("tests", "test")


def _unittest_dir(files: List[str]) -> Optional[str]:
    """`tests/` or `test/` holding `test_*.py` (SPEC §7.5 item 2)."""
    for top in TEST_DIRS:
        if any(name.startswith(top + "/") and name.rsplit("/", 1)[-1].startswith("test_") and name.endswith(".py")
               for name in files):
            return top
    return None


def _python_packages(files: List[str], tops: List[str]) -> List[str]:
    """Top-level directories holding Python code directly (`__init__.py` or a `.py` file), tests excluded."""
    return [top for top in tops if top not in TEST_DIRS
            and any(name.startswith(top + "/") and "/" not in name[len(top) + 1:] and name.endswith(".py")
                    for name in files)]


def _budgets(root: Path, must_read: List[str]) -> dict:
    """Measured values plus headroom (SPEC §7.5 item 2): must-read x2 (>= 20000), untracked +20 (>= 50),
    worktrees +3 (>= 5)."""
    size = sum((root / name).stat().st_size for name in must_read if (root / name).is_file())
    untracked = len([1 for code, _ in gitio.porcelain_status(root) if code == "??"])
    linked = max(0, len(gitio.worktrees(root)) - 1)
    return {"must_read_bytes": max(20000, size * 2), "untracked_max": max(50, untracked + 20),
            "worktrees_max": max(5, linked + 3)}


def draft(root: Path) -> dict:
    files = gitio.tracked_files(root)
    generic = "TODO: 能输出通过名单的命令（每行 PASS <相对路径::用例>，或 pytest -rA，或 python3 -m unittest ... -v）"
    tests = _unittest_dir(files)
    pytest = _has_pytest(root)
    if pytest:
        generic = "TODO（建议，请确认）: python3 -m pytest -q -rA"
    unittest_cmd = f"python3 -m unittest discover -s {tests} -t . -v" if tests and not pytest else None
    tops = _top_dirs(files) or ["."]
    packages = _python_packages(files, tops)
    merged = {tests: packages[0]} if tests and tests in tops and len(packages) == 1 else {}
    components = []
    for top in tops:
        if top in merged:
            continue
        paths = [top if top == "." else top + "/"] + [extra + "/" for extra, owner in merged.items() if owner == top]
        cid = top.strip(".").replace(" ", "-") or "root"
        if top in TEST_DIRS and tests and not merged:
            cid = f"TODO: {cid}（测试目录：并进被测的组件 paths，或者单独保留并改个 id）"
        judge_cmd = unittest_cmd if unittest_cmd and tests + "/" in paths else generic
        components.append({
            "id": cid,
            "paths": paths,
            "type": "TODO: web-service / desktop-app / firmware-hardware / cli-tool / library，"
                    "或 null（只存数据；选 null 时删掉 judge 字段）",
            "product": "TODO: true / false",
            "risk": "TODO: reversible / costly / irreversible",
            "judge": {"cmd": judge_cmd, "timeout_s": 600, "setup_cmd": "", "env": [],
                      "gaps": "TODO: 已知缺口说明的指针 `文件#小节`，没有写空串",
                      "safe_in_copy": False},
            "human_residuals": [],
        })
    must_read = [name for name in MUST_READ_CANDIDATES if (root / name).is_file()]
    knowledge_hint = "必填，没有专门文档就指向 README.md"
    return {
        "version": 2,
        "components": components,
        "must_read": must_read,
        "knowledge": {"constraints": f"TODO: 硬约束所在 `文件#小节`（{knowledge_hint}）",
                      "decisions": f"TODO: 决定和理由所在 `文件#小节`（{knowledge_hint}）"},
        "authority": {"source": "TODO: 本项目特有且反复发生的授权或禁令所在 `文件#小节`（没有可写空串，默认禁止由 align 技能内置；有不可逆组件时至少登记一条规则或闸门）",
                      "gates": _detected_gates(root)},
        "alignment_records": "TODO: 对齐单存放目录（仓库内的相对目录，例如 records/，建议加进 .gitignore）",
        "temp_roots": [],
        "budgets": _budgets(root, must_read),
    }


def write_draft(root: Path) -> Path:
    path = profile_path(root)
    if path.parent.is_symlink():
        raise AgentReadyError(f"{path.parent.name} 是符号链接，init 不写（只写仓库里真实的 .agent-ready/profile.json）")
    if path.exists() or path.is_symlink():
        raise AgentReadyError(f"{PROFILE_RELATIVE} 已存在，init 不覆盖")
    path.parent.mkdir(exist_ok=True)
    data = draft(root)
    # The parent is opened without following symlinks and must resolve to root/.agent-ready (P0-1).
    write_file(root, path, json_text(data).encode("utf-8"), mode="exclusive", inside_root=True)
    return path
