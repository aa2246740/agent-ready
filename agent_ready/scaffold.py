"""`init`: draft `.agent-ready/profile.json` for the owner to confirm (SPEC §2.1, §7.1).

Everything the scan cannot decide is written as a TODO string; `validate`
fails until the owner has replaced every TODO. An existing profile is never
overwritten. This is the only file the CLI writes inside a target repository.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List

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
    if (root / ".pre-commit-config.yaml").is_file():
        gates.append(".git/hooks/pre-commit")
    if hooks.is_dir():
        for path in sorted(hooks.iterdir()):
            if path.is_file() and os.access(path, os.X_OK) and not path.name.endswith(".sample"):
                gate = ".git/hooks/" + path.name
                if gate not in gates:
                    gates.append(gate)
    return gates


def draft(root: Path) -> dict:
    files = gitio.tracked_files(root)
    judge_cmd = "TODO: 能输出通过名单的命令（每行 PASS <用例名>，或 pytest -rA）"
    if _has_pytest(root):
        judge_cmd = "TODO（建议，请确认）: python3 -m pytest -q -rA"
    components = []
    for top in _top_dirs(files) or ["."]:
        components.append({
            "id": top.strip(".").replace(" ", "-") or "root",
            "paths": [top if top == "." else top + "/"],
            "type": "TODO: web-service / desktop-app / firmware-hardware / cli-tool / library，或 null（只存数据）",
            "product": "TODO: true / false",
            "risk": "TODO: reversible / costly / irreversible",
            "judge": {"cmd": judge_cmd, "timeout_s": 600, "setup_cmd": "", "env": [],
                      "gaps": "TODO: 已知缺口说明的指针 `文件#小节`，没有写空串", "safe_in_copy": False},
            "human_residuals": [],
        })
    return {
        "version": 2,
        "components": components,
        "must_read": [name for name in MUST_READ_CANDIDATES if (root / name).is_file()],
        "knowledge": {"constraints": "TODO: 硬约束所在 `文件#小节`",
                      "decisions": "TODO: 决定和理由所在 `文件#小节`"},
        "authority": {"source": "TODO: 授权清单和停手条件所在 `文件#小节`", "gates": _detected_gates(root)},
        "alignment_records": "TODO: 对齐单存放目录（建议在仓库外或已忽略的目录）",
        "temp_roots": [],
        "budgets": {"must_read_bytes": "TODO: 必读总字节上限", "untracked_max": "TODO: 未跟踪条目上限",
                    "worktrees_max": "TODO: worktree 数上限"},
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
