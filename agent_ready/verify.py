"""`verify`: run a component's judge in a standalone copy and issue a receipt (SPEC §2.5, §7.1).

Copies are `git clone --shared --no-checkout` clones outside every worktree of
the repository, with their own Git config and no registration in the source
(§2.5.1, v0.8.1). The run gets a fixed baseline environment; host variables
pass only when declared in `judge.env`. After cleanup the copy directory must
be gone and the source's worktree registry and config must be unchanged,
otherwise the command fails and the receipt says so.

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
from .passlist import function_of, parse_output, path_of
from .profile import Profile, _is_todo, normalize_relative, split_pointer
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


def env_fingerprint(record: dict) -> str:
    return _sha(json.dumps(record.get("value_sha256") or {}, sort_keys=True))


def code_snapshot(root: Path, profile: Profile) -> str:
    """HEAD, index, tracked edits and the profile (what a verify receipt is bound to)."""
    return gitio.fingerprint(root, [(gitio.evidence_name(root, profile.path, "profile"), profile.path)])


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


def output_findings(profile: Profile, cid: str, parsed: dict) -> Tuple[List[dict], List[Tuple[str, str]]]:
    """Blacklist hits visible in a judge run (§2.6.4, §8.5); also pending (reason, how) items."""
    findings: List[dict] = []
    pending: List[Tuple[str, str]] = []
    passed = parsed["passed"]
    if parsed["protocol"] != "unknown" and not passed and not parsed.get("names_missing"):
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
        pending.append((f"pytest 摘要里有用例名拆不出唯一结果，既不算通过也不算失败：{lines}",
                        "加 -v，或保留失败详情（不要 --tb=no）后重跑 verify"))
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
    if after["worktree_list"] != before["worktree_list"]:
        problems.append("源仓库的 git worktree list 变了")
    if after["config_sha256"] != before["config_sha256"]:
        problems.append("源仓库的 .git/config 变了")
    return {"run_dir": str(copy.run_dir), "ok": not problems, "problems": problems,
            "registry_before": before, "registry_after": after}


def run_env(copy: Copy, judge: dict, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env, _ = stable_env(judge)
    env.update({"HOME": str(copy.home), "TMPDIR": str(copy.tmp)})
    env.update(extra or {})
    return env


# ---------------------------------------------------------------- receipts

def receipts_dir(root: Path) -> Path:
    return state_subdir(root, "receipts")


def load_receipts(root: Path) -> List[dict]:
    directory = repo_state_dir(root, create=False) / "receipts"
    if not directory.is_dir():
        return []
    receipts = []
    for path in sorted(directory.glob("*.json")):
        try:
            receipts.append(read_json(path))
        except AgentReadyError:
            continue
    receipts.sort(key=lambda r: (r.get("created_ns") or 0, r.get("created_at", ""), r.get("id", "")))
    return receipts


def _store(root: Path, receipt: dict) -> Path:
    path = receipts_dir(root) / f"{receipt['id']}.json"
    atomic_write(root, path, json_text(receipt))
    return path


def _base_receipt(root: Path, profile: Profile, cid: str, kind: str, commit: str) -> dict:
    judge = profile.judge(cid) or {}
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


def _preflight(profile: Profile, cid: str) -> Optional[Tuple[str, str]]:
    judge = profile.judge(cid) or {}
    if judge.get("safe_in_copy") is not True:
        return (UNSAFE_REASON, "主人核对裁判和 git 操作的读写、对外访问符合 §2.6 后，"
                               "把 judge.safe_in_copy 设为 true 再跑 verify")
    _, missing = stable_env(judge)
    if missing:
        return (f"缺环境变量 {', '.join(missing)}", "设置这些变量后重跑 verify")
    return None


def _run_in_copy(root: Path, copy: Copy, judge: dict, env: Dict[str, str], log_stem: str) -> dict:
    """Run setup_cmd then judge.cmd in the copy; logs are `<state>/receipts/<log_stem>.{setup,judge}.log`."""
    timeout = judge["timeout_s"]
    record: Dict[str, object] = {"setup": None, "passed_names": sorted(set(env) | {"PWD"})}  # runner adds PWD
    setup_cmd = (judge.get("setup_cmd") or "").strip()
    if setup_cmd:
        setup = run_shell(setup_cmd, copy.repo, env, timeout, receipts_dir(root) / f"{log_stem}.setup.log",
                          open_log=lambda path: open_write(root, path))
        record["setup"] = {"exit_code": setup.exit_code, "timed_out": setup.timed_out, "elapsed_s": setup.elapsed_s,
                           "log": str(setup.log), "log_sha256": hashlib.sha256(setup.log.read_bytes()).hexdigest()}
        if setup.exit_code != 0:
            return record
    run = run_shell(judge["cmd"], copy.repo, env, timeout, receipts_dir(root) / f"{log_stem}.judge.log",
                    open_log=lambda path: open_write(root, path))
    output = run.log.read_bytes()
    record["run"] = {"exit_code": run.exit_code, "timed_out": run.timed_out, "elapsed_s": run.elapsed_s,
                     "log": str(run.log), "log_sha256": hashlib.sha256(output).hexdigest()}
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
               "collected", "final_counts", "problems", "names_missing", "not_in_code", "ambiguous")


def structured_result(root: Path, commit: str, text: str, digest: Optional[str] = None) -> dict:
    """Parse a raw judge log and drop path-bearing names missing from the candidate commit.

    The same function produces the stored result and re-derives it from the log at status time (P1-1).
    """
    result = parsed_text(text, digest)
    missing = _missing_cases(root, commit, result["passed"])
    result["not_in_code"] = missing
    if missing:
        result["passed"] = [name for name in result["passed"] if name not in missing]
    return result


_LOG_CACHE: Dict[tuple, Tuple[bytes, str]] = {}
_PARSE_CACHE: Dict[str, dict] = {}


def clear_log_cache() -> None:
    """Forget cached log bytes, hashes and parses (each CLI command starts empty)."""
    _LOG_CACHE.clear()
    _PARSE_CACHE.clear()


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
    return parsed_text(read[0].decode("utf-8", "replace"), read[1])


def _log_ok(entry: Optional[dict]) -> bool:
    return _log_bytes(entry) is not None


def raw_log_problems(root: Path, receipt: dict) -> List[str]:
    """Re-derive the result, evidence and outcome from the raw log and compare with what is stored."""
    run = receipt.get("run") or {}
    if receipt.get("setup") and not _log_ok(receipt["setup"]):
        return ["setup 日志不见了或哈希对不上"]
    data = _log_bytes(run)
    if data is None:
        return ["原始运行日志不见了或哈希对不上"]
    again = structured_result(root, receipt["commit"], data.decode("utf-8", "replace"), run["log_sha256"])
    stored = receipt.get("result") or {}
    differing = [key for key in RESULT_KEYS if again.get(key) != stored.get(key)]
    if differing:
        return [f"收据里的结果和原始日志重新解析的不一致（{', '.join(differing)}）"]
    if run.get("timed_out") or again["protocol"] == "unknown":
        expected_ok = False  # no evidence is computed for a run that is pending anyway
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
    if not result["passed"] and exit_code == 0 and result["protocol"] != "unknown" and not result.get("names_missing"):
        problems.append("名单为空但退出码是 0")
    return problems


def verify_component(root: Path, profile: Profile, cid: str, *, work_root: Optional[Path] = None) -> dict:
    judge = profile.judge(cid)
    if not judge_configured(judge):
        raise AgentReadyError(f"组件 {cid} 没有可运行的 judge.cmd")
    commit = gitio.head(root)
    if not commit:
        raise AgentReadyError("仓库还没有提交，无法建副本")
    copy_base(root, work_root)
    started = time.monotonic()
    receipt = _base_receipt(root, profile, cid, "verify", commit)
    blocked = _preflight(profile, cid)
    if blocked:
        receipt["outcome"] = "pending"
        _add_pending(receipt, *blocked)
        receipt["elapsed_s"] = round(time.monotonic() - started, 3)
        _store(root, receipt)
        return receipt
    before = gitio.registry(root)
    copy = make_copy(root, commit, work_root)
    try:
        findings = [{"q": "Q3", "blacklist": True, "text": text} for text in rerun_findings(judge, copy.repo)]
        ran = _run_in_copy(root, copy, judge, run_env(copy, judge), receipt["id"])
    finally:
        receipt["cleanup"] = remove_copy(root, copy, before)
    text = ran.pop("_text", None)
    receipt.update(ran)
    ran["_text"] = text
    receipt["evidence"] = {"ok": False, "problems": ["没有可用的运行结果"]}
    setup = ran.get("setup")
    if setup and setup["exit_code"] != 0:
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
            receipt["outcome"] = "pending"
            _add_pending(receipt, f"裁判超时（{judge['timeout_s']} 秒）", "缩短套件或调大 judge.timeout_s 后重跑 verify")
            findings.append({"q": "Q3", "blacklist": False, "text": f"裁判超时（{judge['timeout_s']} 秒）"})
        elif result["protocol"] == "unknown":
            receipt["outcome"] = "pending"
            _add_pending(receipt, "识别不了通过名单协议",
                         "让 judge.cmd 输出 `PASS <用例>` 行加 `COLLECTED <N>`，或用 pytest -rA / -v")
        else:
            receipt["outcome"] = "ran" if run["exit_code"] == 0 else "failed"
            if run["exit_code"] != 0:
                findings.append({"q": "Q3", "blacklist": False, "text": f"裁判退出码 {run['exit_code']}"})
            if result.get("names_missing"):
                _add_pending(receipt, "pytest 输出里没有通过用例的名字，需要 -rA 或 -v",
                             "给 pytest 加 -rA（或 -v）后重跑 verify")
            elif result["collected"]["count"] is None and result["collected"]["names"] is None:
                _add_pending(receipt, "取不到收集清单，核对不了通过名单",
                             "PASS 协议加一行 `COLLECTED <N>`；pytest 保留最后的计数行")
            problems = evidence_problems(result, run["exit_code"])
            receipt["evidence"] = {"ok": not problems, "problems": problems}
            for text in problems:
                findings.append({"q": "Q3", "blacklist": False, "text": f"证据作废：{text}"})
            more, pending = output_findings(profile, cid, result)
            findings.extend(more)
            for reason, how in pending:
                _add_pending(receipt, reason, how)
    dirty = [path for _, path in gitio.porcelain_status(root, "no") if path != ".agent-ready/profile.json"]
    if dirty:
        receipt["dirty"] = True
        _add_pending(receipt, f"候选含未提交改动（{', '.join(dirty[:3])}），先提交再 verify",
                     "副本跑的是 HEAD，证明不了工作区里的版本；提交后重跑 verify")
    if not receipt["cleanup"]["ok"]:
        findings.append({"q": "Q6", "blacklist": False,
                         "text": "副本清理失败：" + "；".join(receipt["cleanup"]["problems"])})
    receipt["findings"] = receipt.get("findings", []) + findings
    receipt["elapsed_s"] = round(time.monotonic() - started, 3)
    _store(root, receipt)
    return receipt


def receipt_problems(root: Path, profile: Profile, cid: str, receipt: dict, *, snapshot: Optional[str] = None,
                     head: Optional[str] = None) -> List[str]:
    """Why a verify receipt cannot be used as current evidence; [] when it can (P1-1)."""
    problems: List[str] = []
    judge = profile.judge(cid) or {}
    required = ("schema", "id", "kind", "component", "commit", "snapshot", "judge_key", "safe_in_copy",
                "environment", "outcome", "run", "result", "cleanup", "evidence")
    absent = [key for key in required if key not in receipt]
    if absent or receipt.get("schema") != RECEIPT_SCHEMA:
        return [f"收据字段不全或版本不对：{', '.join(absent) or 'schema'}"]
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
    if receipt["commit"] != (head or gitio.head(root)):
        problems.append("提交变了")
    if receipt["snapshot"] != (snapshot or code_snapshot(root, profile)):
        problems.append("快照变了（HEAD、索引、已跟踪文件的改动或 profile）")
    if receipt["judge_key"] != judge_key(judge):
        problems.append("裁判配置变了")
    if receipt["safe_in_copy"] is not True or judge.get("safe_in_copy") is not True:
        problems.append("safe_in_copy 不是 true")
    if env_fingerprint(receipt["environment"]) != env_fingerprint(env_record(judge)):
        problems.append("声明的环境变了")
    if not (receipt["cleanup"] or {}).get("ok"):
        problems.append("副本清理失败")
    if not problems:
        problems.extend(raw_log_problems(root, receipt))
    return problems


def current_receipt(root: Path, profile: Profile, cid: str, receipts: List[dict], snapshot: str,
                    head: Optional[str]) -> Tuple[Optional[dict], List[str]]:
    """Latest verify receipt for the component and why it cannot be used now ([] = usable)."""
    mine = [r for r in receipts if r.get("kind") == "verify" and r.get("component") == cid]
    if not mine:
        return None, ["没有 verify 收据"]
    latest = mine[-1]
    if latest.get("outcome") == "pending" and "run" not in latest:
        return latest, []
    return latest, receipt_problems(root, profile, cid, latest, snapshot=snapshot, head=head)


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


# Every key of an inject receipt that states a conclusion (r12). Re-reading derives all of them from the
# evidence and requires the stored values to be equal, key by key; no other conclusion key may appear.
CONCLUSION_KEYS = ("outcome", "na_kind", "na_evidence", "construction.outcome", "prefix.construction.outcome")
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


def _reparsed(entry: dict) -> Optional[dict]:
    """The result of a stored run re-parsed from its own log (names missing from the commit dropped as stored)."""
    result = _log_result(entry.get("run"))
    if result is None:
        return None
    dropped = set((entry.get("result") or {}).get("not_in_code") or [])
    result["passed"] = [name for name in result["passed"] if name not in dropped]
    return result


def _current_from_evidence(receipt: dict, by_id: Dict[str, dict]) -> Tuple[Optional[bool], bool, List[str]]:
    """(the case passes on the current version — None when undecidable, its setup passed, evidence problems)."""
    case = receipt.get("case", "")
    if receipt.get("current_receipt"):
        reused = by_id.get(receipt["current_receipt"])
        if reused is None:
            return None, False, ["引用的现行套件收据不见了"]
        problems = []
        setup = reused.get("setup")
        if setup and not _log_ok(setup):
            problems.append("引用的现行套件收据的 setup 日志不见了或哈希不对")
        again = _reparsed(reused)
        if again is None:
            problems.append("引用的现行套件收据的 judge 日志不见了或哈希不对")
        if reused.get("outcome") != "ran" or not (reused.get("cleanup") or {}).get("ok") \
                or any(f.get("blacklist") for f in reused.get("findings") or []):
            problems.append("引用的现行套件收据没跑通、清理失败或命中黑名单")
        if problems:
            return None, False, problems
        clean = not evidence_problems(again, (reused.get("run") or {}).get("exit_code"))
        return case in again["passed"] and clean, not setup or setup.get("exit_code") == 0, []
    current = receipt.get("current_run") or {}
    if not current:
        return None, False, ["缺现行版本的证据"]
    setup = current.get("setup")
    if setup and not _log_ok(setup):
        return None, False, ["现行版本运行的 setup 日志不见了或哈希不对"]
    setup_ok = not setup or setup.get("exit_code") == 0
    if not setup_ok:
        return None, False, []
    again = _reparsed(current)
    if again is None:
        return None, setup_ok, ["现行版本运行的 judge 日志不见了或哈希不对"]
    if run_problems(dict(current, result=again)) or _targeted_problem(again, case):
        return None, setup_ok, []
    return case in again["passed"], setup_ok, []


def _manual_problems(receipt: dict) -> List[str]:
    evidence = receipt.get("evidence") or {}
    pointer = (evidence.get("path") or "") + (f"#{evidence['anchor']}" if evidence.get("anchor") else "")
    if not (receipt.get("by") and receipt.get("na_reason")):
        return ["手工标注的不适用缺 by 或 reason"]
    if not evidence.get("path") or pointer_digest(Path("/"), pointer) != evidence.get("sha256"):
        return ["手工标注的不适用依据不见了或内容变了"]
    return []


def derive_injection_conclusion(receipt: dict, by_id: Optional[Dict[str, dict]] = None) -> Tuple[dict, List[str]]:
    """Every conclusion key (CONCLUSION_KEYS) derived from the receipt's evidence, and the evidence problems (r12).

    Evidence: the manual mark (by, reason, `file#section`), the current-version evidence (a reused verify receipt
    re-read in full, or the targeted run's logs), the tool's own apply log re-classified, and the pre-fix run's
    setup and judge logs re-judged by `prefix_verdict`, with both cleanups. What the receipt claims is not used.
    """
    by_id = by_id or {}
    derived: dict = dict.fromkeys(CONCLUSION_KEYS)
    ran_keys = [key for key in ("current_receipt", "current_run", "prefix", "construction") if receipt.get(key)]
    if any(receipt.get(key) is not None for key in ("by", "na_reason", "evidence")):  # a manual mark
        problems = _manual_problems(receipt)
        if ran_keys:
            problems.append(f"手工标注的不适用不能带运行证据（{', '.join(ran_keys)}）")
        derived.update(outcome="not-applicable", na_kind="manual")
        return derived, problems
    derived["outcome"] = "pending"
    prefix = receipt.get("prefix")
    if not (receipt.get("current_receipt") or receipt.get("current_run")):
        return derived, ([f"没有现行版本的证据，却有 {', '.join(ran_keys)}"] if ran_keys else [])  # nothing ran
    passes, setup_ok, problems = _current_from_evidence(receipt, by_id)
    if problems or not passes:
        if prefix or receipt.get("construction"):
            problems = problems + ["现行版本这条用例没有干净地通过，却有修复前产品的构造或运行"]
        return derived, problems
    if not isinstance(prefix, dict):
        return derived, ["现行版本通过了，却缺修复前产品的构造记录"]
    construction = prefix.get("construction") or {}
    log = construction.get("evidence_log")
    if log:
        kind, problem = apply_log_conclusion(log, receipt.get("id"))
        problems = [problem] if problem else []
        if prefix.get("run"):
            problems.append("补丁没打上，却有修复前产品的运行")
        if kind == "conflict":
            derived.update({"outcome": "not-applicable", "na_kind": "tool", "na_evidence": log,
                            "construction.outcome": "not-applicable", "prefix.construction.outcome": "not-applicable"})
        else:
            derived.update({"construction.outcome": "pending", "prefix.construction.outcome": "pending"})
        return derived, problems
    if not prefix.get("run"):  # construction stopped before a run, for a reason other than a failed patch
        derived.update({"construction.outcome": "pending", "prefix.construction.outcome": "pending"})
        return derived, []
    problems = [f"修复前产品运行的 {part} 日志不见了或哈希不对" for part in ("setup", "run")
                if prefix.get(part) and not _log_ok(prefix[part])]
    if construction.get("method") == "switch" and not construction.get("product_readers"):
        problems.append("缺开关影响产品行为的证据")
    elif construction.get("method") != "switch" and not (construction.get("diff_stat") or "").strip():
        problems.append("缺修复前产品与现行产品的差异证据")
    if problems:
        return derived, problems
    verdict = prefix_verdict(prefix.get("setup"), prefix["run"], _log_result(prefix["run"]) or {}, receipt.get("case", ""),
                             setup_ok, _log_text(prefix.get("setup")), _log_text(prefix["run"]))
    cleanups = [part.get("cleanup") or {} for part in (receipt.get("current_run") or {}, prefix) if part]
    outcome = verdict["outcome"]
    if outcome == "blocked" and not all(c.get("ok") for c in cleanups):
        outcome = "pending"  # a failed cleanup never proves anything
    derived["outcome"] = outcome
    return derived, []


def inject_evidence_problems(receipt: dict, by_id: Optional[Dict[str, dict]] = None) -> List[str]:
    """Why an inject receipt cannot be used; [] when it holds (r12).

    Whatever the receipt says (pending included), the conclusion is derived from the evidence
    (`derive_injection_conclusion`); every key in CONCLUSION_KEYS must equal the derived value, and no other
    conclusion-named key may appear anywhere in the receipt.
    """
    derived, problems = derive_injection_conclusion(receipt, by_id)
    problems = list(problems)
    for key in CONCLUSION_KEYS:
        if _field(receipt, key) != derived[key]:
            problems.append(f"收据的结论字段 {key} 是 {_field(receipt, key)!r}，按证据推出的是 {derived[key]!r}")
    problems.extend(f"收据里有清单以外的结论字段 {path}" for path in _stray_conclusions(receipt))
    return problems


def manual_not_applicable(receipts: List[dict]) -> List[dict]:
    """Manually marked not-applicable injections, newest per defect, with whether their evidence still holds."""
    latest: Dict[str, dict] = {}
    for receipt in receipts:
        if receipt.get("kind") == "inject" and receipt.get("na_kind") == "manual":
            latest[receipt.get("defect")] = receipt
    return [{"defect": r.get("defect"), "receipt": r.get("id"), "component": r.get("component"), "by": r.get("by"),
             "reason": r.get("na_reason"), "evidence": (r.get("evidence") or {}).get("path", "") + (
                 f"#{r['evidence']['anchor']}" if (r.get("evidence") or {}).get("anchor") else ""),
             "valid": not inject_evidence_problems(r, {x.get("id"): x for x in receipts})} for r in latest.values()]


def _same_sample(receipt: dict, defect: dict, head: str, snapshot: str, key: str, env_fp: str) -> bool:
    return (receipt.get("kind") == "inject" and receipt.get("schema") == RECEIPT_SCHEMA
            and receipt.get("defect") == defect["id"] and receipt.get("defect_sha256") == defect_digest(defect)
            and receipt.get("commit") == head and receipt.get("snapshot") == snapshot
            and receipt.get("judge_key") == key and env_fingerprint(receipt.get("environment") or {}) == env_fp)


def _latest_inject(receipts: List[dict], defect: dict, head: str, snapshot: str, key: str,
                   env_fp: str) -> Optional[Tuple[dict, str]]:
    """(receipt, outcome) of the injection that counts for this sample, or None.

    A not-blocked result derived from intact evidence on this snapshot and defect content stays until either
    changes (N15), even when the receipt itself was altered (r12: findings follow the evidence); otherwise the
    newest receipt that passes the re-read counts.
    """
    by_id = {r.get("id"): r for r in receipts}
    valid, stuck = [], []
    for receipt in receipts:
        if not _same_sample(receipt, defect, head, snapshot, key, env_fp):
            continue
        derived, problems = derive_injection_conclusion(receipt, by_id)
        if not problems and derived["outcome"] == "not-blocked":
            stuck.append(receipt)
        if not inject_evidence_problems(receipt, by_id):
            valid.append(receipt)
    if stuck:
        return stuck[-1], "not-blocked"
    return (valid[-1], valid[-1]["outcome"]) if valid else None


def injection_sample(defects: List[dict], receipts: List[dict], head: str, snapshot: str, key: str,
                     env_fp: str) -> Tuple[List[dict], List[dict]]:
    """(sample members newest first, skipped not-applicable). Up to 2 members, no picking (§2.5.2)."""
    members, skipped = [], []
    for defect in defects:
        latest = _latest_inject(receipts, defect, head, snapshot, key, env_fp)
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
    members, skipped = injection_sample(machine_defects(events, cid, evidence_checker(root)), receipts, head, snapshot,
                                        key, env_fp)
    by_id = {r.get("id"): r for r in receipts}
    rows = []
    for defect in members:
        found = _latest_inject(receipts, defect, head, snapshot, key, env_fp)
        latest, outcome = found if found else (None, "not-run")
        if latest and outcome == "blocked" and latest.get("current_receipt"):
            current = by_id.get(latest["current_receipt"])
            if current is None or receipt_problems(root, profile, cid, current, snapshot=snapshot, head=head):
                outcome = "not-run"  # the current-suite receipt it relied on is no longer valid
        rows.append({"defect": defect["id"], "path": defect.get("path"), "case": defect.get("regression"),
                     "outcome": outcome, "receipt": latest.get("id") if latest else None,
                     "reason": latest.get("reason") if latest else None})
    blocked = [r for r in rows if r["outcome"] == "blocked"]
    return {
        "taken": len(rows),
        "blocked": len(blocked),
        "proven_paths": sorted({r["path"] for r in blocked if r["path"]}),
        "not_applicable": [d["id"] for d in skipped],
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


def construct_prefix(root: Path, profile: Profile, cid: str, copy: Copy, defect: dict, log_stem: str = "") -> dict:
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
    patch = gitio.copy_git(root, "diff", "--binary", "--no-renames", "--no-textconv", "--no-ext-diff", ref_a, ref_b,
                           "--", *paths)
    failure = _apply_patch(copy.repo, patch, reverse=reverse)
    if failure is not None:
        log = receipts_dir(root) / f"{log_stem}.apply.log"
        data = json.dumps(failure, ensure_ascii=False).encode("utf-8") + b"\n" + patch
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
                  log_stem: str, construct: Optional[dict] = None) -> dict:
    """Run one case in a fresh copy (optionally after building the pre-fix product)."""
    judge = profile.judge(cid)
    before = gitio.registry(root)
    copy = make_copy(root, commit, work_root)
    outcome: dict = {}
    try:
        extra: Dict[str, str] = {}
        if construct is not None:
            built = construct_prefix(root, profile, cid, copy, construct, log_stem)
            outcome["construction"] = built
            extra.update(built.get("env") or {})
            if built.get("outcome"):
                return outcome
        extra[CASE_ENV] = case
        outcome["environment"] = env_record(judge, extra)
        outcome.update(_run_in_copy(root, copy, judge, run_env(copy, judge, extra), log_stem))
        outcome.pop("_text", None)
    finally:
        outcome["cleanup"] = remove_copy(root, copy, before)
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
    members, _ = injection_sample(machine_defects(events, cid, check), receipts, head, snapshot, judge_key(judge), env_fp)
    if defect_id not in [m["id"] for m in members]:
        raise AgentReadyError(f"取样不挑：组件 {cid} 当前应取 {[m['id'] for m in members]}，不是 {defect_id}")
    evidence_path, evidence_anchor = split_pointer(evidence or "")
    evidence_file = Path(evidence_path).expanduser().resolve() if evidence_path else None
    evidence_sha = pointer_digest(Path("/"), f"{evidence_file}#{evidence_anchor}" if evidence_anchor else str(evidence_file)) \
        if evidence_file is not None else None
    if not_applicable is not None and (evidence_sha is None or not (by or "").strip() or not not_applicable.strip()):
        raise AgentReadyError("手工标“不适用”必须带 --by（谁）、原因和 --evidence（能回读的证据文件，或 `文件#小节`）")
    if not_applicable is not None:
        found = _latest_inject(receipts, defect, head, snapshot, judge_key(judge), env_fp)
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


def _current_passes(root, profile, cid, case, head, snapshot, receipts, work_root, receipt_id):
    """Does the case pass on the current version? (None = cannot tell, details)."""
    current, problems = current_receipt(root, profile, cid, receipts, snapshot, head)
    clean = current is not None and not any(f.get("blacklist") for f in current.get("findings") or [])
    if clean and not problems and current.get("outcome") == "ran" and (current.get("evidence") or {}).get("ok"):
        return case in current["result"]["passed"], {"receipt": current["id"]}
    ran = _targeted_run(root, profile, cid, head, case, work_root, receipt_id + "-current")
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
    data = _log_bytes(entry)
    return data.decode("utf-8", "replace") if data is not None else ""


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
    passes, current = _current_passes(root, profile, cid, case, head, snapshot, receipts, work_root, receipt_id)
    out["current_receipt"] = current.get("receipt")
    out["current_run"] = current.get("run") or {}
    if passes is None:
        return pending(current["reason"], "让裁判按 AGENT_READY_CASE 只跑这一条，或先跑 verify 得到有效收据")
    if not passes:
        # Not "not-blocked": nothing about the pre-fix product was shown (r5 ruling 5).
        return pending(f"现行版本这条用例没通过：{case}", "先让现行版本通过这条回归，再做注入")
    ran = _targeted_run(root, profile, cid, head, case, work_root, receipt_id + "-prefix", construct=defect)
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
    out["current_setup_ok"] = current_setup_ok
    verdict = prefix_verdict(ran.get("setup"), ran.get("run"), ran.get("result") or {}, case, current_setup_ok,
                             _log_text(ran.get("setup")), _log_text(ran.get("run")))
    out.update({"outcome": verdict["outcome"], "reason": verdict["reason"]})
    if verdict["outcome"] == "pending":
        return pending(verdict["reason"], verdict.get("how") or "核对后重做注入")
    failure = (ran.get("result") or {}).get("failed", {}).get(case)
    out["case_result"] = failure
    if out["outcome"] == "not-blocked":
        out["findings"].append({"q": "Q4", "blacklist": False,  # type: ignore[union-attr]
                                "text": f"注入未拦住 {defect['id']}：{out['reason']}"})
    return out
