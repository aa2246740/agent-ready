"""Entropy ledger, deterministic items only (SPEC §6)."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import List, Optional

from . import gitio
from .profile import Profile, resolve, split_pointer
from .state import atomic_write, format_time, json_text, new_id, read_json, repo_state_dir, utc_now

DAY = 86400.0
# Bump when what is measured or how changes; older records then need a re-run (ambiguity 18).
METHOD_VERSION = 2


def budgets_sha256(budgets: dict) -> str:
    return hashlib.sha256(json.dumps(budgets or {}, sort_keys=True).encode()).hexdigest()


def _age_days(mtime: float, now: float) -> float:
    return round(max(0.0, now - mtime) / DAY, 2)


def measure(root: Path, profile: Profile) -> dict:
    now = time.time()
    budgets = profile.budgets
    findings: List[str] = []

    must_read = []
    total = 0
    for pointer in profile.data.get("must_read") or []:
        path = resolve(root, split_pointer(pointer)[0])
        size = path.stat().st_size if path.is_file() else None
        must_read.append({"path": pointer, "bytes": size})
        if size is None:
            findings.append(f"必读文件不存在：{pointer}")
        else:
            total += size

    untracked = [path for code, path in gitio.porcelain_status(root, "normal") if code == "??"]

    trees = gitio.worktrees(root)
    linked = trees[1:]  # the first entry is the main worktree
    base = gitio.default_branch(root)
    merged: List[str] = []
    unmerged: List[str] = []
    branches = (gitio.text(root, "for-each-ref", "--format=%(refname:short)", "refs/heads") or "").splitlines()
    if base:
        merged_set = set((gitio.text(root, "branch", "--format=%(refname:short)", "--merged", base,
                                     optional=True) or "").splitlines())
        base_local = base.split("/", 1)[1] if base.startswith("origin/") else base
        for name in branches:
            if name in (base, base_local):
                continue
            (merged if name in merged_set else unmerged).append(name)
    else:
        unmerged = list(branches)
        findings.append("取不到默认分支（origin/HEAD、init.defaultBranch、main、master 都没有），分支全按未合并计")

    temp = []
    for item in profile.data.get("temp_roots") or []:
        path = resolve(root, item)
        if not path.is_dir():
            temp.append({"root": item, "exists": False, "entries": 0})
            continue
        entries = []
        try:
            children = list(path.iterdir())
        except OSError:
            children = []
        for child in children:
            try:
                entries.append(child.lstat().st_mtime)
            except OSError:
                continue
        temp.append({
            "root": item, "exists": True, "entries": len(entries),
            "oldest_days": _age_days(min(entries), now) if entries else None,
            "newest_days": _age_days(max(entries), now) if entries else None,
            "root_age_days": _age_days(path.stat().st_mtime, now),
        })

    over = []

    def check(key: str, value: Optional[int], label: str) -> None:
        if key in budgets and value is not None and value > budgets[key]:
            over.append({"budget": key, "value": value, "limit": budgets[key], "label": label})

    check("must_read_bytes", total, "必读体积")
    check("untracked_max", len(untracked), "未跟踪条目")
    check("worktrees_max", len(linked), "worktree 数")
    for item in over:
        findings.append(f"超出预算：{item['label']} {item['value']} > {item['limit']}")
    return {
        "method": METHOD_VERSION,
        "budgets_sha256": budgets_sha256(budgets),
        "measured_at": format_time(utc_now()),
        "head": gitio.head(root),
        "must_read": {"files": must_read, "bytes": total},
        "untracked_entries": len(untracked),
        "worktrees": {"linked": len(linked), "paths": [t.get("worktree") for t in linked]},
        "branches": {"base": base, "merged": len(merged), "unmerged": len(unmerged),
                     "merged_names": merged, "unmerged_names": unmerged},
        "temp_roots": temp,
        "budgets": budgets,
        "over_budget": over,
        "findings": findings,
    }


def store(root: Path, record: dict) -> Path:
    directory = repo_state_dir(root) / "entropy"
    directory.mkdir(parents=True, exist_ok=True)
    record = dict(record, id=new_id("en-"))
    path = directory / f"{record['id']}.json"
    atomic_write(path, json_text(record))
    return path


def latest(root: Path) -> Optional[dict]:
    directory = repo_state_dir(root, create=False) / "entropy"
    if not directory.is_dir():
        return None
    paths = sorted(directory.glob("en-*.json"))
    return read_json(paths[-1]) if paths else None
