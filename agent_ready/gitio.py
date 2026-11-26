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
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from .errors import AgentReadyError

# Host variables a git subprocess may see. Everything else is dropped, in
# particular every GIT_* variable (GIT_CONFIG_COUNT/KEY/VALUE, GIT_CONFIG_PARAMETERS,
# GIT_DIR, GIT_TEMPLATE_DIR, GIT_SSH_COMMAND, GIT_EXTERNAL_DIFF, ...), which could
# redirect the command, inject config such as core.hooksPath, or run programs.
_ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ", "SYSTEMROOT")
# Every git subprocess runs with hooks pointed at nowhere and fsmonitor off:
# both are executable code that a read-only tool must never start.
NO_HOOKS = "/dev/null"
_FORCED = ("-c", f"core.hooksPath={NO_HOOKS}", "-c", "core.fsmonitor=false")


def git_env() -> Dict[str, str]:
    env = {key: os.environ[key] for key in _ENV_KEEP if key in os.environ}
    env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
    return env


def git(root: Path, *args: str, optional: bool = False, input_bytes: Optional[bytes] = None) -> Optional[bytes]:
    """Run git in `root` with a whitelisted environment, hooks disabled and fsmonitor off."""
    try:
        result = subprocess.run(
            ["git", *_FORCED, "-C", str(root), *args],
            env=git_env(),
            input=input_bytes,
            stdin=None if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        raise AgentReadyError("找不到 git：agent-ready 需要先装好 git") from exc
    if result.returncode:
        if optional:
            return None
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        # Remote URLs can carry credentials; keep only the last diagnostic line.
        raise AgentReadyError(f"git {args[0]} 失败" + (f"：{detail[-1]}" if detail else ""))
    return result.stdout


# One isolated configuration for every git call that builds or changes a copy (r12): no system or global
# config, no line-ending or whitespace rewriting, so the checked-out bytes are the object store's bytes.
COPY_CONFIG = ("-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "core.safecrlf=false",
               "-c", "apply.whitespace=nowarn", "-c", "core.attributesFile=/dev/null")
# Written to a copy's `.git/info/attributes` (highest precedence): no EOL, filter or ident rewriting.
COPY_ATTRIBUTES = "* -text -eol -ident -filter -working-tree-encoding\n"


def run_isolated(root: Path, *args: str, input_bytes: Optional[bytes] = None) -> Tuple[int, bytes, bytes]:
    """git with no system or global config (GIT_CONFIG_NOSYSTEM=1, GIT_CONFIG_GLOBAL=/dev/null), COPY_CONFIG,
    hooks and fsmonitor off: (exit code, stdout, stderr). Nothing in the user's config can change the outcome."""
    env = dict(git_env(), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    try:
        result = subprocess.run(["git", *_FORCED, *COPY_CONFIG, "-C", str(root), *args], env=env, input=input_bytes,
                                stdin=None if input_bytes is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    except OSError as exc:
        raise AgentReadyError("找不到 git：agent-ready 需要先装好 git") from exc
    return result.returncode, result.stdout, result.stderr


def copy_git(root: Path, *args: str, input_bytes: Optional[bytes] = None) -> bytes:
    """`run_isolated`, raising on failure: clone, checkout and diff of a copy and of the patch it gets."""
    code, out, err = run_isolated(root, *args, input_bytes=input_bytes)
    if code:
        detail = err.decode("utf-8", "replace").strip().splitlines()
        raise AgentReadyError(f"git {args[0]} 失败" + (f"：{detail[-1]}" if detail else ""))
    return out


def text(root: Path, *args: str, optional: bool = False) -> Optional[str]:
    output = git(root, *args, optional=optional)
    return None if output is None else output.decode("utf-8", "surrogateescape").strip()


def repo_root(path) -> Path:
    try:
        candidate = Path(path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise AgentReadyError(f"仓库路径不存在：{path}（用 --repo <路径> 指定目标仓库）") from exc
    if not candidate.is_dir():
        raise AgentReadyError(f"仓库路径不是目录：{path}（用 --repo <路径> 指定目标仓库）")
    top = text(candidate, "rev-parse", "--show-toplevel", optional=True)
    if not top:
        raise AgentReadyError(f"{candidate} 不在 Git 仓库里：请在仓库里运行，或用 --repo <仓库路径> 指定")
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


def latest_tags(root: Path) -> List[str]:
    """Latest tag name(s) for Q5 question 1: `git describe --tags --abbrev=0` (and any tag on the same
    commit), falling back to the most recent tag by creatordate when no tag is reachable from HEAD."""
    listed = text(root, "tag", "--list", optional=True) or ""
    if not listed:
        return []
    primary = text(root, "describe", "--tags", "--abbrev=0", optional=True)
    if not primary:
        ordered = [line.strip() for line in (text(root, "tag", "--sort=-creatordate", optional=True) or "").splitlines()
                   if line.strip()]
        primary = ordered[0] if ordered else None
    if not primary:
        return []
    commit = resolve_commit(root, primary)
    if not commit:
        return [primary]
    peers = [line.strip() for line in (text(root, "tag", "--points-at", commit, optional=True) or "").splitlines()
             if line.strip()]
    return [primary] + [name for name in peers if name != primary]


def hooks_dir(root: Path) -> Path:
    """Hook directory Git would use for this worktree.

    Our own calls force core.hooksPath to nowhere, so the configured value is read
    from the config files (every scope except the command line) instead of
    `rev-parse --git-path hooks`. Relative values are relative to the worktree root.
    """
    listed = text(root, "config", "--show-scope", "--get-all", "core.hooksPath", optional=True) or ""
    values = [line.split("\t", 1)[1] for line in listed.splitlines()
              if "\t" in line and line.split("\t", 1)[0] != "command"]
    if values:
        path = Path(values[-1]).expanduser()
        return (path if path.is_absolute() else root / path).resolve()
    return common_dir(root) / "hooks"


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


def changed_tracked_paths(root: Path) -> List[str]:
    """Every path of an uncommitted change to tracked files (index or working tree); renames and copies give
    both the new and the source path (SPEC §2.5.8, F1)."""
    output = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=no")
    paths: List[str] = []
    raw_items = output.split(b"\0")
    index = 0
    while index < len(raw_items):
        raw = raw_items[index]
        index += 1
        if len(raw) < 4:
            continue
        paths.append(os.fsdecode(raw[3:]))
        if raw[:1] in (b"R", b"C") and index < len(raw_items):
            paths.append(os.fsdecode(raw_items[index]))
            index += 1
    return sorted(set(paths))


def parse_worktrees(output: str) -> List[Dict[str, str]]:
    """Entries of `git worktree list --porcelain` output."""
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


def worktrees(root: Path) -> List[Dict[str, str]]:
    return parse_worktrees(text(root, "worktree", "list", "--porcelain") or "")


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


def object_id(root: Path, rev: str, path: str) -> Optional[str]:
    """Object id of `path` (file or directory) in commit `rev`; None when it does not exist there (F5)."""
    return text(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}:{path}", optional=True) or None


def config_mentions(root: Path, needle: str) -> bool:
    """True when the shared config (or config.worktree) contains `needle`, e.g. a copy's directory (F2)."""
    common = common_dir(root)
    for name in ("config", "config.worktree"):
        path = common / name
        if path.is_file() and os.fsencode(needle) in path.read_bytes():
            return True
    return False


def _frame(digest, tag: bytes, content: bytes) -> None:
    digest.update(tag)
    digest.update(len(content).to_bytes(8, "big"))
    digest.update(content)


def _safe_relative(relative: str) -> PurePosixPath:
    parts = PurePosixPath(relative)
    if parts.is_absolute() or ".." in parts.parts:
        raise AgentReadyError(f"快照里有不安全的路径：{relative}")
    return parts


def evidence_name(root: Path, path: Path, outside_name: str) -> str:
    """Repository-relative name for files inside the checkout, a logical name otherwise."""
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return outside_name


def fingerprint(root: Path, extra_files: Iterable[Tuple[str, Path]] = (),
                values: Iterable[Tuple[str, bytes]] = (), keep: Optional[Callable[[str], bool]] = None,
                with_head: bool = True) -> str:
    """SHA-256 over HEAD, the index, tracked working-tree edits and named evidence files.

    Unmodified tracked files are represented by their index blob IDs (from
    `git ls-files -s`); only files Git reports as modified are re-hashed. Evidence
    files are framed by name (repo-relative or logical) and content hash, never by
    absolute path, so two checkouts of the same state give the same value.
    """
    digest = hashlib.sha256()
    _frame(digest, b"version", b"agent-ready-snapshot-v2" if keep is None else b"agent-ready-snapshot-v2-scoped")
    if with_head:
        _frame(digest, b"head", (head(root) or "").encode("ascii"))
    index = git(root, "ls-files", "-s", "-z")
    if keep is not None:
        # `<mode> <object> <stage>\t<path>`: only entries on the kept paths (SPEC §2.5.9, F1).
        index = b"".join(entry + b"\0" for entry in index.split(b"\0")
                         if entry and keep(os.fsdecode(entry.partition(b"\t")[2])))
    _frame(digest, b"index", index)
    modified = git(root, "diff", "--name-only", "-z", "--no-renames")
    for raw in sorted(set(modified.split(b"\0")) - {b""}):
        if keep is not None and not keep(os.fsdecode(raw)):
            continue
        path = root.joinpath(*_safe_relative(os.fsdecode(raw)).parts)
        _frame(digest, b"modified", raw)
        if path.is_symlink():
            _frame(digest, b"link", os.fsencode(os.readlink(path)))
        elif path.is_file():
            _frame(digest, b"content", hashlib.sha256(path.read_bytes()).digest())
        else:
            _frame(digest, b"missing", b"")
    for name, extra in sorted({(name, Path(item)) for name, item in extra_files}, key=lambda pair: pair[0]):
        _frame(digest, b"evidence", name.encode("utf-8", "surrogateescape"))
        if extra.is_file():
            _frame(digest, b"content", hashlib.sha256(extra.read_bytes()).digest())
        else:
            _frame(digest, b"missing", b"")
    for name, value in sorted(values, key=lambda pair: pair[0]):
        _frame(digest, b"value", name.encode("utf-8", "surrogateescape"))
        _frame(digest, b"content", value)
    return digest.hexdigest()
