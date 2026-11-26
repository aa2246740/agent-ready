"""SPEC guard (a2 item 2): from da71500 to the working tree `docs/v2/SPEC.md` may only grow.

The guard walks every version of the SPEC: da71500, each first-parent commit in da71500..HEAD that touched
it (oldest first), then the working file. Between two neighbouring versions, a line that disappears (deleted
or changed, by `difflib` line matching) must be registered below, each with its reason:

* `PATTERN_LINES`: lines that are expected to change on every release (status line, title version, the
  appendix A placeholder path). The old line must match the pattern and the new version must still have a
  line matching it.
* `PINNED_LINES`: one reviewed rewrite of one rule line, pinned by the SHA-256 (first 16 hex) of the exact old
  line and the exact new line. Anything else done to that line (deleting it, a different rewrite) still fails.

Without the Git history (an export, `git archive`, a shallow clone) the guard does not pass and does not skip:
it fails with the command that makes it runnable.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

BASE = "da71500"
SPEC_RELATIVE = "docs/v2/SPEC.md"

PATTERN_LINES = (
    (re.compile(r"^\*\*状态\*\*：\*\*定稿（v0\.8\.\d+）\*\*，"),
     "状态行：每一版都改写版本号和这一版的摘要，规则不写在这一行"),
    (re.compile(r"^# agent-ready v2 规格（定稿 v\d+(?:\.\d+)*）$"),
     "标题里的版本号"),
    (re.compile(r'^  "temp_roots": \[[^\]]*\],$'),
     "附录 A 示例的占位路径（示意，不是规则）；6129313 把本机路径换成了 /path/to/..."),
)

PINNED_LINES = (
    ("1be312a761bf036f", "aba2dcedb96e86e0", "3d82d8f（v0.8.2，F3/F4）：§2.1 judge 行补上 defer_exit 和 tiers，原文不变只追加"),
    ("aba2dcedb96e86e0", "63b25db19ac4e8f6", "0d6cc83（v0.8.3，F5）：§2.1 judge 行补上 inputs，原文不变只追加"),
    ("bf0f032df4fcc7e6", "ce0a13ed32ff865d", "3d82d8f（v0.8.2）：§2.2 Q1 行补上知识出处那句（哪些引用算项目知识出处：批准线以上、`文件#小节`、profile.knowledge 登记的文件、小节标题一字不差），原文不变只追加"),
    ("4c05a2c2d3582cd3", "2d0c3291880795a7", "3d82d8f（v0.8.2，F4）：§2.2 Q3 行补上裁判层的说法，原文不变只追加"),
    ("b79e70eb903c5820", "b726eb826f883e6d", "3d82d8f（v0.8.2，F4）：§2.5 第 6 条收据绑定加“裁判层”，其余照旧"),
    ("39d5c45d22635c9b", "54ca037285ff4037", "3d82d8f（v0.8.2，F4）：附录 B 验收表判法列加非默认层的写法"),
    ("4517b74685f9cddf", "a8429cb360243457", "3d82d8f（v0.8.2，F4）：附录 C 第 1 项加非默认层的写法"),
    ("1b8d26b9ffc9f178", "1e31998ae07dfb97", "e5fd590（v0.8.4 打磨）：§7.5 第 4 条状态目录的位置写准（仓库路径的下一行）"),
)

HOW_TO_RUN = (f"SPEC 守卫要读 git 历史（{BASE} 到 HEAD 的 {SPEC_RELATIVE}），这里读不到：{{why}}。"
              "请在完整克隆里跑：`git clone <仓库> <目录> && cd <目录> && python3 -B -m unittest discover -s tests -v`；"
              "浅克隆先 `git fetch --unshallow`。`git archive` 导出的目录没有历史，这一条会失败，不会跳过")


def line_hash(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()[:16]


def _git(root: Path, *args: str) -> Optional[str]:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              check=False)
    except OSError:
        return None
    return done.stdout.decode("utf-8") if done.returncode == 0 else None


def spec_versions(root: Path) -> Tuple[Optional[List[Tuple[str, str]]], Optional[str]]:
    """([(label, text)], None) from da71500 to the working file, or (None, message how to run)."""
    if _git(root, "rev-parse", "--git-dir") is None:
        return None, HOW_TO_RUN.format(why="不在 git 仓库里")
    if _git(root, "cat-file", "-e", f"{BASE}^{{commit}}") is None:
        return None, HOW_TO_RUN.format(why=f"没有提交 {BASE}")
    listing = _git(root, "log", "--first-parent", "--reverse", "--format=%H", f"{BASE}..HEAD", "--", SPEC_RELATIVE)
    if listing is None:
        return None, HOW_TO_RUN.format(why=f"git log {BASE}..HEAD 失败")
    versions = []
    for rev in [BASE] + listing.split():
        text = _git(root, "show", f"{rev}:{SPEC_RELATIVE}")
        if text is None:
            return None, HOW_TO_RUN.format(why=f"读不到 {rev[:12]}:{SPEC_RELATIVE}")
        versions.append((rev[:12], text))
    versions.append(("工作区", (root / SPEC_RELATIVE).read_text(encoding="utf-8")))
    return versions, None


def removal_problems(old: str, new: str, label: str = "") -> List[str]:
    """Lines of `old` that are gone in `new` and are not registered above."""
    old_lines, new_lines = old.split("\n"), new.split("\n")
    new_hashes = {line_hash(line) for line in new_lines}
    pins = {(a, b) for a, b, _ in PINNED_LINES}
    problems = []
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, _, _ in matcher.get_opcodes():
        if tag not in ("delete", "replace"):
            continue
        for number in range(i1, i2):
            line = old_lines[number]
            if any(pattern.search(line) and any(pattern.search(other) for other in new_lines)
                   for pattern, _ in PATTERN_LINES):
                continue
            if any((line_hash(line), target) in pins for target in new_hashes):
                continue
            problems.append(f"{label}第 {number + 1} 行被删或被改（只许新增）：{line[:80]}")
    return problems


def guard_problems(versions: List[Tuple[str, str]]) -> List[str]:
    problems = []
    for (before, old), (after, new) in zip(versions, versions[1:]):
        problems.extend(removal_problems(old, new, f"{before} → {after}："))
    return problems
