"""`verify`: run a component's judge in a standalone copy and issue a receipt (SPEC §2.5, §7.1).

Copies are `git clone --shared --no-checkout` clones outside every worktree of
the repository, with their own Git config and no registration in the source
(§2.5.1, v0.8.1). The run gets a fixed baseline environment; host variables
pass only when declared in `judge.env`. After cleanup the copy directory must
be gone and nothing of the copy may stay registered in the source (worktree
entries or config naming the copy's directory), otherwise the command fails
and the receipt says so; other changes to the source during the run (HEAD
moves, unrelated worktrees, config edits) are recorded as environment changes,
not as a cleanup failure (SPEC §2.5.1, F2).

Also the manual injection flow `verify --inject <defect-event-id>`: build
"pre-fix product + current tests" from the defect's `fix`, run only that
defect's regression case and decide whether it was stopped (§2.5.3).
"""

from __future__ import annotations

import configparser
import copy
import functools
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from . import gitio
from .errors import AgentReadyError
from .docs import pointer_digest
from .ledger import apply_corrections, evidence_checker, ledger_path, parse_fix, read_events
from .passlist import function_of, parse_output, path_of, strip_ansi
from .profile import DEFAULT_TIER, PROFILE_RELATIVE, Profile, _is_todo, normalize_relative, split_pointer
from .runner import run_shell
from .state import (atomic_write, ensure_outside, format_time, json_text, new_id, open_write, parse_time,
                    read_json, repo_state_dir, state_subdir, utc_now, write_file)

RECEIPT_SCHEMA = 2
BASELINE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
ISOLATED = ("HOME", "TMPDIR")
CASE_ENV = "AGENT_READY_CASE"
RERUN_FLAGS = ("--reruns", "--reruns-delay", "--only-rerun", "--rerun-except", "--count", "--repeat-scope",
               "--flake-finder", "--flake-runs", "--force-flaky", "--max-runs", "--retries", "--retry")
_RERUN = re.compile(r"(?<![\w-])(" + "|".join(re.escape(f) for f in RERUN_FLAGS) + r")(?=[=\s'\"]|$)")
_RERUN_PLUGIN = re.compile(r"-p\s*(rerunfailures|flaky|pytest_rerunfailures)\b")
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testing"}
_TEST_FILE = re.compile(r"(^test_.*|.*_test\.\w+$|.*\.test\.\w+$|.*_spec\.\w+$|.*\.spec\.\w+$|^conftest\.py$)")
_UNCERTAIN = re.compile(r"test|spec|fixture|mock|stub|fake", re.I)
UNSAFE_REASON = "未确认副本安全"


def is_test_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    if not parts:
        return False
    return any(part in _TEST_DIRS for part in parts[:-1]) or bool(_TEST_FILE.match(parts[-1]))


def classify_path(path: str, case_file: str) -> str:
    """'test' (keep current), 'product' (revert) or 'uncertain' (pending), by exclusion (ambiguity 8)."""
    if normalize_relative(path) == case_file or is_test_path(path):
        return "test"
    if _UNCERTAIN.search(path):
        return "uncertain"
    return "product"


def judge_configured(judge: Optional[dict]) -> bool:
    return isinstance(judge, dict) and isinstance(judge.get("cmd"), str) and bool(judge["cmd"].strip()) \
        and not _is_todo(judge["cmd"]) and not judge["cmd"].strip().startswith("<")


def judge_key(judge: dict) -> str:
    material = {k: judge.get(k) for k in ("cmd", "timeout_s", "setup_cmd", "env")}
    for key in ("defer_exit", "inputs"):
        if judge.get(key):
            material[key] = judge[key]  # only when set: receipts of older profiles keep their key
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()


@functools.lru_cache(maxsize=1)
def baseline_lang() -> str:
    try:
        listed = subprocess.run(["locale", "-a"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=False).stdout.decode("utf-8", "replace")
    except OSError:
        return "C.UTF-8"
    names = {line.strip().lower().replace("-", "") for line in listed.splitlines()}
    return "C.UTF-8" if "c.utf8" in names else "en_US.UTF-8"


def stable_env(judge: dict) -> Tuple[Dict[str, str], List[str]]:
    """Baseline plus declared host variables (no isolated paths). Returns (env, missing names)."""
    env = {"PATH": BASELINE_PATH, "LANG": baseline_lang()}
    missing = []
    for name in judge.get("env") or []:
        if name not in os.environ:
            missing.append(name)
        elif name == "PATH":
            env["PATH"] = os.environ["PATH"] + ":" + BASELINE_PATH
        else:
            env[name] = os.environ[name]
    return env, missing


def env_record(judge: dict, extra: Optional[Dict[str, str]] = None) -> dict:
    env, missing = stable_env(judge)
    env.update(extra or {})
    return {"names": sorted(set(env) | set(ISOLATED)),
            "value_sha256": {name: _sha(value) for name, value in sorted(env.items())},
            "isolated": list(ISOLATED), "declared": list(judge.get("env") or []), "missing": missing}


def env_fingerprint(record) -> str:
    values = record.get("value_sha256") if isinstance(record, dict) else None
    return _sha(json.dumps(values if isinstance(values, dict) else {}, sort_keys=True))


def code_snapshot(root: Path, profile: Profile) -> str:
    """HEAD, index, tracked edits and the profile (what a verify receipt is bound to)."""
    return gitio.fingerprint(root, [(gitio.evidence_name(root, profile.path, "profile"), profile.path)])


SNAPSHOT_SCOPE = "components"
INPUTS_SCOPE = "inputs"


def uncovered_paths(paths: List[str], inputs: List[str]) -> List[str]:
    """Component paths that no `judge.inputs` entry equals or contains (a2 item 3: the validate reminder)."""
    found = []
    for item in paths:
        path = normalize_relative(item).rstrip("/")
        if not any(path == entry.rstrip("/") or path.startswith(entry.rstrip("/") + "/") or entry.rstrip("/") in ("", ".")
                   for entry in inputs):
            found.append(item)
    return found


def judge_inputs(judge: Optional[dict]) -> List[str]:
    """`judge.inputs`, normalized (SPEC §2.5.11, F5); [] when the tier registers none."""
    items = judge.get("inputs") if isinstance(judge, dict) else None
    return [normalize_relative(item) for item in items if isinstance(item, str)] if isinstance(items, list) else []


def _under_any(path: str, prefixes: List[str]) -> bool:
    path = normalize_relative(path)
    return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


def inputs_digest(root: Path, profile: Profile, cid: str, tier: str, inputs: List[str],
                  rev: str = "HEAD") -> Tuple[Optional[str], List[str]]:
    """(fingerprint, missing paths) of a tier's inputs in `rev` (SPEC §2.5.11): each path's object id, the index
    entries and tracked edits on those paths, and the profile; bound to the component and tier. A missing path
    gives no fingerprint: it never counts as unchanged."""
    digest = hashlib.sha256()
    missing = []
    for part in (b"agent-ready-inputs-v1", cid.encode("utf-8"), tier.encode("utf-8")):
        digest.update(len(part).to_bytes(8, "big") + part)
    for path in sorted(set(inputs)):
        oid = gitio.object_id(root, rev, path)
        if oid is None:
            missing.append(path)
            continue
        for part in (path.encode("utf-8", "surrogateescape"), oid.encode("ascii")):
            digest.update(len(part).to_bytes(8, "big") + part)
    if missing:
        return None, missing
    rest = gitio.fingerprint(root, [(gitio.evidence_name(root, profile.path, "profile"), profile.path)],
                             keep=lambda path: _under_any(path, inputs), with_head=False)
    digest.update(rest.encode("ascii"))
    return digest.hexdigest(), []


def related_path(profile: Profile, cid: str, path: str) -> bool:
    """A path whose uncommitted change bears on a verify of `cid`: inside `cid` or any product component (F1)."""
    owner = profile.owner(path)
    return owner == cid or (owner is not None and profile.components[owner].get("product") is True)


_SCOPED_CACHE: Dict[tuple, str] = {}


def scoped_snapshot(root: Path, profile: Profile, cid: str) -> str:
    """HEAD plus the index entries and tracked edits on `cid` and the product components, plus the profile
    (SPEC §2.5.9): edits on unrelated paths do not void the receipt. Cached per command."""
    key = (str(root), cid, id(profile))
    if key not in _SCOPED_CACHE:
        _SCOPED_CACHE[key] = gitio.fingerprint(
            root, [(gitio.evidence_name(root, profile.path, "profile"), profile.path)],
            keep=lambda path: related_path(profile, cid, path))
    return _SCOPED_CACHE[key]


def split_changes(root: Path, profile: Profile, cid: str, inputs: Optional[List[str]] = None) -> Tuple[List[str], List[str]]:
    """(related, unrelated) uncommitted tracked paths for a verify of `cid` (SPEC §2.5.8, §2.5.11): related when
    inside `cid`, a product component or the tier's inputs; the profile is left out."""
    related, unrelated = [], []
    for path in gitio.changed_tracked_paths(root):
        if normalize_relative(path) == PROFILE_RELATIVE:
            continue
        hit = related_path(profile, cid, path) or _under_any(path, inputs or [])
        (related if hit else unrelated).append(path)
    return related, unrelated


_FAIL_SIGN = re.compile(r"^(?:FAIL|ERROR|FAILED|SUBFAILED(?:\[[^\]]*\])?)(?:\s|:|$)"
                        r"|\s(?:FAILED|ERROR)(?:\s|\[|:|$)"
                        r"|(?<![\w.-])[1-9][0-9]* (?:failed|failing|errors?)\b")  # `N failing`: mocha (a2 item 1)


def defer_blockers(text: str, result: dict) -> List[str]:
    """Signs of failure in a judge run; any one of them means a defer exit code does not apply (SPEC §2.5.7)."""
    reasons = []
    for key, word in (("failed", "失败"), ("errors", "错误"), ("conflicting", "冲突"), ("ambiguous", "拆不出唯一结果")):
        if result.get(key):
            reasons.append(f"解析出{word}的用例")
    counts = result.get("final_counts") or {}
    if any(value for key, value in counts.items() if "fail" in key or "error" in key):
        reasons.append("计数行里有失败或错误")
    for number, line in enumerate(strip_ansi(text).splitlines(), 1):
        if _FAIL_SIGN.search(line.strip()):
            reasons.append(f"第 {number} 行像失败行：{line.strip()[:120]}")
            break
    return reasons


def deferred_code(judge: dict, run: dict) -> Optional[int]:
    """The run's exit code when it is one of the tier's `defer_exit` codes and the run did not time out."""
    codes = judge.get("defer_exit") if isinstance(judge, dict) else None
    code = run.get("exit_code")
    if isinstance(codes, list) and not run.get("timed_out") and isinstance(code, int) and code != 0 and code in codes:
        return code
    return None


# ---------------------------------------------------------------- negative controls

def _read_dir(directory: Path):
    def read(name: str) -> Optional[str]:
        path = directory / name
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
    return read


def _read_commit(root: Path, commit: str):
    def read(name: str) -> Optional[str]:
        blob = gitio.git(root, "cat-file", "-p", f"{commit}:{name}", optional=True)
        return None if blob is None else blob.decode("utf-8", "replace")
    return read


def _pytest_addopts(read) -> List[Tuple[str, str]]:
    found = []
    for name, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        content = read(name)
        if content is not None:
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read_string(content)
            except configparser.Error:
                continue
            if parser.has_option(section, "addopts"):
                found.append((name, parser.get(section, "addopts")))
    content = read("pyproject.toml")
    if content is not None:
        match = re.search(r"^\[tool\.pytest\.ini_options\]\s*$(.*?)(?=^\[|\Z)", content, re.M | re.S)
        if match:
            found.append(("pyproject.toml [tool.pytest.ini_options]", match.group(1)))
    return found


def rerun_findings(judge: dict, copy: Optional[Path], read=None) -> List[str]:
    findings = []
    for field in ("cmd", "setup_cmd"):
        value = judge.get(field) or ""
        hits = sorted(set(_RERUN.findall(value)) | set(_RERUN_PLUGIN.findall(value)))
        if hits:
            findings.append(f"judge.{field} 带失败重跑参数 {', '.join(hits)}（把不稳定藏起来）")
    if read is None and copy is not None:
        read = _read_dir(copy)
    if read is not None:
        for name, text in _pytest_addopts(read):
            hits = sorted(set(_RERUN.findall(text)) | set(_RERUN_PLUGIN.findall(text)))
            if hits:
                findings.append(f"{name} 的 pytest 配置带失败重跑参数 {', '.join(hits)}（把不稳定藏起来）")
    return findings


_UT_PREFIX = re.compile(r"^(.*?)\s-m\s+unittest\b")
_UT_START = re.compile(r"(?:^|\s)(?:-s|--start-directory)(?:\s+|=)(\S+)")
_UT_PATTERN = re.compile(r"(?:^|\s)(?:-p|--pattern)(?:\s+|=)(\S+)")
_UT_POSITIONAL = re.compile(r"\bunittest\s+discover\s+([^-\s]\S*)")


def unittest_hint(root: Optional[Path], commit: Optional[str], cmd: str) -> str:
    """A rewrite that works for this directory (SPEC §7.5 item 1, a2 item 4): `-t .` only when the discover
    start directory has `__init__.py`; without one `-t .` fails ("Start directory is not importable"), so the
    hint lists the files instead (the module name then carries the directory). A wrapper script and a root start
    directory get their own hint (v0.8.6): no command that cannot help, no `__init__.py` for `.`."""
    cmd = (cmd or "").strip()
    if not _UT_PREFIX.match(cmd):
        # A wrapper script (`sh judge.sh`): the start directory is not visible here (v0.8.6).
        return ("裁判是包装脚本（judge.cmd 里没有 -m unittest），这里看不到 discover 的起点："
                "在包装脚本里用 -v 跑 unittest，输出原样打出来；模块名要对得上文件——起点目录有 __init__.py 就加 -t .，"
                "没有就直接列出测试文件；或改名避免重名，然后重跑 verify")
    prefix_match = _UT_PREFIX.match(cmd)
    prefix = prefix_match.group(1).strip() if prefix_match and prefix_match.group(1).strip() else "python3"
    start_match = _UT_START.search(cmd) or _UT_POSITIONAL.search(cmd)
    start = normalize_relative(start_match.group(1).strip("'\"")) if start_match else "."
    start = "" if start in (".", "") else start.rstrip("/")
    pattern_match = _UT_PATTERN.search(cmd)
    pattern = pattern_match.group(1).strip("'\"") if pattern_match else "test*.py"
    if not start:
        # The repository root: module names already start there; -t . or an __init__.py change nothing (v0.8.6).
        return ("discover 的起点是仓库根 .，模块名本来就从仓库根算，加 -t . 或补 __init__.py 都改变不了它；"
                "对不上多半是有同名文件（以这个路径结尾的已跟踪文件不止一个）或测试文件没有提交：改名或提交后重跑 verify")
    init = f"{start}/__init__.py"
    shown = start
    has_init = bool(root and commit) and init in _tracked_py(root, commit)
    if has_init:
        return (f"discover 的起点 {shown} 有 __init__.py：加 -t . 让模块名从仓库根算、带上目录，"
                f"例如 `{cmd} -t .`；或改名避免重名，然后重跑 verify")
    listed = f"{start}/{pattern}"
    return (f"discover 的起点 {shown} 没有 __init__.py，加 -t . 会报 Start directory is not importable。"
            f"改成直接列出文件，模块名就带上目录：`{prefix} -m unittest -v {listed}`"
            f"（子目录里的测试也要列上）；或者给 {shown} 补上 __init__.py 再加 -t .；或改名避免重名，然后重跑 verify")


def output_findings(profile: Profile, cid: str, parsed: dict, root: Optional[Path] = None,
                    commit: Optional[str] = None, cmd: str = "") -> Tuple[List[dict], List[Tuple[str, str]]]:
    """Blacklist hits visible in a judge run (§2.6.4, §8.5); also pending (reason, how) items."""
    findings: List[dict] = []
    pending: List[Tuple[str, str]] = []
    passed = parsed["passed"]
    if parsed["protocol"] != "unknown" and not passed and not parsed.get("failed") and not parsed.get("errors") \
            and not parsed.get("names_missing") and not parsed.get("unmapped"):
        findings.append({"q": "Q3", "blacklist": True, "text": "裁判输出 0 个通过用例（等于没查）"})
    passed_count = (parsed.get("final_counts") or {}).get("passed", 0) if parsed.get("names_missing") else len(passed)
    if parsed["skipped_count"] > passed_count:
        findings.append({"q": "Q3", "blacklist": True,
                         "text": f"大量 skip：跳过 {parsed['skipped_count']} 个，多于通过的 {passed_count} 个"})
    component = profile.components[cid]
    if component.get("product") and passed:
        located = [path_of(name) for name in passed if path_of(name)]
        if not located:
            pending.append(("用例名不带路径，查不了是否只跑了组件路径以外的测试",
                            "让裁判输出 `路径::用例` 形式的名字后重跑 verify"))
        elif not any(profile.inside_component(cid, path) for path in located):
            findings.append({"q": "Q3", "blacklist": True,
                             "text": "产品组件的裁判只跑了组件路径以外的测试（拿别处的测试冒充产品行为验收）"})
    if parsed.get("ambiguous"):
        lines = "；".join(entry["line"] for entry in parsed["ambiguous"][:3])
        if parsed["protocol"] == "unittest":
            pending.append((f"unittest 有用例认不出结果，既不算通过也不算失败：{lines}",
                            "确认 judge.cmd 带 -v，测试自己的输出不要和结果行混在一行，然后重跑 verify"))
        else:
            pending.append((f"pytest 摘要里有用例名拆不出唯一结果，既不算通过也不算失败：{lines}",
                            "加 -v，或保留失败详情（不要 --tb=no）后重跑 verify"))
    for entry in parsed.get("unmapped") or []:
        found = "一个都没找到" if not entry["matches"] else f"找到 {entry['matches']} 个"
        pending.append((f"unittest 的模块 {entry['module']} 对不上已跟踪的 .py 文件（{found}），它的用例不算通过",
                        unittest_hint(root, commit, cmd)))
    if parsed.get("conflicting"):
        findings.append({"q": "Q3", "blacklist": False,
                         "text": f"同一用例报了两种结果，不算通过：{', '.join(parsed['conflicting'][:5])}"})
    return findings, pending


# ---------------------------------------------------------------- copies

class Copy:
    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.repo = run_dir / "repo"
        self.home = run_dir / "home"
        self.tmp = run_dir / "tmp"


def copy_base(root: Path, work_root: Optional[Path]) -> Path:
    return ensure_outside(root, Path(work_root or tempfile.gettempdir()), "副本位置")


def make_copy(root: Path, commit: str, work_root: Optional[Path]) -> Copy:
    base = copy_base(root, work_root)
    base.mkdir(parents=True, exist_ok=True)
    copy = Copy(Path(tempfile.mkdtemp(prefix="agent-ready-run-", dir=str(base))).resolve())
    template = copy.run_dir / "template"
    for directory in (copy.home, copy.tmp, template):
        directory.mkdir()
    try:
        gitio.copy_git(copy.run_dir, "clone", "--shared", "--no-checkout", "--quiet", f"--template={template}",
                       str(root), str(copy.repo))
        info = copy.repo / ".git" / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "attributes").write_text(gitio.COPY_ATTRIBUTES, encoding="utf-8")  # bytes as in the object store
        gitio.copy_git(copy.repo, "-c", f"core.hooksPath={template}", "checkout", "--quiet", "--detach", commit)
    except AgentReadyError:
        shutil.rmtree(copy.run_dir, ignore_errors=True)
        raise
    shutil.rmtree(template, ignore_errors=True)
    return copy


def _make_writable(top: Path) -> None:
    """Give the owner rwx on every directory under `top` (symlinks are never followed)."""
    for current, dirs, _ in os.walk(top, topdown=True, followlinks=False):
        for name in [""] + dirs:
            path = os.path.join(current, name) if name else current
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                try:
                    os.chmod(path, stat.S_IMODE(info.st_mode) | stat.S_IRWXU)
                except OSError:
                    pass


def _inside(path: str, directory: Path) -> bool:
    """`path` is `directory` or lies below it, as written or after resolving symlinks."""
    top = str(directory)
    candidates = {path}
    try:
        candidates.add(str(Path(path).resolve()))
    except (OSError, RuntimeError):
        pass
    return any(item == top or item.startswith(top + os.sep) for item in candidates)


def registry_changes(before: Dict[str, str], after: Dict[str, str], run_dir: Path) -> Tuple[List[str], List[str]]:
    """(problems, environment changes) between two registry readings around one copy (SPEC §2.5.1, F2).

    Only registrations pointing into the copy's own directory are the copy's doing; HEAD or branch moves,
    other worktrees added or removed, and config edits that do not name the copy are someone else's.
    """
    problems: List[str] = []
    changes: List[str] = []
    old = {entry.get("worktree", ""): entry for entry in gitio.parse_worktrees(before.get("worktree_list") or "")}
    new = {entry.get("worktree", ""): entry for entry in gitio.parse_worktrees(after.get("worktree_list") or "")}
    for path in sorted(set(new) - set(old)):
        if _inside(path, run_dir):
            problems.append(f"源仓库里留下了指向副本目录的 worktree 登记：{path}")
        else:
            changes.append(f"多了和副本无关的 worktree：{path}")
    for path in sorted(set(old) - set(new)):
        changes.append(f"少了和副本无关的 worktree：{path}")
    for path in sorted(set(old) & set(new)):
        was, now = old[path], new[path]
        if was.get("HEAD") != now.get("HEAD"):
            changes.append(f"worktree {path} 的 HEAD 变了：{(was.get('HEAD') or '')[:12]} → {(now.get('HEAD') or '')[:12]}")
        if was.get("branch") != now.get("branch"):
            changes.append(f"worktree {path} 的分支变了：{was.get('branch') or '（分离）'} → {now.get('branch') or '（分离）'}")
        other = sorted(key for key in set(was) | set(now) if key not in ("worktree", "HEAD", "branch")
                       and was.get(key) != now.get(key))
        if other:
            changes.append(f"worktree {path} 的登记状态变了：{', '.join(other)}")
    return problems, changes


def remove_copy(root: Path, copy: Copy, before: Dict[str, str]) -> dict:
    problems: List[str] = []
    try:
        shutil.rmtree(copy.run_dir)
    except OSError:
        # The judge may have left read-only directories; make them writable and retry once.
        _make_writable(copy.run_dir)
        try:
            shutil.rmtree(copy.run_dir)
        except OSError as exc:
            problems.append(f"副本删不掉：{exc.__class__.__name__}: {exc}")
    if copy.run_dir.exists():
        problems.append(f"副本目录还在：{copy.run_dir}")
    after = gitio.registry(root)
    changes: List[str] = []
    if after["worktree_list"] != before["worktree_list"]:
        mine, theirs = registry_changes(before, after, copy.run_dir)
        problems.extend(mine)
        changes.extend(theirs)
    if after["config_sha256"] != before["config_sha256"]:
        if gitio.config_mentions(root, str(copy.run_dir)):
            problems.append("源仓库的 .git/config 里写进了副本目录的路径")
        else:
            changes.append("源仓库的 .git/config 有和副本无关的改动")
    return {"run_dir": str(copy.run_dir), "ok": not problems, "problems": problems,
            "environment_changes": changes, "registry_before": before, "registry_after": after}


def run_env(copy: Copy, judge: dict, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env, _ = stable_env(judge)
    env.update({"HOME": str(copy.home), "TMPDIR": str(copy.tmp)})
    env.update(extra or {})
    return env


# ---------------------------------------------------------------- receipts

def receipts_dir(root: Path) -> Path:
    return state_subdir(root, "receipts")


_RECEIPT_TYPES = (("id", str), ("kind", str), ("schema", int), ("created_ns", int), ("created_at", str),
                  ("component", str), ("outcome", str), ("findings", list), ("pending", list),
                  ("environment", dict), ("judge", dict), ("prefix", dict), ("current_run", dict),
                  ("construction", dict), ("evidence", dict), ("result", dict), ("cleanup", dict), ("tier", str))


def receipt_type_problems(receipt: dict) -> List[str]:
    """Fields every reader relies on, by type (r14): a receipt that fails is void, with the reason."""
    problems = [f"{key} 应为 {kind.__name__}" for key, kind in _RECEIPT_TYPES
                if key in receipt and (not isinstance(receipt[key], kind) or isinstance(receipt[key], bool))]
    problems.extend(f"{key} 缺了" for key in ("id", "kind", "created_ns") if key not in receipt)
    for key in ("findings", "pending"):
        if isinstance(receipt.get(key), list) and not all(isinstance(item, dict) for item in receipt[key]):
            problems.append(f"{key} 的每一项应为对象")
    for key in ("run", "setup"):
        entry = receipt.get(key)
        if entry is not None and not isinstance(entry, dict):
            problems.append(f"{key} 应为对象")
    return problems


def load_receipts(root: Path, problems: Optional[List[str]] = None) -> List[dict]:
    """Receipts in the state directory, oldest first. Unreadable or wrongly typed ones are left out and, when
    `problems` is given, listed there with the reason (r14: a bad receipt is void, never a crash)."""
    directory = repo_state_dir(root, create=False) / "receipts"
    if not directory.is_dir():
        return []
    receipts = []
    for path in sorted(directory.glob("*.json")):
        if "." in path.stem:  # `<receipt>-prefix.construction.json` and friends are facts, not receipts
            continue
        try:
            receipt = read_json(path)
        except AgentReadyError as exc:
            if problems is not None:
                problems.append(f"收据 {path.name} 读不了，按作废处理：{exc}")
            continue
        wrong = receipt_type_problems(receipt)
        if wrong:
            if problems is not None:
                problems.append(f"收据 {path.name} 字段类型不对，按作废处理：{'；'.join(wrong)}")
            continue
        receipts.append(receipt)
    receipts.sort(key=lambda r: (r["created_ns"], r.get("created_at") or "", r["id"]))
    return receipts


def _store(root: Path, receipt: dict) -> Path:
    path = receipts_dir(root) / f"{receipt['id']}.json"
    atomic_write(root, path, json_text(receipt))
    return path


def _base_receipt(root: Path, profile: Profile, cid: str, kind: str, commit: str, tier: str = DEFAULT_TIER) -> dict:
    judge = profile.judge(cid, tier) or {}
    return {
        "schema": RECEIPT_SCHEMA,
        "id": new_id("rc-"),
        "kind": kind,
        "created_at": format_time(utc_now()),
        "created_ns": time.time_ns(),
        "component": cid,
        "commit": commit,
        "snapshot": code_snapshot(root, profile),
        "worktree_dirty": bool(gitio.porcelain_status(root, "no")),
        "judge_key": judge_key(judge),
        "judge": {k: judge.get(k) for k in ("cmd", "timeout_s", "setup_cmd", "env", "gaps")},
        "safe_in_copy": judge.get("safe_in_copy") is True,
        "entry": judge.get("cmd"),
        "environment": env_record(judge),
        "tools": {"git": gitio.text(root, "--version", optional=True) or "", "python": sys.version.split()[0],
                  "platform": platform.platform()},
        "findings": [],
        "pending": [],
    }


def _add_pending(receipt: dict, reason: str, how: str) -> None:
    receipt.setdefault("pending", []).append({"reason": reason, "how": how})


def _preflight(profile: Profile, cid: str, tier: str = DEFAULT_TIER) -> Optional[Tuple[str, str]]:
    judge = profile.judge(cid, tier) or {}
    if judge.get("safe_in_copy") is not True:
        return (UNSAFE_REASON, "主人核对裁判和 git 操作的读写、对外访问符合 §2.6 后，"
                               "把 judge.safe_in_copy 设为 true 再跑 verify")
    _, missing = stable_env(judge)
    if missing:
        return (f"缺环境变量 {', '.join(missing)}", "设置这些变量后重跑 verify")
    return None


LOG_TOOL = "agent-ready"


def split_log(data: bytes) -> Tuple[Optional[dict], bytes]:
    """(header, output) of a log the tool wrote: the first line is a JSON header with `tool: agent-ready`."""
    head, _, body = data.partition(b"\n")
    try:
        header = json.loads(head.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, data
    return (header, body) if isinstance(header, dict) and header.get("tool") == LOG_TOOL else (None, data)


def _stamp_log(root: Path, path: Path, stage: str, command: str, result, identity: dict) -> Tuple[dict, bytes]:
    """Put the run's own facts (stage, command, exit code, timeout, time, whose run) in a JSON header line at
    the top of its log, inside the hash (r13), and return the receipt entry and the raw output."""
    output = path.read_bytes()
    header = dict(identity, tool=LOG_TOOL, stage=stage, command=command, exit_code=result.exit_code,
                  timed_out=result.timed_out, elapsed_s=result.elapsed_s)
    data = json.dumps(header, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n" + output
    write_file(root, path, data, mode="atomic")
    return {"exit_code": result.exit_code, "timed_out": result.timed_out, "elapsed_s": result.elapsed_s,
            "log": str(path), "log_sha256": hashlib.sha256(data).hexdigest()}, output


def _write_fact(root: Path, path: Path, key: str, value, identity: dict) -> None:
    """A tool-written JSON fact file (construction or cleanup of one run), carrying whose run it is."""
    write_file(root, path, json_text(dict(identity, tool=LOG_TOOL, **{key: value})).encode("utf-8"), mode="atomic")


def _run_in_copy(root: Path, copy: Copy, judge: dict, env: Dict[str, str], log_stem: str,
                 identity: Optional[dict] = None) -> dict:
    """Run setup_cmd then judge.cmd in the copy; logs are `<state>/receipts/<log_stem>.{setup,judge}.log`."""
    identity = identity or {}
    timeout = judge["timeout_s"]
    record: Dict[str, object] = {"setup": None, "passed_names": sorted(set(env) | {"PWD"})}  # runner adds PWD
    setup_cmd = (judge.get("setup_cmd") or "").strip()
    if setup_cmd:
        setup = run_shell(setup_cmd, copy.repo, env, timeout, receipts_dir(root) / f"{log_stem}.setup.log",
                          open_log=lambda path: open_write(root, path))
        record["setup"], _ = _stamp_log(root, setup.log, "setup", setup_cmd, setup, identity)
        if setup.exit_code != 0:
            return record
    run = run_shell(judge["cmd"], copy.repo, env, timeout, receipts_dir(root) / f"{log_stem}.judge.log",
                    open_log=lambda path: open_write(root, path))
    record["run"], output = _stamp_log(root, run.log, "judge", judge["cmd"], run, identity)
    record["_text"] = output.decode("utf-8", "replace")
    record["result"] = parsed_text(record["_text"], record["run"]["log_sha256"])
    return record


def _missing_cases(root: Path, commit: str, names: List[str]) -> List[str]:
    """Path-bearing names whose file or function does not exist in the candidate commit."""
    cache: Dict[str, Optional[str]] = {}
    missing = []
    for name in names:
        path = path_of(name)
        if not path:
            continue
        if path not in cache:
            blob = gitio.git(root, "cat-file", "-p", f"{commit}:{path}", optional=True)
            cache[path] = None if blob is None else blob.decode("utf-8", "replace")
        content = cache[path]
        function = function_of(name)
        if content is None or (function and function not in content):
            missing.append(name)
    return missing


RESULT_KEYS = ("protocol", "passed", "failed", "errors", "skipped", "skipped_count", "other", "conflicting",
               "collected", "final_counts", "problems", "parse_errors", "names_missing", "not_in_code", "ambiguous",
               "unmapped")

_PY_FILES: Dict[tuple, List[str]] = {}


def _tracked_py(root: Path, commit: str) -> List[str]:
    key = (str(root), commit)
    if key not in _PY_FILES:
        listing = gitio.git(root, "ls-tree", "-r", "-z", "--name-only", commit, optional=True) or b""
        _PY_FILES[key] = [os.fsdecode(raw) for raw in listing.split(b"\0") if raw.endswith(b".py")]
    return _PY_FILES[key]


def map_unittest_names(root: Path, commit: str, result: dict) -> None:
    """`module.Class.method` -> `path.py::Class::method` by the tracked file whose path ends with the module path
    (SPEC §7.5). A module matching no file or several is listed in `unmapped`; its tests never count as passed."""
    files = _tracked_py(root, commit)
    mapping: Dict[str, Optional[str]] = {}
    unmapped: Dict[str, int] = {}
    names = set(result["passed"]) | set(result["failed"]) | set(result["errors"]) | set(result["skipped"]) \
        | set(result["other"]) | set(result["conflicting"]) | set((result.get("collected") or {}).get("names") or [])
    for name in sorted(names):
        module, _, rest = name.rpartition(".")
        module, _, cls = module.rpartition(".")
        if not module:
            mapping[name] = None
            unmapped[name] = 0
            continue
        tail = module.replace(".", "/") + ".py"
        hits = [f for f in files if f == tail or f.endswith("/" + tail)]
        if len(hits) == 1:
            mapping[name] = f"{hits[0]}::{cls}::{rest}"
        else:
            mapping[name] = None
            unmapped[module] = len(hits)

    def mapped(names):
        return [mapping[n] for n in names if mapping.get(n)]
    result["passed"] = mapped(result["passed"])
    result["failed"] = {mapping.get(n) or n: v for n, v in result["failed"].items()}
    for key in ("errors", "skipped", "other", "conflicting"):
        result[key] = sorted(mapping.get(n) or n for n in result[key])
    if (result.get("collected") or {}).get("names") is not None:
        result["collected"]["names"] = sorted(mapping.get(n) or n for n in result["collected"]["names"])
    result["unmapped"] = [{"module": module, "matches": count} for module, count in sorted(unmapped.items())]


def structured_result(root: Path, commit: str, text: str, digest: Optional[str] = None) -> dict:
    """Parse a raw judge log and drop path-bearing names missing from the candidate commit.

    The same function produces the stored result and re-derives it from the log at status time (P1-1).
    """
    result = parsed_text(text, digest)
    if result["protocol"] == "unittest":
        map_unittest_names(root, commit, result)
    missing = _missing_cases(root, commit, result["passed"])
    result["not_in_code"] = missing
    if missing:
        result["passed"] = [name for name in result["passed"] if name not in missing]
    return result


_LOG_CACHE: Dict[tuple, Tuple[bytes, str]] = {}
_PARSE_CACHE: Dict[str, dict] = {}


def clear_log_cache() -> None:
    """Forget cached log bytes, hashes, parses and scoped snapshots (each CLI command starts empty)."""
    _LOG_CACHE.clear()
    _PARSE_CACHE.clear()
    _SCOPED_CACHE.clear()
    _PY_FILES.clear()


def _log_read(entry: Optional[dict]) -> Optional[Tuple[bytes, str]]:
    """(bytes, sha256) of a log, read and hashed once per command; cached by (path, device, inode, size, mtime)."""
    if not isinstance(entry, dict) or not entry.get("log") or not entry.get("log_sha256"):
        return None
    path = Path(entry["log"])
    try:
        info = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    key = (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    cached = _LOG_CACHE.get(key)
    if cached is None:
        try:
            data = path.read_bytes()
        except OSError:
            return None
        cached = _LOG_CACHE[key] = (data, hashlib.sha256(data).hexdigest())
    return cached


def _log_bytes(entry: Optional[dict]) -> Optional[bytes]:
    """The log's bytes when it exists and matches its recorded hash (P3-1, r6 ruling 15)."""
    read = _log_read(entry)
    return read[0] if read is not None and read[1] == entry["log_sha256"] else None  # type: ignore[index]


def parsed_text(text: str, digest: Optional[str] = None) -> dict:
    """`parse_output(text).as_dict()`, parsed once per command per content (r7 ruling 13); callers get a copy."""
    key = digest or hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()
    if key not in _PARSE_CACHE:
        _PARSE_CACHE[key] = parse_output(text).as_dict()
    return copy.deepcopy(_PARSE_CACHE[key])


def _log_result(entry: Optional[dict]) -> Optional[dict]:
    """The parsed result of a log whose hash still matches; None when it does not."""
    read = _log_read(entry)
    if read is None or read[1] != entry["log_sha256"]:  # type: ignore[index]
        return None
    return parsed_text(split_log(read[0])[1].decode("utf-8", "replace"), read[1])


_TYPE_ERRORS = (TypeError, AttributeError, KeyError, ValueError, IndexError)


def _void_on_type_error(function):
    """A receipt whose nested fields have the wrong types is void with the reason, never a crash (r14)."""
    @functools.wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except _TYPE_ERRORS as exc:
            return [f"收据字段类型不对，按作废处理（{exc.__class__.__name__}：{exc}）"]
    return guarded


@_void_on_type_error
def raw_log_problems(root: Path, receipt: dict) -> List[str]:
    """Re-derive the result, evidence and outcome from the raw log and compare with what is stored."""
    setup = receipt.get("setup")
    if setup:
        sdata = _log_bytes(setup)
        if sdata is None:
            return ["setup 日志不见了或哈希对不上"]
        sheader, _ = split_log(sdata)
        if sheader is None or (sheader.get("exit_code"), sheader.get("timed_out")) != (
                setup.get("exit_code"), setup.get("timed_out")):
            return ["收据里的 setup 退出码或超时和日志头写的不一致"]
        if "run" not in receipt:
            if not setup.get("timed_out") and setup.get("exit_code") == 0:
                return ["收据记为 setup 通过，却没有裁判运行日志"]
            return []
    run = receipt.get("run") or {}
    data = _log_bytes(run)
    if data is None:
        return ["原始运行日志不见了或哈希对不上"]
    header, output = split_log(data)
    if header is None or (header.get("exit_code"), header.get("timed_out")) != (run.get("exit_code"), run.get("timed_out")):
        return ["收据里的退出码或超时和日志头写的不一致"]
    again = structured_result(root, receipt["commit"], output.decode("utf-8", "replace"), run["log_sha256"])
    stored = receipt.get("result") or {}
    differing = [key for key in RESULT_KEYS if again.get(key) != stored.get(key)]
    if differing:
        return [f"收据里的结果和原始日志重新解析的不一致（{', '.join(differing)}）"]
    if receipt.get("judge_status") == "deferred":
        code = deferred_code(receipt.get("judge") or {}, run)
        blockers = defer_blockers(output.decode("utf-8", "replace"), again) if code is not None else []
        if code is None or blockers or receipt.get("outcome") != "pending":
            return ["收据记为延后，但原始日志不支持（退出码不在 defer_exit 里、超时或输出里有失败迹象）"]
        expected_ok = False  # a deferred run is no evidence either way
    elif run.get("timed_out") or again["protocol"] == "unknown" or again.get("parse_errors"):
        expected_ok = False  # no evidence is computed for a run that is pending or parse-failed anyway
    else:
        expected_ok = not evidence_problems(again, run.get("exit_code"))
    if bool((receipt.get("evidence") or {}).get("ok")) != expected_ok:
        return ["收据里的证据结论和原始日志重新核对的不一致"]
    if receipt.get("outcome") == "ran" and run.get("exit_code") != 0:
        return ["收据记为跑通，但退出码不是 0"]
    return []


def receipt_intact(root: Path, receipt: dict) -> bool:
    """A complete verify receipt whose own evidence still holds (snapshot aside): it can clear a pending (P2-1)."""
    return (receipt.get("kind") == "verify" and receipt.get("schema") == RECEIPT_SCHEMA
            and receipt.get("outcome") == "ran" and not receipt.get("pending")
            and not any(f.get("blacklist") for f in receipt.get("findings") or [])
            and (receipt.get("evidence") or {}).get("ok") and (receipt.get("cleanup") or {}).get("ok")
            and not raw_log_problems(root, receipt))


def evidence_problems(result: dict, exit_code: int) -> List[str]:
    """Contradictions that void the whole run as evidence (P1-1)."""
    problems = list(result.get("problems") or [])
    failures = bool(result["failed"] or result["errors"] or result.get("ambiguous"))
    if result["passed"] and not failures and exit_code != 0:
        problems.append(f"名单全通过但退出码是 {exit_code}")
    if failures and exit_code == 0:
        problems.append("名单里有失败或错误，但退出码是 0")
    if not result["passed"] and exit_code == 0 and result["protocol"] != "unknown" and not result.get("names_missing") \
            and not result.get("unmapped"):
        problems.append("名单为空但退出码是 0")
    return problems


def _env_mismatch_message(cid: str, old_env: dict, now_env: dict) -> str:
    old_vals = (old_env or {}).get("value_sha256") or {}
    new_vals = (now_env or {}).get("value_sha256") or {}
    changed = sorted(name for name in set(old_vals) | set(new_vals) if old_vals.get(name) != new_vals.get(name))
    now_missing = sorted(name for name in (now_env or {}).get("missing") or [] if name in old_vals)
    parts = []
    if changed:
        parts.append("变化变量：" + ", ".join(changed))
    if now_missing:
        parts.append("当前未设置：" + ", ".join(now_missing))
    detail = f"（{'；'.join(parts)}）" if parts else ""
    declared = set((old_env or {}).get("declared") or []) | set((now_env or {}).get("declared") or [])
    differing = set(changed) | set(now_missing)
    if differing and differing <= declared:
        # Only variables the judge needs (judge.env) differ: the receipt is fine, the status shell is not.
        return (f"声明的环境变了{detail}，只差裁判需要的环境变量：请用和 verify 相同的环境变量运行 status"
                f"（例如先设置 {', '.join(sorted(differing))}），环境这一项不用重跑 verify；"
                f"要换环境就在当前环境下重跑 agent-ready verify --component {cid}")
    return (f"声明的环境变了{detail}；请用与运行 verify 时相同的环境变量再运行 status，"
            f"或在当前环境下重跑 agent-ready verify --component {cid}")


_WRAPPERS = {"exec", "env", "nice", "nohup", "time", "command"}
_SHELL_WORDS = {"cd", "if", "then", "[", "[[", "test", "for", "while", "case", "{", "(", "!", "set", "export"}


def judge_programs(judge: dict) -> Dict[str, Optional[str]]:
    """What the judge command will actually run, looked up in the judge's own PATH (SPEC §7.5 item 5): the
    command's first program word, and `python3` / `python` when the command uses them. None = not found."""
    try:
        words = shlex.split(judge.get("cmd") or "")
    except ValueError:
        words = (judge.get("cmd") or "").split()
    path = stable_env(judge)[0]["PATH"]
    wanted: List[str] = []
    for word in words:
        if "=" in word and not word.startswith("=") and word.split("=", 1)[0].isidentifier():
            continue
        if word in _WRAPPERS or word.startswith("-") or word.isdigit():
            continue
        if word not in _SHELL_WORDS:
            wanted.append(word)
        break
    wanted += [w for w in ("python3", "python") if w in words and w not in wanted]
    return {word: (word if "/" in word else shutil.which(word, path=path)) for word in wanted}


def unknown_tier_message(profile: Profile, cid: str, tier: str) -> str:
    return f"组件 {cid} 没有裁判层 {tier}（已登记：{'、'.join(profile.tier_names(cid))}；什么都没跑）"


def verify_component(root: Path, profile: Profile, cid: str, *, work_root: Optional[Path] = None,
                     tier: str = DEFAULT_TIER) -> dict:
    if tier not in profile.tier_names(cid):
        raise AgentReadyError(unknown_tier_message(profile, cid, tier))
    judge = profile.judge(cid, tier)
    if not judge_configured(judge):
        raise AgentReadyError(f"组件 {cid} 没有可运行的 judge.cmd" + ("" if tier == DEFAULT_TIER else f"（裁判层 {tier}）"))
    commit = gitio.head(root)
    if not commit:
        raise AgentReadyError("仓库还没有提交，无法建副本")
    copy_base(root, work_root)
    inputs = judge_inputs(judge)
    fingerprint = None
    if inputs:
        fingerprint, absent = inputs_digest(root, profile, cid, tier, inputs, commit)
        if absent:
            raise AgentReadyError(f"judge.inputs 里的路径在候选提交里不存在：{', '.join(absent)}"
                                  f"（组件 {cid}，裁判层 {tier}；什么都没跑）")
    started = time.monotonic()
    receipt = _base_receipt(root, profile, cid, "verify", commit, tier)
    receipt["tier"] = tier
    if inputs:
        receipt["snapshot_scope"] = INPUTS_SCOPE
        receipt["inputs"] = inputs
        receipt["inputs_digest"] = fingerprint
        receipt["judge"]["inputs"] = list(judge["inputs"])
    else:
        receipt["snapshot_scope"] = SNAPSHOT_SCOPE
        receipt["scoped_snapshot"] = scoped_snapshot(root, profile, cid)
    if judge.get("defer_exit"):
        receipt["judge"]["defer_exit"] = list(judge["defer_exit"])
    receipt["programs"] = judge_programs(judge)
    blocked = _preflight(profile, cid, tier)
    if blocked:
        receipt["outcome"] = "pending"
        receipt["judge_status"] = "not-run"
        _add_pending(receipt, *blocked)
        receipt["elapsed_s"] = round(time.monotonic() - started, 3)
        _store(root, receipt)
        return receipt
    before = gitio.registry(root)
    copy = make_copy(root, commit, work_root)
    try:
        findings = [{"q": "Q3", "blacklist": True, "text": text} for text in rerun_findings(judge, copy.repo)]
        ran = _run_in_copy(root, copy, judge, run_env(copy, judge), receipt["id"],
                           {"receipt": receipt["id"], "component": cid, "commit": commit, "snapshot": receipt["snapshot"],
                            "judge_key": receipt["judge_key"]})
    finally:
        receipt["cleanup"] = remove_copy(root, copy, before)
    text = ran.pop("_text", None)
    receipt.update(ran)
    ran["_text"] = text
    receipt["evidence"] = {"ok": False, "problems": ["没有可用的运行结果"]}
    setup = ran.get("setup")
    deferred = None
    if not (setup and setup["exit_code"] != 0):
        result = structured_result(root, commit, ran["_text"], ran["run"]["log_sha256"])
        deferred = deferred_code(judge, ran["run"])
        blockers = defer_blockers(ran["_text"], result) if deferred is not None else []
        if blockers:
            findings.append({"q": "Q3", "blacklist": False,
                             "text": f"裁判退出延后码 {deferred}，但输出里有失败迹象（{blockers[0]}），不算延后，按失败处理"})
            deferred = None
    if deferred is not None:
        receipt["result"] = result
        receipt["judge_status"] = "deferred"
        receipt["outcome"] = "pending"
        receipt["evidence"] = {"ok": False, "problems": []}
        _add_pending(receipt, f"裁判延后（退出码 {deferred}，在 judge.defer_exit 里），待重跑",
                     "等裁判的前提满足（例如宿主机负载降下来）后重跑 verify" +
                     ("" if tier == DEFAULT_TIER else f" --component {cid} --tier {tier}"))
    elif setup and setup["exit_code"] != 0:
        receipt["judge_status"] = "not-run"
        if setup["timed_out"]:
            receipt["outcome"] = "pending"
            _add_pending(receipt, "setup_cmd 超时", "缩短 setup 或调大 judge.timeout_s 后重跑 verify")
        else:
            receipt["outcome"] = "failed"
            findings.append({"q": "Q3", "blacklist": False, "text": f"setup_cmd 失败（exit {setup['exit_code']}）"})
    else:
        run = ran["run"]
        result = ran["result"] = receipt["result"] = structured_result(root, commit, ran["_text"], run["log_sha256"])
        missing = result["not_in_code"]
        if missing:
            findings.append({"q": "Q3", "blacklist": False,
                             "text": f"通过名单里的用例在候选提交里找不到，不算通过：{', '.join(missing[:5])}"})
        if run["timed_out"]:
            receipt["judge_status"] = "exec-failed"
            receipt["outcome"] = "pending"
            _add_pending(receipt, f"裁判超时（{judge['timeout_s']} 秒）", "缩短套件或调大 judge.timeout_s 后重跑 verify")
            findings.append({"q": "Q3", "blacklist": False, "text": f"裁判超时（{judge['timeout_s']} 秒）"})
        elif result["protocol"] == "unknown":
            parse_errors = result.get("parse_errors") or []
            hint = ""
            if parse_errors and parse_errors[0].get("line_no"):
                err0 = parse_errors[0]
                hint = f"（第 {err0['line_no']} 行：{err0['line']}）；"
            if run["exit_code"] != 0:
                receipt["judge_status"] = "exec-failed"
                receipt["outcome"] = "failed"
                findings.append({"q": "Q3", "blacklist": False, "text": f"裁判退出码 {run['exit_code']}"})
                _add_pending(receipt, "识别不了通过名单协议",
                             f"{hint}先排查裁判失败原因，再让 judge.cmd 输出 `PASS <路径::用例>` 加 `COLLECTED <N>`，或用 pytest -rA / -v，或 python3 -m unittest ... -v")
            else:
                receipt["judge_status"] = "parse-failed"
                receipt["outcome"] = "pending"
                _add_pending(receipt, "识别不了通过名单协议",
                             f"{hint}让 judge.cmd 输出 `PASS <路径::用例>` 行加 `COLLECTED <N>`，或用 pytest -rA / -v，或 python3 -m unittest ... -v")
        elif result.get("parse_errors"):
            receipt["judge_status"] = "parse-failed"
            receipt["outcome"] = "pending"
            receipt["evidence"] = {"ok": False, "problems": []}
            if run["exit_code"] != 0:
                findings.append({"q": "Q3", "blacklist": False, "text": f"裁判退出码 {run['exit_code']}"})
            for err in result["parse_errors"]:
                loc = f"第 {err['line_no']} 行" if err.get("line_no") else "输出末尾"
                excerpt = f"：{err['line']}" if err.get("line") else ""
                _add_pending(receipt, f"解析失败（{loc}）：{err['reason']}{excerpt}",
                             "核对该行格式；确认 judge.cmd 输出完整通过名单和汇总行（如 pytest -q -rA 或 -v）后重跑 verify")
            more, pending = output_findings(profile, cid, result, root, commit, judge.get("cmd") or "")
            findings.extend(more)
            for reason, how in pending:
                _add_pending(receipt, reason, how)
        else:
            receipt["judge_status"] = "ran" if run["exit_code"] == 0 else "exec-failed"
            receipt["outcome"] = "ran" if run["exit_code"] == 0 else "failed"
            if run["exit_code"] != 0:
                findings.append({"q": "Q3", "blacklist": False, "text": f"裁判退出码 {run['exit_code']}"})
            if result.get("names_missing") and result["protocol"] == "unittest":
                _add_pending(receipt, "unittest 输出里只有点号，没有用例名，需要 -v",
                             "给 unittest 加 -v（例如 python3 -m unittest discover -s tests -v）后重跑 verify")
            elif result.get("names_missing"):
                _add_pending(receipt, "pytest 输出里没有通过用例的名字，需要 -rA 或 -v",
                             "给 pytest 加 -rA（或 -v）后重跑 verify")
            elif result["collected"]["count"] is None and result["collected"]["names"] is None:
                _add_pending(receipt, "取不到收集清单，核对不了通过名单",
                             "PASS 协议加一行 `COLLECTED <N>`；pytest 保留最后的计数行；unittest 保留 `Ran N tests` 和汇总行")
            problems = evidence_problems(result, run["exit_code"])
            receipt["evidence"] = {"ok": not problems, "problems": problems}
            for text in problems:
                findings.append({"q": "Q3", "blacklist": False, "text": f"证据作废：{text}"})
            more, pending = output_findings(profile, cid, result, root, commit, judge.get("cmd") or "")
            findings.extend(more)
            for reason, how in pending:
                _add_pending(receipt, reason, how)
    dirty, unrelated = split_changes(root, profile, cid, inputs)
    if dirty:
        receipt["dirty"] = True
        _add_pending(receipt, f"候选含被测组件或产品组件的未提交改动（{', '.join(dirty[:3])}），先提交再 verify",
                     "副本跑的是 HEAD，证明不了工作区里的版本；提交后重跑 verify")
    if unrelated:
        receipt["unrelated_dirty"] = unrelated[:50]
        receipt["unrelated_dirty_count"] = len(unrelated)
    if not receipt["cleanup"]["ok"]:
        findings.append({"q": "Q6", "blacklist": False,
                         "text": "副本清理失败：" + "；".join(receipt["cleanup"]["problems"])})
    receipt["findings"] = receipt.get("findings", []) + findings
    receipt["elapsed_s"] = round(time.monotonic() - started, 3)
    _store(root, receipt)
    return receipt


@_void_on_type_error
def receipt_problems(root: Path, profile: Profile, cid: str, receipt: dict, *, snapshot: Optional[str] = None,
                     head: Optional[str] = None) -> List[str]:
    """Why a verify receipt cannot be used as current evidence; [] when it can (P1-1)."""
    problems: List[str] = []
    tier = receipt.get("tier", DEFAULT_TIER)
    if tier not in profile.tier_names(cid):
        return [f"收据的裁判层 {tier} 已不在 profile 里"]
    judge = profile.judge(cid, tier) or {}
    setup = receipt.get("setup")
    setup_failed_only = (isinstance(setup, dict) and "run" not in receipt
                         and (bool(setup.get("timed_out")) or setup.get("exit_code") not in (None, 0)))
    if setup_failed_only:
        required = ("schema", "id", "kind", "component", "commit", "snapshot", "judge_key", "safe_in_copy",
                    "environment", "outcome", "setup", "cleanup", "evidence")
    else:
        required = ("schema", "id", "kind", "component", "commit", "snapshot", "judge_key", "safe_in_copy",
                    "environment", "outcome", "run", "result", "cleanup", "evidence")
    absent = [key for key in required if key not in receipt]
    if absent or receipt.get("schema") != RECEIPT_SCHEMA:
        return [f"收据字段不全或版本不对：{', '.join(absent) or 'schema'}"]
    if setup_failed_only:
        for key in ("exit_code", "log", "log_sha256"):
            if key not in setup:
                problems.append(f"收据缺 setup.{key}")
        if problems:
            return problems
        if not Path(setup["log"]).is_file():
            problems.append("setup 运行日志不见了")
        elif _log_bytes(setup) is None:
            problems.append("setup 运行日志的哈希对不上")
    else:
        run, result = receipt["run"] or {}, receipt["result"] or {}
        for key in ("exit_code", "log", "log_sha256"):
            if key not in run:
                problems.append(f"收据缺 run.{key}")
        for key in ("passed", "failed", "skipped", "conflicting"):
            if key not in result:
                problems.append(f"收据缺 result.{key}")
        if problems:
            return problems
        if not Path(run["log"]).is_file():
            problems.append("原始运行日志不见了")
        elif _log_bytes(run) is None:  # the same cached read raw_log_problems parses (P3-1)
            problems.append("原始运行日志的哈希对不上")
    scope = receipt.get("snapshot_scope")
    if scope == INPUTS_SCOPE:
        # Valid across commits while the registered inputs are byte-for-byte the same (SPEC §2.5.11).
        registered = judge_inputs(judge)
        if not registered or receipt.get("inputs") != registered:
            problems.append("收据记的裁判输入和 profile 里本层登记的 judge.inputs 不一致")
        else:
            now, absent = inputs_digest(root, profile, cid, tier, registered)
            if absent:
                problems.append(f"judge.inputs 里的路径在当前提交里不存在：{', '.join(absent)}（不当成没变）")
            elif now != receipt.get("inputs_digest"):
                problems.append("裁判输入（judge.inputs）的内容变了（或 profile 变了）")
    else:
        if receipt["commit"] != (head or gitio.head(root)):
            problems.append("提交变了")
        if scope == SNAPSHOT_SCOPE:
            if receipt.get("scoped_snapshot") != scoped_snapshot(root, profile, cid):
                problems.append("快照变了（HEAD，或被测组件、产品组件路径上的索引和改动，或 profile）")
        elif receipt["snapshot"] != (snapshot or code_snapshot(root, profile)):
            problems.append("快照变了（HEAD、索引、已跟踪文件的改动或 profile）")
    if receipt["judge_key"] != judge_key(judge):
        problems.append("裁判配置变了")
    if receipt["safe_in_copy"] is not True or judge.get("safe_in_copy") is not True:
        problems.append("safe_in_copy 不是 true")
    now_env = env_record(judge)
    if env_fingerprint(receipt["environment"]) != env_fingerprint(now_env):
        problems.append(_env_mismatch_message(cid, receipt["environment"], now_env))
    if not (receipt["cleanup"] or {}).get("ok"):
        problems.append("副本清理失败")
    if not problems:
        problems.extend(raw_log_problems(root, receipt))
    return problems


def current_receipt(root: Path, profile: Profile, cid: str, receipts: List[dict], snapshot: str,
                    head: Optional[str], tier: str = DEFAULT_TIER) -> Tuple[Optional[dict], List[str]]:
    """Latest verify receipt for the component's tier and why it cannot be used now ([] = usable). Receipts
    without a tier are the default tier's (F4)."""
    mine = [r for r in receipts if r.get("kind") == "verify" and r.get("component") == cid
            and r.get("tier", DEFAULT_TIER) == tier]
    if not mine:
        return None, ["没有 verify 收据"]
    latest = mine[-1]
    if latest.get("outcome") == "pending" and "run" not in latest and not latest.get("setup"):
        return latest, []
    return latest, receipt_problems(root, profile, cid, latest, snapshot=snapshot, head=head)


INPUTS_HINT = "组件文件没变；登记 `judge.inputs` 后，这类提交不再让收据作废"


def component_unchanged_since(root: Path, profile: Profile, cid: str, commit: str) -> bool:
    """True when the component's tracked files (its `paths` without `exclude_paths`, index and working-tree edits
    included) and the profile are byte-for-byte what they were in `commit` (v0.8.6, the F5 hint)."""
    component = profile.components[cid]
    paths = [normalize_relative(p).rstrip("/") or "." for p in component.get("paths") or []]
    if not paths or not commit:
        return False
    specs = [f":(literal){p}" for p in paths]
    specs += [f":(exclude,literal){normalize_relative(p).rstrip('/')}" for p in component.get("exclude_paths") or []
              if normalize_relative(p).rstrip("/")]
    if gitio.git(root, "cat-file", "-e", f"{commit}^{{commit}}", optional=True) is None:
        return False
    if gitio.git(root, "diff", "--quiet", "--no-ext-diff", "--no-textconv", commit, "--", *specs,
                 optional=True) is None:
        return False  # differs (exit 1) or git failed: no hint either way
    profile_relative = PROFILE_RELATIVE
    if gitio.git(root, "ls-files", "--error-unmatch", "--", f":(literal){profile_relative}", optional=True) is None:
        return True  # an untracked profile is covered by the judge key and the other receipt checks
    return gitio.git(root, "diff", "--quiet", "--no-ext-diff", "--no-textconv", commit, "--",
                     f":(literal){profile_relative}", optional=True) is not None


def inputs_hint(root: Path, profile: Profile, cid: str, receipt: Optional[dict], problems: List[str]) -> Optional[str]:
    """The F5 hint (SPEC §2.5 item 11, v0.8.6): a receipt voided only because the commit changed, on a tier with
    no `judge.inputs`, while the component's own files did not change. None otherwise."""
    if not receipt or "提交变了" not in problems \
            or any(p != "提交变了" and not p.startswith("快照变了") for p in problems):
        return None
    tier = receipt.get("tier", DEFAULT_TIER)
    if judge_inputs(profile.judge(cid, tier)) or receipt.get("snapshot_scope") == INPUTS_SCOPE:
        return None
    if not component_unchanged_since(root, profile, cid, receipt.get("commit") or ""):
        return None
    paths = [p for p in profile.components[cid].get("paths") or [] if isinstance(p, str)]
    shown = paths[:8] + (["…"] if len(paths) > 8 else [])
    example = json.dumps({"inputs": shown}, ensure_ascii=False)[1:-1]
    where = "judge" if tier == DEFAULT_TIER else f"judge.tiers.{tier}"
    return (f"{INPUTS_HINT}。写法：在组件 {cid} 的 {where} 里加上 {example}（裁判还读组件外的文件，就一并列上），"
            f"再跑一次 verify；之后只改这些路径以外的文件并提交不再让收据作废")


# ---------------------------------------------------------------- injection (manual flow)

def defect_digest(defect: dict) -> str:
    material = {k: defect.get(k) for k in ("component", "path", "fix", "regression", "regression_kind")}
    return _sha(json.dumps(material, sort_keys=True, ensure_ascii=False))


def machine_defects(events: List[dict], cid: str, evidence_check=None) -> List[dict]:
    """Machine-checkable defects of a component, newest first (on the one effective ledger)."""
    effective, _ = apply_corrections(events, evidence_check)
    defects = [(index, e) for index, e in enumerate(effective) if e.get("type") == "defect"
               and e.get("component") == cid and e.get("regression_kind") == "test"]
    defects.sort(key=lambda pair: (parse_time(pair[1].get("at")) or utc_now(), pair[0]), reverse=True)
    return [{k: v for k, v in d.items() if not k.startswith("_")} for _, d in defects]


# Every key of an inject receipt, in four classes (r13). Anything else voids the receipt.
LEDGER_KEYS = ("component", "defect", "defect_sha256", "fix", "path", "case", "commit", "snapshot", "judge_key",
               "judge", "safe_in_copy", "entry", "environment", "current_receipt")   # (a) re-derived
EVIDENCE_KEYS = ("current_run", "prefix", "by", "na_reason", "evidence")             # (b) bound in tool files
CONCLUSION_KEYS = ("outcome", "na_kind", "na_evidence", "construction.outcome", "prefix.construction.outcome")
CONCLUSION_TOP = ("outcome", "na_kind", "na_evidence", "construction")                # (c) derived from (a)(b)
META_KEYS = ("schema", "id", "kind", "created_at", "created_ns", "elapsed_s", "tools", "worktree_dirty", "reason",
             "pending", "findings", "cleanup_ok")                                    # (d) metadata and wording
RECEIPT_KEYS = frozenset(LEDGER_KEYS + EVIDENCE_KEYS + CONCLUSION_TOP + META_KEYS)
RUN_KEYS = ("construction", "setup", "run", "result", "cleanup")                     # rebuilt from files
RUN_META = ("environment", "passed_names")
MANUAL_KEYS = ("by", "na_reason", "evidence")
IDENTITY_KEYS = ("receipt", "defect", "defect_sha256", "case", "component", "commit", "snapshot", "judge_key",
                 "env_fp", "current_receipt")
_CONCLUSION_NAMES = {"outcome", "na_kind", "na_evidence", "verdict"}


def _field(receipt: dict, dotted: str):
    value = receipt
    for part in dotted.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _stray_conclusions(value, path: str = "") -> List[str]:
    """Conclusion-named keys outside CONCLUSION_KEYS, anywhere in the receipt."""
    found: List[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            here = f"{path}.{key}" if path else str(key)
            if key in _CONCLUSION_NAMES and here not in CONCLUSION_KEYS:
                found.append(here)
            found.extend(_stray_conclusions(item, here))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_stray_conclusions(item, f"{path}[{index}]"))
    return found


def _stored_receipts_dir(root: Path) -> Path:
    return repo_state_dir(root, create=False) / "receipts"


def _fact_file(path: Path) -> Tuple[Optional[dict], Optional[str]]:
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, f"{path.name} 读不了或不是 JSON"
    if not isinstance(data, dict) or data.get("tool") != LOG_TOOL:
        return {}, f"{path.name} 不是工具写的"
    return data, None


def _stage_file(path: Path) -> Tuple[Optional[dict], Optional[dict], Optional[str]]:
    """(receipt entry, header, problem) for one stage log, rebuilt from the file; (None, None, None) if absent."""
    read = _log_read({"log": str(path), "log_sha256": "-"})
    if read is None:
        return None, None, None
    header, _ = split_log(read[0])
    if header is None:
        return None, None, f"{path.name} 没有工具写的日志头"
    entry = {key: header.get(key) for key in ("exit_code", "timed_out", "elapsed_s")}
    entry.update(log=str(path), log_sha256=read[1])
    return entry, header, None


def rebuild_part(directory: Path, stem: str) -> Tuple[Optional[dict], List[dict], List[str]]:
    """One run (`<receipt>-current` or `<receipt>-prefix`) rebuilt only from the tool's own files (r13):
    (record with RUN_KEYS, identity headers, problems). Whether a stage ran is whether its file exists."""
    part: dict = {}
    headers: List[dict] = []
    problems: List[str] = []
    construction, problem = _fact_file(directory / f"{stem}.construction.json")
    if construction is not None:
        part["construction"] = construction.get("construction")
        headers.append(construction)
    for key, stage in (("setup", "setup"), ("run", "judge")):
        entry, header, problem = _stage_file(directory / f"{stem}.{stage}.log")
        if problem:
            problems.append(problem)
        if entry is not None:
            part[key] = entry
            headers.append(header or {})
    if part.get("run"):
        part["result"] = _log_result(part["run"])
    cleanup, problem = _fact_file(directory / f"{stem}.cleanup.json")
    if problem:
        problems.append(problem)
    if cleanup is not None:
        part["cleanup"] = cleanup.get("cleanup")
        headers.append(cleanup)
    return (part or None), headers, problems


def _rebuilt(receipt: dict, root: Path) -> Tuple[dict, List[dict], List[str]]:
    directory = _stored_receipts_dir(root)
    rid = receipt.get("id")
    current, current_headers, problems = rebuild_part(directory, f"{rid}-current")
    prefix, prefix_headers, more = rebuild_part(directory, f"{rid}-prefix")
    return {"current_run": current, "prefix": prefix}, current_headers + prefix_headers, problems + more


def _identity_of(receipt: dict, headers: List[dict]) -> dict:
    """Whose run this is: from the hashed headers when there are runs, else from the receipt."""
    identity = {key: receipt.get(key) for key in IDENTITY_KEYS}
    identity["receipt"] = receipt.get("id")
    identity["env_fp"] = env_fingerprint(receipt.get("environment") or {})
    for header in headers:
        identity.update({key: header[key] for key in IDENTITY_KEYS if key in header})
    return identity


def _reparsed(entry: dict) -> Optional[dict]:
    """The result of a stored run re-parsed from its own log (names missing from the commit dropped as stored)."""
    result = _log_result(entry.get("run"))
    if result is None:
        return None
    dropped = set((entry.get("result") or {}).get("not_in_code") or [])
    result["passed"] = [name for name in result["passed"] if name not in dropped]
    return result


def _reused_problems(root: Path, identity: dict, reused: Optional[dict]) -> List[str]:
    """The verify receipt an injection relied on must be this sample's (`identity`) and still hold in full (r13)."""
    if reused is None:
        return ["引用的现行套件收据不见了"]
    problems = []
    for key in ("component", "commit", "snapshot", "judge_key"):
        if reused.get(key) != identity.get(key):
            problems.append(f"引用的现行套件收据的 {key} 和这次注入不一致")
    if reused.get("kind") != "verify" or reused.get("safe_in_copy") is not True:
        problems.append("引用的不是 safe_in_copy 的 verify 收据")
    if env_fingerprint(reused.get("environment") or {}) != identity.get("env_fp"):
        problems.append("引用的现行套件收据的环境和这次注入不一致")
    if reused.get("outcome") != "ran" or not (reused.get("cleanup") or {}).get("ok") \
            or any(f.get("blacklist") for f in reused.get("findings") or []) \
            or not (reused.get("evidence") or {}).get("ok"):
        problems.append("引用的现行套件收据没跑通、证据作废、清理失败或命中黑名单")
    problems.extend(f"引用的现行套件收据：{p}" for p in raw_log_problems(root, reused))
    return problems


def _current_from_part(current: dict, case: str) -> Tuple[Optional[bool], bool, List[str]]:
    setup = current.get("setup")
    if setup and setup.get("exit_code") != 0:
        return None, False, []
    result = current.get("result")
    if not current.get("run") or result is None:
        return None, True, ["现行版本的定向运行没有 judge 日志"]
    if run_problems({"run": current["run"], "result": result}) or _targeted_problem(result, case):
        return None, True, []
    return case in result["passed"], True, []


def _manual_problems(receipt: dict) -> List[str]:
    evidence = receipt.get("evidence") or {}
    pointer = (evidence.get("path") or "") + (f"#{evidence['anchor']}" if evidence.get("anchor") else "")
    if not (receipt.get("by") and receipt.get("na_reason")):
        return ["手工标注的不适用缺 by 或 reason"]
    if not evidence.get("path") or pointer_digest(Path("/"), pointer) != evidence.get("sha256"):
        return ["手工标注的不适用依据不见了或内容变了"]
    return []


def derive_injection_conclusion(receipt: dict, by_id: Optional[Dict[str, dict]] = None,
                                root: Optional[Path] = None) -> Tuple[dict, List[str]]:
    """Every conclusion key derived from the evidence alone, and the evidence problems (see `_derive`); wrongly
    typed fields give a pending with the reason, never a crash (r14)."""
    try:
        return _derive(receipt, by_id, root)
    except _TYPE_ERRORS as exc:
        return dict(dict.fromkeys(CONCLUSION_KEYS), outcome="pending"), [
            f"收据或运行文件的字段类型不对，按作废处理（{exc.__class__.__name__}：{exc}）"]


def _derive(receipt: dict, by_id: Optional[Dict[str, dict]] = None,
            root: Optional[Path] = None) -> Tuple[dict, List[str]]:
    """Every conclusion key derived from the evidence alone, and the evidence problems (r12, r13).

    The runs are rebuilt from the tool's own files (stage-log headers, construction and cleanup facts, apply
    log); the case and the referenced verify receipt come from the hashed headers. When run evidence exists it
    decides, whatever else the receipt holds (a manual mark included), so a not-blocked result follows the
    evidence. Without any run, a manual mark decides; with nothing at all, the injection is pending.
    """
    by_id = by_id or {}
    derived: dict = dict.fromkeys(CONCLUSION_KEYS)
    rebuilt, headers, problems = _rebuilt(receipt, root) if root is not None else ({"current_run": None, "prefix": None}, [], [])
    identity = _identity_of(receipt, headers)
    case = identity.get("case") or ""
    current, prefix = rebuilt["current_run"], rebuilt["prefix"]
    reused_id = identity.get("current_receipt")
    if current is None and prefix is None and not reused_id:
        if any(receipt.get(key) is not None for key in MANUAL_KEYS):
            derived.update(outcome="not-applicable", na_kind="manual")
            return derived, problems + _manual_problems(receipt)
        derived["outcome"] = "pending"  # nothing ran (preflight, rerun blacklist)
        return derived, problems
    derived["outcome"] = "pending"
    if current is not None:
        passes, setup_ok, more = _current_from_part(current, case)
        if reused_id:
            more = more + ["既有现行版本的定向运行，又引用了现行套件收据"]
    else:
        more = _reused_problems(root, identity, by_id.get(reused_id)) if root is not None else ["回读缺仓库位置"]
        reused = by_id.get(reused_id) or {}
        setup = reused.get("setup")
        passes = not more and case in (_reparsed(reused) or {}).get("passed", [])
        setup_ok = not setup or setup.get("exit_code") == 0
    problems = problems + more
    if more or not passes:
        if prefix is not None:
            problems.append("现行版本这条用例没有干净地通过，却有修复前产品的构造或运行")
        return derived, problems
    construction = (prefix or {}).get("construction")
    if construction is None:
        return derived, problems + ["现行版本通过了，却缺修复前产品的构造记录"]
    ran_prefix = bool(prefix.get("setup") or prefix.get("run"))
    log = construction.get("evidence_log")
    if log:
        kind, problem = apply_log_conclusion(log, receipt.get("id"))
        problems = problems + ([problem] if problem else []) + (["补丁没打上，却有修复前产品的运行"] if ran_prefix else [])
        if kind == "conflict":
            derived.update({"outcome": "not-applicable", "na_kind": "tool", "na_evidence": log,
                            "construction.outcome": "not-applicable", "prefix.construction.outcome": "not-applicable"})
        else:
            derived.update({"construction.outcome": "pending", "prefix.construction.outcome": "pending"})
        return derived, problems
    if construction.get("outcome"):  # stopped before a run, for a reason other than a failed patch
        derived.update({"construction.outcome": "pending", "prefix.construction.outcome": "pending"})
        return derived, problems + (["构造停下了，却有修复前产品的运行"] if ran_prefix else [])
    if not ran_prefix:
        return derived, problems + ["构造成功了，却没有修复前产品的运行日志"]
    if construction.get("method") == "switch" and not construction.get("product_readers"):
        return derived, problems + ["缺开关影响产品行为的证据"]
    if construction.get("method") != "switch" and not (construction.get("diff_stat") or "").strip():
        return derived, problems + ["缺修复前产品与现行产品的差异证据"]
    verdict = prefix_verdict(prefix.get("setup"), prefix.get("run"), prefix.get("result") or {}, case, setup_ok,
                             _log_text(prefix.get("setup")), _log_text(prefix.get("run")))
    cleanups = [part.get("cleanup") or {} for part in (current, prefix) if part]
    outcome = verdict["outcome"]
    if outcome == "blocked" and not all(c.get("ok") for c in cleanups):
        outcome = "pending"  # a failed cleanup never proves anything
    derived["outcome"] = outcome
    return derived, problems


def _record_problems(key: str, stored, rebuilt: Optional[dict]) -> List[str]:
    stored = stored or None
    if stored is None and rebuilt is None:
        return []
    if not isinstance(stored, dict) or rebuilt is None:
        return [f"收据的 {key} 和工具写的运行文件对不上（{'收据里没有' if stored is None else '没有对应的文件'}）"]
    problems = [f"收据的 {key}.{name} 不在清单里" for name in stored if name not in RUN_KEYS + RUN_META]
    problems.extend(f"收据的 {key}.{name} 和工具写的文件不一致" for name in RUN_KEYS
                    if (stored.get(name) or None) != (rebuilt.get(name) or None))
    return problems


def _ledger_problems(receipt: dict, defect: dict) -> List[str]:
    """(a) fields re-derived from the ledger's defect and the receipt's own judge (r13)."""
    problems = []
    for key, value in (("defect", defect.get("id")), ("case", defect.get("regression")), ("path", defect.get("path")),
                       ("fix", defect.get("fix")), ("component", defect.get("component")),
                       ("defect_sha256", defect_digest(defect))):
        if receipt.get(key) != value:
            problems.append(f"收据的 {key} 和账上的缺陷不一致")
    judge = receipt.get("judge") if isinstance(receipt.get("judge"), dict) else {}
    if receipt.get("judge_key") != judge_key(judge) or receipt.get("entry") != judge.get("cmd"):
        problems.append("收据的 judge_key 或 entry 和它记下的裁判配置不一致")
    return problems


@_void_on_type_error
def inject_evidence_problems(receipt: dict, by_id: Optional[Dict[str, dict]] = None, root: Optional[Path] = None,
                             defect: Optional[dict] = None) -> List[str]:
    """Why an inject receipt cannot be used; [] when it holds (r12, r13).

    Every key belongs to one of four classes (LEDGER_KEYS re-derived, EVIDENCE_KEYS bound in tool files,
    conclusions derived from both, META_KEYS); any other key voids the receipt. The runs are rebuilt from the
    tool's own files and must equal the stored records; the identity in the hashed headers must equal the
    receipt; with `defect`, the ledger fields must equal the ledger; the conclusions must equal the derived
    ones key by key; and no conclusion-named key may appear outside CONCLUSION_KEYS.
    """
    derived, problems = derive_injection_conclusion(receipt, by_id, root)
    problems = list(problems)
    problems.extend(f"收据里有清单以外的键 {key}" for key in sorted(set(receipt) - RECEIPT_KEYS))
    if root is not None:
        rebuilt, headers, _ = _rebuilt(receipt, root)
        for key in ("current_run", "prefix"):
            problems.extend(_record_problems(key, receipt.get(key), rebuilt[key]))
        expected = (rebuilt["prefix"] or {}).get("construction")
        if (receipt.get("construction") or None) != (expected or None):
            problems.append("收据顶层的 construction 和修复前产品的构造记录不一致")
        identity = _identity_of(receipt, [])
        for header in headers:
            for key in IDENTITY_KEYS:
                if key in header and header[key] != identity.get(key):
                    problems.append(f"收据的 {key} 和工具写的运行文件里的不一致")
        if any(receipt.get(key) is not None for key in MANUAL_KEYS) and (rebuilt["current_run"] or rebuilt["prefix"]
                                                                         or receipt.get("current_receipt")):
            problems.append("手工标注的不适用不能带运行证据")
    if defect is not None:
        problems.extend(_ledger_problems(receipt, defect))
    for key in CONCLUSION_KEYS:
        if _field(receipt, key) != derived[key]:
            problems.append(f"收据的结论字段 {key} 是 {_field(receipt, key)!r}，按证据推出的是 {derived[key]!r}")
    problems.extend(f"收据里有清单以外的结论字段 {path}" for path in _stray_conclusions(receipt))
    return list(dict.fromkeys(problems))


def manual_not_applicable(root: Path, receipts: List[dict]) -> List[dict]:
    """Manually marked not-applicable injections, newest per defect, with whether their evidence still holds."""
    latest: Dict[str, dict] = {}
    for receipt in receipts:
        if receipt.get("kind") == "inject" and receipt.get("na_kind") == "manual":
            latest[receipt.get("defect")] = receipt
    by_id = {x.get("id"): x for x in receipts}
    return [{"defect": r.get("defect"), "receipt": r.get("id"), "component": r.get("component"), "by": r.get("by"),
             "reason": r.get("na_reason"), "evidence": (r.get("evidence") or {}).get("path", "") + (
                 f"#{r['evidence']['anchor']}" if (r.get("evidence") or {}).get("anchor") else ""),
             "valid": not inject_evidence_problems(r, by_id, root)} for r in latest.values()]


def _belongs(identity: dict, defect: dict, head: str, snapshot: str, key: str, env_fp: str) -> bool:
    return (identity.get("defect") == defect["id"] and identity.get("defect_sha256") == defect_digest(defect)
            and identity.get("commit") == head and identity.get("snapshot") == snapshot
            and identity.get("judge_key") == key and identity.get("env_fp") == env_fp)


def _latest_inject(root: Path, receipts: List[dict], defect: dict, head: str, snapshot: str, key: str,
                   env_fp: str) -> Optional[Tuple[dict, str]]:
    """(receipt, outcome) of the injection that counts for this sample, or None.

    A not-blocked result derived from intact run evidence on this snapshot and defect content stays until either
    changes (N15), whatever the receipt itself says (r12, r13: findings follow the evidence, and the sample is
    taken from the hashed run files, not from the receipt's fields); otherwise the newest receipt that passes
    the full re-read counts.
    """
    by_id = {r.get("id"): r for r in receipts}
    stuck = _not_blocked_evidence(root, by_id, defect, head, snapshot, key, env_fp)
    if stuck is not None:
        return by_id.get(stuck["id"]) or stuck, "not-blocked"
    valid = [r for r in receipts if r.get("kind") == "inject" and r.get("schema") == RECEIPT_SCHEMA
             and _belongs(_identity_of(r, []), defect, head, snapshot, key, env_fp)
             and not inject_evidence_problems(r, by_id, root, defect)]
    return (valid[-1], valid[-1]["outcome"]) if valid else None


def _not_blocked_evidence(root: Path, by_id: Dict[str, dict], defect: dict, head: str, snapshot: str, key: str,
                          env_fp: str) -> Optional[dict]:
    """The newest pre-fix run, found from the tool's own files alone, whose hashed identity is this sample and
    whose intact evidence derives not-blocked (r13). No field of any receipt JSON can hide it."""
    directory = _stored_receipts_dir(root)
    found = None
    for path in sorted(directory.glob("*-prefix.construction.json")) if directory.is_dir() else []:
        header, problem = _fact_file(path)
        if not header or problem:
            continue
        stand_in = {k: header.get(k) for k in IDENTITY_KEYS if k != "receipt"}
        stand_in.update(id=header.get("receipt"), reason="回归用例在修复前的产品上跑了，而且仍然通过（按运行证据）")
        if not _belongs(dict(stand_in, env_fp=header.get("env_fp")), defect, head, snapshot, key, env_fp):
            continue
        derived, problems = derive_injection_conclusion(stand_in, by_id, root)
        if not problems and derived["outcome"] == "not-blocked":
            found = stand_in
    return found


def injection_sample(root: Path, defects: List[dict], receipts: List[dict], head: str, snapshot: str, key: str,
                     env_fp: str) -> Tuple[List[dict], List[dict]]:
    """(sample members newest first, skipped not-applicable). Up to 2 members, no picking (§2.5.2)."""
    members, skipped = [], []
    for defect in defects:
        latest = _latest_inject(root, receipts, defect, head, snapshot, key, env_fp)
        if latest and latest[1] == "not-applicable":
            skipped.append(defect)
            continue
        members.append(defect)
        if len(members) == 2:
            break
    return members, skipped


def injection_summary(root: Path, profile: Profile, cid: str, events: List[dict], receipts: List[dict]) -> dict:
    head = gitio.head(root) or ""
    judge = profile.judge(cid) or {}
    snapshot, key, env_fp = code_snapshot(root, profile), judge_key(judge), env_fingerprint(env_record(judge))
    members, skipped = injection_sample(root, machine_defects(events, cid, evidence_checker(root)), receipts, head,
                                        snapshot, key, env_fp)
    by_id = {r.get("id"): r for r in receipts}
    rows = []
    for defect in members:
        found = _latest_inject(root, receipts, defect, head, snapshot, key, env_fp)
        latest, outcome = found if found else (None, "not-run")
        if latest and outcome == "blocked" and latest.get("current_receipt"):
            current = by_id.get(latest["current_receipt"])
            if current is None or receipt_problems(root, profile, cid, current, snapshot=snapshot, head=head):
                outcome = "not-run"  # the current-suite receipt it relied on is no longer valid
        rows.append({"defect": defect["id"], "path": defect.get("path"), "case": defect.get("regression"),
                     "outcome": outcome, "receipt": latest.get("id") if latest else None,
                     "reason": latest.get("reason") if latest else None})
    blocked = [r for r in rows if r["outcome"] == "blocked"]
    not_applicable = []
    for defect in skipped:
        found = _latest_inject(root, receipts, defect, head, snapshot, key, env_fp)
        not_applicable.append({"defect": defect["id"], "kind": (found[0].get("na_kind") if found else None),
                               "receipt": found[0].get("id") if found else None})
    return {
        "taken": len(rows),
        "blocked": len(blocked),
        "proven_paths": sorted({r["path"] for r in blocked if r["path"]}),
        "not_applicable": [d["id"] for d in skipped],
        "not_applicable_rows": not_applicable,
        "samples": rows,
        "proven": bool(rows) and len(blocked) == len(rows),
    }


APPLY_ARGS = ("-c", "apply.whitespace=nowarn", "apply", "--binary", "--whitespace=nowarn")
# What git 2.54 prints when a patch does not match the files (r11, measured on real git; REPORT §1):
#   error: patch failed: <file>:<line>
#   error: <file>: patch does not apply
_PATCH_FAILED = re.compile(r"^error: patch failed: .+:\d+$")
_NOT_APPLY = re.compile(r"^error: .+: patch does not apply$")


def apply_failure_kind(exit_code: Optional[int], stderr: str) -> str:
    """"conflict" only when git says the patch does not match the files: exit 1, every error line is one of the
    two mismatch lines, and `patch does not apply` is among them. Anything else (whitespace checks, config,
    permissions, a missing file, a corrupt or empty patch) is "other"."""
    errors = [line for line in stderr.splitlines() if line.startswith(("error:", "fatal:"))]
    if exit_code == 1 and errors and any(_NOT_APPLY.match(line) for line in errors) \
            and all(_PATCH_FAILED.match(line) or _NOT_APPLY.match(line) for line in errors):
        return "conflict"
    return "other"


def _apply_patch(repo: Path, patch: bytes, reverse: bool) -> Optional[dict]:
    """None when applied, else {command, exit_code, stderr}; git runs with isolated config (r11)."""
    args = list(APPLY_ARGS) + (["-R"] if reverse else []) + ["-"]
    if not patch.strip():
        return {"command": args, "exit_code": None, "stderr": "补丁是空的"}
    code, _, stderr = gitio.run_isolated(repo, *args, input_bytes=patch)
    return None if code == 0 else {"command": args, "exit_code": code, "stderr": stderr.decode("utf-8", "replace")}


def apply_log_conclusion(entry: Optional[dict], receipt_id: Optional[str]) -> Tuple[str, Optional[str]]:
    """("conflict" | "other", problem) from the tool's own apply log (r11, r12): it must be this receipt's
    `<receipt>-prefix.apply.log`, its hash must match, its first line must be the JSON header the tool wrote
    with the tool's own command line, and a conflict also needs the full patch after it."""
    if not isinstance(entry, dict) or Path(entry.get("log") or "").name != f"{receipt_id}-prefix.apply.log":
        return "other", "补丁日志不是工具为这张收据写的"
    data = _log_bytes(entry)
    if data is None:
        return "other", "补丁日志不见了或哈希不对"
    head, _, patch = data.partition(b"\n")
    try:
        header = json.loads(head.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return "other", "补丁日志不是工具写的格式"
    command = header.get("command") if isinstance(header, dict) else None
    if command not in (list(APPLY_ARGS) + ["-"], list(APPLY_ARGS) + ["-R", "-"]):
        return "other", "补丁日志里没有工具写的命令行"
    kind = apply_failure_kind(header.get("exit_code"), str(header.get("stderr") or ""))
    if kind == "conflict" and not (patch.startswith(b"diff --git ") and b"\n@@ " in patch):
        return "other", "补丁日志里没有补丁全文"
    return kind, None


def construct_prefix(root: Path, profile: Profile, cid: str, copy: Copy, defect: dict, log_stem: str = "",
                     identity: Optional[dict] = None) -> dict:
    """Make the copy the pre-fix product. Returns {method, ..., outcome?: not-applicable|pending, reason}."""
    kind, target = parse_fix(defect.get("fix"))  # type: ignore[misc]
    regression = defect.get("regression", "")
    case_file = normalize_relative(path_of(regression)) if path_of(regression) else ""
    head = gitio.head(root)
    if kind == "switch":
        name, sep, value = target.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            return {"method": "switch", "outcome": "pending", "reason": "switch 要写成 switch:<环境变量>=<关闭值>"}
        paths = [normalize_relative(p) for p in profile.components[cid]["paths"]]
        listed = gitio.text(root, "grep", "-l", "-F", "-e", name, head, "--", *paths, optional=True) or ""
        readers = [line.split(":", 1)[1] if ":" in line else line for line in listed.splitlines()]
        product_readers = [p for p in readers if classify_path(p, case_file) == "product"]
        construction = {"method": "switch", "env": {name: value}, "product_readers": product_readers}
        if not product_readers:
            construction.update({"outcome": "pending",
                                 "reason": f"证明不了关掉开关会改变产品行为：本组件的产品代码里没有读 {name}"})
        elif case_file and case_file in readers:
            construction.update({"outcome": "pending",
                                 "reason": f"回归用例自己读开关 {name}，失败可能只是断言了环境变量"})
        return construction
    if kind == "commit":
        commit = gitio.resolve_commit(root, target)
        if not commit:
            return {"method": "revert-fix-commit", "outcome": "pending", "reason": f"修复提交解析不到：{target}"}
        parent = gitio.resolve_commit(root, commit + "^")
        if not parent:
            return {"method": "revert-fix-commit", "outcome": "pending", "reason": "修复提交没有父提交，撤不回"}
        changed = [p for _, p in gitio.diff_name_status(root, parent, commit)]
        ref_a, ref_b, reverse = parent, commit, True
        construction = {"method": "revert-fix-commit", "fix_commit": commit}
    else:
        if not gitio.is_tag(root, target):
            return {"method": "checkout-pre-fix-tag", "outcome": "pending", "reason": f"没有这个标签：{target}"}
        tag_commit = gitio.resolve_commit(root, "refs/tags/" + target)
        changed = [p for _, p in gitio.diff_name_status(root, head, tag_commit) if profile.inside_component(cid, p)]
        ref_a, ref_b, reverse = head, tag_commit, False
        construction = {"method": "checkout-pre-fix-tag", "tag": target, "tag_commit": tag_commit}
    classes = {p: classify_path(p, case_file) for p in changed}
    uncertain = [p for p, c in classes.items() if c == "uncertain"]
    paths = [p for p, c in classes.items() if c == "product"]
    construction.update({"kept_as_current": [p for p, c in classes.items() if c == "test"], "paths": paths})
    if uncertain:
        construction.update({"outcome": "pending", "reason": f"判断不了是不是测试文件：{', '.join(uncertain)}"})
        return construction
    if not paths:
        construction.update({"outcome": "pending", "reason": "修复里没有产品（非测试）路径，造不出修复前的产品"})
        return construction
    # Made in the copy with the isolated configuration and explicit prefixes (r13): no local diff.noprefix.
    patch = gitio.copy_git(copy.repo, "diff", "--binary", "--no-renames", "--no-textconv", "--no-ext-diff",
                           "--src-prefix=a/", "--dst-prefix=b/", ref_a, ref_b, "--", *paths)
    failure = _apply_patch(copy.repo, patch, reverse=reverse)
    if failure is not None:
        log = receipts_dir(root) / f"{log_stem}.apply.log"
        data = json.dumps(dict(identity or {}, **failure), ensure_ascii=False).encode("utf-8") + b"\n" + patch
        write_file(root, log, data, mode="atomic")
        evidence = {"log": str(log), "log_sha256": hashlib.sha256(data).hexdigest()}
        last = (failure["stderr"].strip().splitlines() or ["—"])[-1]
        if apply_failure_kind(failure["exit_code"], failure["stderr"]) == "conflict":
            construction.update({"outcome": "not-applicable", "evidence_log": evidence,
                                 "reason": f"补丁冲突：修复前的产品代码应用不到现行版本上（git：{last}）"})
        else:  # r11: only a patch that does not match is the tool's not-applicable
            construction.update({"outcome": "pending", "evidence_log": evidence, "how": MANUAL_NA,
                                 "reason": f"撤回修复的补丁时 git 失败了，但不是补丁对不上（exit {failure['exit_code']}：{last}），"
                                           "工具不自动认定接口变化"})
        return construction
    stat = gitio.copy_git(copy.repo, "diff", "--stat", "--no-textconv", "--no-ext-diff", "HEAD", "--",
                          *paths).decode("utf-8", "surrogateescape").strip()
    construction["diff_stat"] = stat
    if not stat.strip():
        construction.update({"outcome": "pending", "reason": "修复前的产品和现行产品在非测试路径上没有差异"})
    return construction


def _targeted_problem(result: dict, case: str) -> Optional[str]:
    """Other cases ran; a collection error of the case's own file is not another case (r6 ruling 11)."""
    own_file = path_of(case)
    others = [name for name in (list(result["passed"]) + list(result["failed"]) + result["errors"]
                                + result["skipped"] + result["other"] + result["conflicting"])
              if name != case and not (own_file and name == own_file)]
    if others:
        return f"裁判不支持定向运行：除了 {case} 还跑了 {', '.join(sorted(set(others))[:3])}"
    return None


def _targeted_run(root: Path, profile: Profile, cid: str, commit: str, case: str, work_root: Optional[Path],
                  log_stem: str, construct: Optional[dict] = None, identity: Optional[dict] = None) -> dict:
    """Run one case in a fresh copy (optionally after building the pre-fix product).

    Every fact of the run lands in a tool-written file (r13): the stage logs' headers, and
    `<log_stem>.construction.json` / `<log_stem>.cleanup.json`; each carries `identity`.
    """
    identity = identity or {}
    judge = profile.judge(cid)
    before = gitio.registry(root)
    copy = make_copy(root, commit, work_root)
    outcome: dict = {}
    directory = receipts_dir(root)
    try:
        extra: Dict[str, str] = {}
        if construct is not None:
            built = construct_prefix(root, profile, cid, copy, construct, log_stem, identity)
            outcome["construction"] = built
            _write_fact(root, directory / f"{log_stem}.construction.json", "construction", built, identity)
            extra.update(built.get("env") or {})
            if built.get("outcome"):
                return outcome
        extra[CASE_ENV] = case
        outcome["environment"] = env_record(judge, extra)
        outcome.update(_run_in_copy(root, copy, judge, run_env(copy, judge, extra), log_stem, identity))
        outcome.pop("_text", None)
    finally:
        outcome["cleanup"] = remove_copy(root, copy, before)
        _write_fact(root, directory / f"{log_stem}.cleanup.json", "cleanup", outcome["cleanup"], identity)
    return outcome


def inject(root: Path, profile: Profile, defect_id: str, *, not_applicable: Optional[str] = None,
           evidence: Optional[str] = None, by: Optional[str] = None, work_root: Optional[Path] = None) -> dict:
    if not gitio.head(root):
        raise AgentReadyError("仓库还没有提交，做不了注入测试")
    events = read_events(ledger_path(root, create=False))
    check = evidence_checker(root)
    effective, _ = apply_corrections(events, check)
    defect = next((e for e in effective if e.get("id") == defect_id and e.get("type") == "defect"), None)
    if defect is None:
        raise AgentReadyError(f"账上没有缺陷事件 {defect_id}")
    defect = {k: v for k, v in defect.items() if not k.startswith("_")}
    if defect.get("regression_kind") != "test":
        raise AgentReadyError("人判残余缺陷没有机器回归，不能做注入测试")
    cid = defect["component"]
    if cid not in profile.components:
        raise AgentReadyError(f"profile 里没有组件 {cid}")
    judge = profile.judge(cid)
    if not judge_configured(judge):
        raise AgentReadyError(f"组件 {cid} 没有可运行的 judge.cmd")
    copy_base(root, work_root)
    head = gitio.head(root)
    snapshot = code_snapshot(root, profile)
    receipts = load_receipts(root)
    env_fp = env_fingerprint(env_record(judge))
    members, _ = injection_sample(root, machine_defects(events, cid, check), receipts, head, snapshot, judge_key(judge),
                                  env_fp)
    if defect_id not in [m["id"] for m in members]:
        raise AgentReadyError(f"取样不挑：组件 {cid} 当前应取 {[m['id'] for m in members]}，不是 {defect_id}")
    evidence_path, evidence_anchor = split_pointer(evidence or "")
    evidence_file = Path(evidence_path).expanduser().resolve() if evidence_path else None
    evidence_sha = pointer_digest(Path("/"), f"{evidence_file}#{evidence_anchor}" if evidence_anchor else str(evidence_file)) \
        if evidence_file is not None else None
    if not_applicable is not None and (evidence_sha is None or not (by or "").strip() or not not_applicable.strip()):
        raise AgentReadyError("手工标“不适用”必须带 --by（谁）、原因和 --evidence（能回读的证据文件，或 `文件#小节`）")
    if not_applicable is not None:
        found = _latest_inject(root, receipts, defect, head, snapshot, judge_key(judge), env_fp)
        if found is not None and found[1] == "not-blocked":
            raise AgentReadyError(f"{defect_id} 在当前快照上注入过而且没拦住（{found[0]['id']}），不能改标不适用；"
                                  "快照或缺陷内容变了以后重新注入")
    started = time.monotonic()
    case = defect["regression"]
    receipt = _base_receipt(root, profile, cid, "inject", head)
    receipt.update({"defect": defect_id, "defect_sha256": defect_digest(defect), "fix": defect.get("fix"),
                    "path": defect.get("path"), "case": case})
    if not_applicable is not None:
        receipt.update({"outcome": "not-applicable", "reason": f"评估方标注：{not_applicable}", "na_kind": "manual",
                        "by": by.strip(), "na_reason": not_applicable.strip(),
                        "evidence": {"path": str(evidence_file), "anchor": evidence_anchor,
                                     "sha256": evidence_sha}})  # a `#section` binds that section only (r6 ruling 6)
    else:
        blocked = _preflight(profile, cid)
        if blocked:
            receipt.update({"outcome": "pending", "reason": blocked[0]})
            _add_pending(receipt, *blocked)
        else:
            ran = _run_injection(root, profile, cid, defect, case, head, snapshot, receipts, work_root, receipt["id"])
            receipt["findings"].extend(ran.pop("findings"))
            receipt["pending"].extend(ran.pop("pending"))
            receipt.update(ran)
    cleanups = [part.get("cleanup") for part in (receipt.get("current_run") or {}, receipt.get("prefix") or {})
                if part.get("cleanup")]
    receipt["cleanup_ok"] = all(c["ok"] for c in cleanups)
    if not receipt["cleanup_ok"]:
        receipt["findings"].append({"q": "Q6", "blacklist": False, "text": "副本清理失败：" + "；".join(
            p for c in cleanups for p in c["problems"])})
        if receipt.get("outcome") == "blocked":
            receipt.update({"outcome": "pending", "reason": "副本清理失败"})
    receipt["elapsed_s"] = round(time.monotonic() - started, 3)
    _store(root, receipt)
    # Shown, not stored: its sample rows are conclusions about other receipts (r12).
    receipt["summary"] = injection_summary(root, profile, cid, events, load_receipts(root))
    return receipt


PYTEST_EXIT = {2: "被中断", 3: "内部错误", 4: "用法错误", 5: "没收集到用例"}


def run_problems(ran: dict) -> List[str]:
    """Why one targeted run cannot decide blocked / not-blocked (r6 ruling 9, r7 ruling 11): result, exit code,
    collection and timeout must agree, and pytest's own exit codes 2-5 never decide.

    The same check runs when a receipt is issued and when it is re-read from the logs.
    """
    run = ran.get("run")
    result = ran.get("result") or {}
    if not run:
        return ["没有运行记录"]
    if run.get("timed_out"):
        return ["定向运行超时"]
    if result.get("protocol") == "unknown":
        return ["识别不了通过名单协议"]
    code = run.get("exit_code")
    if result.get("protocol") == "pytest" and code not in (0, 1):
        return [f"pytest 退出码 {code}（{PYTEST_EXIT.get(code, '不是 0 或 1')}）"]
    problems = evidence_problems(result, code)
    if result.get("ambiguous"):
        problems.append("pytest 摘要里有用例名拆不出唯一结果")
    return problems


def _current_passes(root, profile, cid, case, head, snapshot, receipts, work_root, receipt_id, identity=None):
    """Does the case pass on the current version? (None = cannot tell, details)."""
    current, problems = current_receipt(root, profile, cid, receipts, snapshot, head)
    clean = current is not None and not any(f.get("blacklist") for f in current.get("findings") or []) \
        and current.get("commit") == head  # injection reuses only a receipt of this very commit (§2.5.11)
    if clean and not problems and current.get("outcome") == "ran" and (current.get("evidence") or {}).get("ok"):
        return case in current["result"]["passed"], {"receipt": current["id"]}
    ran = _targeted_run(root, profile, cid, head, case, work_root, receipt_id + "-current", identity=identity)
    result = ran.get("result")
    if ran.get("setup") and ran["setup"].get("exit_code") != 0:
        return None, {"run": ran, "reason": "现行版本的 setup 没过"}
    if not result:
        return None, {"run": ran, "reason": "现行版本的定向运行没跑起来"}
    contradictions = run_problems(ran)
    if contradictions:
        return None, {"run": ran, "reason": "现行版本的定向运行不能用来判定：" + "；".join(contradictions)}
    problem = _targeted_problem(result, case)
    if problem:
        return None, {"run": ran, "reason": problem}
    return case in result["passed"], {"run": ran}


_ENVIRONMENT = re.compile(r"No such file or directory|not found|找不到|缺少|Permission denied|权限|EACCES|ENOENT|"
                          r"command not found|No module named|Could not resolve|Connection refused|network", re.I)


def _log_text(entry: Optional[dict]) -> str:
    """A log's output (without the tool's header line); '' when it does not hold."""
    data = _log_bytes(entry)
    return split_log(data)[1].decode("utf-8", "replace") if data is not None else ""


def _current_setup_ok(current: dict, receipts: List[dict]) -> bool:
    """Did the current version's setup succeed in the same environment (the reused receipt or the targeted run)?"""
    if current.get("receipt"):
        source = next((r for r in receipts if r.get("id") == current["receipt"]), {})
    else:
        source = current.get("run") or {}
    setup = source.get("setup")
    return not setup or setup.get("exit_code") == 0


_TYPED = re.compile(r"^([A-Za-z_][\w.]*):")
MANUAL_NA = ("若确认是接口签名变了，用 `verify --inject <缺陷事件号> --not-applicable <原因> --evidence <文件> --by <谁>` "
             "手工标注；否则换一条缺陷样本")


def _manual(stage: str, result: dict, name: str) -> dict:
    """Pending for any pre-fix error the tool does not judge (r10): the stage, the error type pytest's summary
    names (or 未取到), and the way forward. The tool never decides an interface change by itself."""
    message = ((result.get("failed") or {}).get(name) or {}).get("message", "") if result.get("protocol") == "pytest" else ""
    typed = _TYPED.match(message.strip())
    return {"outcome": "pending", "how": MANUAL_NA,
            "reason": f"修复前的产品在{stage}出错（错误类型 {typed.group(1) if typed else '未取到'}），工具不自动认定接口变化"}


def prefix_verdict(setup: Optional[dict], run: Optional[dict], result: dict, case: str, current_setup_ok: bool,
                   setup_text: str, run_text: str) -> dict:
    """Outcome of the pre-fix run, stage by stage. Used to decide and to re-check receipts.

    blocked only for a behaviour assertion that fails; not-blocked only when the pre-fix product really ran the
    case and it passed. Every other pre-fix error is pending with the way forward (r10): the tool's only
    not-applicable is a patch conflict, decided before this run (`construct_prefix`).
    """
    if setup and setup.get("exit_code") != 0:
        environment = _ENVIRONMENT.search(setup_text + run_text)
        if setup.get("timed_out"):
            return {"outcome": "pending", "reason": "修复前的产品 setup 超时", "how": "调大 judge.timeout_s 后重做"}
        if not current_setup_ok:
            return {"outcome": "pending", "reason": "环境或输入问题：现行版本在同一环境也没过 setup",
                    "how": "补齐输入、依赖或权限后重做"}
        verdict = _manual(" setup_cmd 阶段", {}, case)
        if environment:  # r11: the manual way forward stays; an environment hint is added, never instead
            verdict["reason"] += f"；日志里有像环境问题的字样（{environment.group(0)}）"
            verdict["how"] += f"。另外日志里有像环境问题的字样（{environment.group(0)}），也可能是缺输入、依赖或权限，先补齐再重做"
        return verdict
    if not run:
        return {"outcome": "pending", "reason": "缺修复前产品的运行记录", "how": "重做注入"}
    problem = _targeted_problem(result, case)
    if problem:
        return {"outcome": "pending", "reason": problem, "how": "让裁判按 AGENT_READY_CASE 只跑这一条（或把其他用例标 DESELECTED）"}
    own_file = path_of(case)
    if any(own_file and name == own_file for name in result.get("errors", [])):  # the case's file did not collect
        return _manual("收集阶段", result, own_file)
    contradictions = run_problems({"run": run, "result": result})
    if contradictions:  # decided when issuing, with the same check the re-read uses (r6 ruling 9, r7 ruling 11)
        return {"outcome": "pending", "reason": "修复前产品的定向运行不能用来判定：" + "；".join(contradictions),
                "how": "让裁判的结果、退出码和收集一致（pytest 只认退出码 0 和 1）后重做注入"}
    failure = result.get("failed", {}).get(case)
    if failure and failure["kind"] == "error":
        return _manual(" fixture 或 setup 阶段", result, case)
    if case in result.get("passed", []):
        return {"outcome": "not-blocked", "reason": "回归用例在修复前的产品上跑了，而且仍然通过"}
    if failure is None:
        return {"outcome": "pending", "reason": "输出里没有这条回归用例的结果", "how": "核对用例名和裁判输出后重做"}
    if failure["kind"] != "assertion":
        return _manual("用例运行时", result, case)
    return {"outcome": "blocked", "reason": "修复前的产品能构建，产品代码确有差异，回归用例在行为断言上失败，现行版本通过"}


def _run_injection(root, profile, cid, defect, case, head, snapshot, receipts, work_root, receipt_id) -> dict:
    out: Dict[str, object] = {"findings": [], "pending": []}

    def pending(reason: str, how: str) -> dict:
        out.update({"outcome": "pending", "reason": reason})
        out["pending"].append({"reason": reason, "how": how})  # type: ignore[union-attr]
        return out

    reruns = rerun_findings(profile.judge(cid), None, read=_read_commit(root, head))
    if reruns:
        for text in reruns:
            out["findings"].append({"q": "Q3", "blacklist": True, "text": text})  # type: ignore[union-attr]
        return pending("命中失败重跑黑名单，注入结果不可信", "去掉失败重跑参数后重做 verify 和注入")
    judge = profile.judge(cid) or {}
    identity = {"receipt": receipt_id, "defect": defect["id"], "defect_sha256": defect_digest(defect), "case": case,
                "component": cid, "commit": head, "snapshot": snapshot, "judge_key": judge_key(judge),
                "env_fp": env_fingerprint(env_record(judge))}
    passes, current = _current_passes(root, profile, cid, case, head, snapshot, receipts, work_root, receipt_id,
                                      identity)
    out["current_receipt"] = current.get("receipt")
    out["current_run"] = current.get("run") or {}
    if passes is None:
        return pending(current["reason"], "让裁判按 AGENT_READY_CASE 只跑这一条，或先跑 verify 得到有效收据")
    if not passes:
        # Not "not-blocked": nothing about the pre-fix product was shown (r5 ruling 5).
        return pending(f"现行版本这条用例没通过：{case}", "先让现行版本通过这条回归，再做注入")
    ran = _targeted_run(root, profile, cid, head, case, work_root, receipt_id + "-prefix", construct=defect,
                        identity=dict(identity, current_receipt=current.get("receipt")))
    out["prefix"] = ran
    construction = ran.get("construction") or {}
    out["construction"] = construction
    if construction.get("outcome") == "not-applicable":
        out.update({"outcome": "not-applicable", "reason": construction["reason"], "na_kind": "tool",
                    "na_evidence": construction.get("evidence_log")})
        return out
    if construction.get("outcome") == "pending":
        return pending(construction["reason"],
                       construction.get("how") or "更正这条缺陷的 fix，或让修复提交只含能判清的产品和测试路径")
    current_setup_ok = _current_setup_ok(current, receipts)
    verdict = prefix_verdict(ran.get("setup"), ran.get("run"), ran.get("result") or {}, case, current_setup_ok,
                             _log_text(ran.get("setup")), _log_text(ran.get("run")))
    out.update({"outcome": verdict["outcome"], "reason": verdict["reason"]})
    if verdict["outcome"] == "pending":
        return pending(verdict["reason"], verdict.get("how") or "核对后重做注入")
    if out["outcome"] == "not-blocked":
        out["findings"].append({"q": "Q4", "blacklist": False,  # type: ignore[union-attr]
                                "text": f"注入未拦住 {defect['id']}：{out['reason']}"})
    return out
