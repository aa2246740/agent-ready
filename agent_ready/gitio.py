"""Read-only Git access and the snapshot fingerprint.

`git()` and `fingerprint()` are adapted from v1 agent_readiness/repository.py
(`_git`, `_frame`, `_snapshot`; project-authored, Apache-2.0). The v2
fingerprint covers tracked files, the profile and cited evidence only
(SPEC §7.2), not untracked files.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Tuple

from .errors import AgentReadyError

# Overrides that could redirect a command into another repository.
_GIT_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")


def git_env() -> Dict[str, str]:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    for key in _GIT_REDIRECTS:
        env.pop(key, None)
    return env


def git(root: Path, *args: str, optional: bool = False, input_bytes: Optional[bytes] = None) -> Optional[bytes]:
    """Run git in `root`; fsmonitor is disabled because its hook is executable code."""
    try:
        result = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), *args],
            env=git_env(),
            input=input_bytes,
            stdin=None if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        raise AgentReadyError("git is required") from exc
    if result.returncode:
        if optional:
            return None
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        # Remote URLs can carry credentials; keep only the last diagnostic line.
        raise AgentReadyError(f"git {args[0]} failed" + (f": {detail[-1]}" if detail else ""))
    return result.stdout


def text(root: Path, *args: str, optional: bool = False) -> Optional[str]:
    output = git(root, *args, optional=optional)
    return None if output is None else output.decode("utf-8", "surrogateescape").strip()


def repo_root(path) -> Path:
    try:
        candidate = Path(path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise AgentReadyError(f"repository path does not exist: {path}") from exc
    if not candidate.is_dir():
        raise AgentReadyError(f"repository path is not a directory: {path}")
    top = text(candidate, "rev-parse", "--show-toplevel", optional=True)
    if not top:
        raise AgentReadyError(f"not inside a Git worktree: {path}")
    return Path(top).resolve()


def common_dir(root: Path) -> Path:
    """Real path of the shared Git directory; identical for every worktree of a repository."""
    value = text(root, "rev-parse", "--git-common-dir")
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def head(root: Path) -> Optional[str]:
    return text(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", optional=True) or None


def resolve_commit(root: Path, ref: str) -> Optional[str]:
    if not ref or ref.startswith("-"):
        return None
    return text(root, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}", optional=True) or None


def is_tag(root: Path, name: str) -> bool:
    return bool(name) and git(root, "show-ref", "--verify", "--quiet", "refs/tags/" + name, optional=True) is not None


def hooks_dir(root: Path) -> Path:
    """Hook directory as Git resolves it for this worktree (core.hooksPath aware)."""
    value = text(root, "rev-parse", "--git-path", "hooks")
    path = Path(value)
    return (path if path.is_absolute() else root / path).resolve()


def tracked_files(root: Path, ref: Optional[str] = None) -> List[str]:
    if ref:
        output = git(root, "ls-tree", "-r", "-z", "--name-only", "--end-of-options", ref)
    else:
        output = git(root, "ls-files", "-z", "--cached")
    return sorted({os.fsdecode(raw) for raw in output.split(b"\0") if raw})


def blob_sizes(root: Path, ref: str, paths: Iterable[str] = ()) -> Dict[str, int]:
    """Path -> byte size for regular blobs in `ref` (symlinks count their target length)."""
    args = ["ls-tree", "-r", "-z", "-l", "--end-of-options", ref]
    selected = list(paths)
    if selected:
        args.append("--")
        args.extend(selected)
    sizes: Dict[str, int] = {}
    for entry in git(root, *args).split(b"\0"):
        if not entry or b"\t" not in entry:
            continue
        meta, name = entry.split(b"\t", 1)
        parts = meta.split()
        if len(parts) < 4 or parts[1] != b"blob":
            continue
        try:
            sizes[os.fsdecode(name)] = int(parts[3])
        except ValueError:
            continue
    return sizes


def diff_name_status(root: Path, base: str, head_ref: str) -> List[Tuple[str, str]]:
    """(status letter, path) between two commits, renames split into delete + add."""
    output = git(root, "diff", "--no-renames", "--name-status", "-z", "--end-of-options", base, head_ref)
    items = [os.fsdecode(raw) for raw in output.split(b"\0") if raw]
    return [(items[i][0], items[i + 1]) for i in range(0, len(items) - 1, 2)]


def porcelain_status(root: Path, untracked: str = "normal") -> List[Tuple[str, str]]:
    output = git(root, "status", "--porcelain=v1", "-z", f"--untracked-files={untracked}")
    entries = []
    raw_items = output.split(b"\0")
    index = 0
    while index < len(raw_items):
        raw = raw_items[index]
        index += 1
        if len(raw) < 4:
            continue
        code = raw[:2].decode("ascii", "replace")
        entries.append((code, os.fsdecode(raw[3:])))
        if code[0] in "RC":
            index += 1  # skip the rename source
    return entries


def worktrees(root: Path) -> List[Dict[str, str]]:
    output = text(root, "worktree", "list", "--porcelain") or ""
    found: List[Dict[str, str]] = []
    current: Dict[str, str] = {}
    for line in output.splitlines() + [""]:
        if not line:
            if current:
                found.append(current)
            current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value or "true"
    return found


def _local_branch(root: Path, name: str) -> bool:
    return bool(name) and git(root, "show-ref", "--verify", "--quiet", "refs/heads/" + name, optional=True) is not None


def default_branch(root: Path) -> Optional[str]:
    """origin/HEAD, then init.defaultBranch, then main, then master; None when none exists."""
    remote_head = text(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", optional=True)
    if remote_head:
        return remote_head
    configured = text(root, "config", "--get", "init.defaultBranch", optional=True) or ""
    for name in (configured, "main", "master"):
        if _local_branch(root, name):
            return name
    return None


def worktree_paths(root: Path) -> List[Path]:
    return [Path(item["worktree"]).resolve() for item in worktrees(root) if item.get("worktree")]


def registry(root: Path) -> Dict[str, str]:
    """What a copy must never change in the source repository: worktree registry and shared config."""
    common = common_dir(root)
    digest = hashlib.sha256()
    for name in ("config", "config.worktree"):
        path = common / name
        _frame(digest, name.encode(), path.read_bytes() if path.is_file() else b"<missing>")
    return {"worktree_list": text(root, "worktree", "list", "--porcelain") or "",
            "config_sha256": digest.hexdigest()}


def _frame(digest, tag: bytes, content: bytes) -> None:
    digest.update(tag)
    digest.update(len(content).to_bytes(8, "big"))
    digest.update(content)


def _safe_relative(relative: str) -> PurePosixPath:
    parts = PurePosixPath(relative)
    if parts.is_absolute() or ".." in parts.parts:
        raise AgentReadyError(f"unsafe path in snapshot: {relative}")
    return parts


def fingerprint(root: Path, extra_files: Iterable[Path] = ()) -> str:
    """SHA-256 over HEAD, the index, tracked working-tree edits, the profile and cited evidence.

    Unmodified tracked files are represented by their index blob IDs (from
    `git ls-files -s`); only files Git reports as modified are re-hashed.
    """
    digest = hashlib.sha256()
    _frame(digest, b"version", b"agent-ready-snapshot-v2")
    _frame(digest, b"head", (head(root) or "").encode("ascii"))
    _frame(digest, b"index", git(root, "ls-files", "-s", "-z"))
    modified = git(root, "diff", "--name-only", "-z", "--no-renames")
    for raw in sorted(set(modified.split(b"\0")) - {b""}):
        path = root.joinpath(*_safe_relative(os.fsdecode(raw)).parts)
        _frame(digest, b"modified", raw)
        if path.is_symlink():
            _frame(digest, b"link", os.fsencode(os.readlink(path)))
        elif path.is_file():
            _frame(digest, b"content", hashlib.sha256(path.read_bytes()).digest())
        else:
            _frame(digest, b"missing", b"")
    for extra in sorted({Path(item) for item in extra_files}, key=str):
        _frame(digest, b"evidence", os.fsencode(str(extra)))
        if extra.is_file():
            _frame(digest, b"content", hashlib.sha256(extra.read_bytes()).digest())
        else:
            _frame(digest, b"missing", b"")
    return digest.hexdigest()
