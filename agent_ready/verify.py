"""`verify`: run a component's judge in a detached copy and issue a receipt (SPEC §2.5, §7.1).

Also the manual injection flow `verify --inject <defect-event-id>`: build
"pre-fix product + current tests" from the defect's `fix`, run only that
defect's regression case and decide whether it was stopped (§2.5.3).
"""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from . import gitio
from .errors import AgentReadyError
from .ledger import apply_corrections, parse_fix, read_events, ledger_path
from .passlist import parse_output, path_of
from .profile import Profile, _is_todo, normalize_relative
from .runner import run_shell
from .state import (atomic_write, ensure_outside, format_time, json_text, new_id, parse_time, read_json,
                    repo_state_dir, utc_now)

# Process baseline every command needs; everything else must be declared in judge.env.
BASE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ")
CASE_ENV = "AGENT_READY_CASE"
RERUN_FLAGS = ("--reruns", "--reruns-delay", "--only-rerun", "--rerun-except", "--count", "--repeat-scope",
               "--flake-finder", "--flake-runs", "--force-flaky", "--max-runs", "--retries", "--retry")
_RERUN = re.compile(r"(?<![\w-])(" + "|".join(re.escape(f) for f in RERUN_FLAGS) + r")(?=[=\s'\"]|$)")
_RERUN_PLUGIN = re.compile(r"-p\s*(rerunfailures|flaky|pytest_rerunfailures)\b")
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testing"}
_TEST_FILE = re.compile(r"(^test_.*|.*_test\.\w+$|.*\.test\.\w+$|.*_spec\.\w+$|.*\.spec\.\w+$|^conftest\.py$)")
UNSAFE_REASON = "未确认副本安全"


def is_test_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    if not parts:
        return False
    return any(part in _TEST_DIRS for part in parts[:-1]) or bool(_TEST_FILE.match(parts[-1]))


def judge_configured(judge: Optional[dict]) -> bool:
    return isinstance(judge, dict) and isinstance(judge.get("cmd"), str) and bool(judge["cmd"].strip()) \
        and not _is_todo(judge["cmd"]) and not judge["cmd"].strip().startswith("<")


def judge_key(judge: dict) -> str:
    material = {k: judge.get(k) for k in ("cmd", "timeout_s", "setup_cmd", "env")}
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def build_env(judge: dict, extra: Optional[Dict[str, str]] = None) -> Tuple[Dict[str, str], List[str], dict]:
    env = {name: os.environ[name] for name in BASE_ENV if name in os.environ}
    missing = []
    declared = {}
    for name in judge.get("env") or []:
        if name in os.environ:
            env[name] = os.environ[name]
            declared[name] = hashlib.sha256(os.environ[name].encode("utf-8", "surrogateescape")).hexdigest()[:16]
        else:
            missing.append(name)
    env.update(extra or {})
    record = {"passed_names": sorted(env), "declared_value_sha256": declared,
              "platform": platform.platform(), "python": sys.version.split()[0],
              "git": (gitio.text(Path.cwd(), "--version", optional=True) or "")}
    return env, missing, record


# ---------------------------------------------------------------- negative controls

def _pytest_addopts(copy: Path) -> List[Tuple[str, str]]:
    found = []
    for name, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        path = copy / name
        if path.is_file():
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
            except configparser.Error:
                continue
            if parser.has_option(section, "addopts"):
                found.append((name, parser.get(section, "addopts")))
    pyproject = copy / "pyproject.toml"
    if pyproject.is_file():
        content = pyproject.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"^\[tool\.pytest\.ini_options\]\s*$(.*?)(?=^\[|\Z)", content, re.M | re.S)
        if match:
            found.append(("pyproject.toml [tool.pytest.ini_options]", match.group(1)))
    return found


def rerun_findings(judge: dict, copy: Optional[Path]) -> List[str]:
    findings = []
    for field in ("cmd", "setup_cmd"):
        value = judge.get(field) or ""
        hits = sorted(set(_RERUN.findall(value)) | set(_RERUN_PLUGIN.findall(value)))
        if hits:
            findings.append(f"judge.{field} 带失败重跑参数 {', '.join(hits)}（把不稳定藏起来）")
    if copy is not None:
        for name, text in _pytest_addopts(copy):
            hits = sorted(set(_RERUN.findall(text)) | set(_RERUN_PLUGIN.findall(text)))
            if hits:
                findings.append(f"{name} 的 pytest 配置带失败重跑参数 {', '.join(hits)}（把不稳定藏起来）")
    return findings


def output_findings(profile: Profile, cid: str, parsed: dict) -> List[dict]:
    """Blacklist hits visible in a judge run (§2.6.4, §8.5)."""
    findings = []
    passed = parsed["passed"]
    if not passed:
        findings.append({"q": "Q3", "blacklist": True, "text": "裁判输出 0 个通过用例（等于没查）"})
    if parsed["skipped"] > len(passed):
        findings.append({"q": "Q3", "blacklist": True,
                         "text": f"大量 skip：跳过 {parsed['skipped']} 个，多于通过的 {len(passed)} 个"})
    component = profile.components[cid]
    if component.get("product") and passed:
        located = [path_of(name) for name in passed if path_of(name)]
        if located and not any(profile.inside_component(cid, path) for path in located):
            findings.append({"q": "Q3", "blacklist": True,
                             "text": "产品组件的裁判只跑了组件路径以外的测试（拿别处的测试冒充产品行为验收）"})
    if parsed.get("conflicting"):
        findings.append({"q": "Q3", "blacklist": False,
                         "text": f"同一用例既报通过又报失败：{', '.join(parsed['conflicting'][:5])}"})
    return findings


# ---------------------------------------------------------------- copies

def make_copy(root: Path, commit: str, work_root: Optional[Path]) -> Path:
    base = ensure_outside(root, Path(work_root or tempfile.gettempdir()), "copy location")
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="agent-ready-copy-", dir=str(base)))
    try:
        gitio.git(root, "worktree", "add", "--detach", "--quiet", str(path), commit)
    except AgentReadyError:
        shutil.rmtree(path, ignore_errors=True)
        raise
    return path


def remove_copy(root: Path, path: Path) -> None:
    if gitio.git(root, "worktree", "remove", "--force", str(path), optional=True) is None:
        shutil.rmtree(path, ignore_errors=True)
        gitio.git(root, "worktree", "prune", optional=True)


# ---------------------------------------------------------------- receipts

def receipts_dir(root: Path) -> Path:
    directory = repo_state_dir(root) / "receipts"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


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
    atomic_write(path, json_text(receipt))
    return path


def _base_receipt(root: Path, profile: Profile, cid: str, kind: str, commit: str) -> dict:
    judge = profile.judge(cid) or {}
    return {
        "id": new_id("rc-"),
        "kind": kind,
        "created_at": format_time(utc_now()),
        "created_ns": time.time_ns(),  # ordering within the same second
        "component": cid,
        "commit": commit,
        "tree": gitio.text(root, "rev-parse", commit + "^{tree}"),
        "worktree_dirty": bool(gitio.porcelain_status(root, "no")),
        "judge_key": judge_key(judge),
        "judge": {k: judge.get(k) for k in ("cmd", "timeout_s", "setup_cmd", "env", "gaps", "safe_in_copy")},
        "entry": judge.get("cmd"),
        "profile_sha256": hashlib.sha256(profile.path.read_bytes()).hexdigest(),
    }


def _pending(receipt: dict, reason: str, how: str) -> dict:
    receipt.update({"outcome": "pending", "pending": {"reason": reason, "how": how},
                    "findings": [{"q": "Q3" if receipt["kind"] == "verify" else "Q4", "blacklist": False,
                                  "text": f"待证（{reason}）"}]})
    return receipt


def _preflight(profile: Profile, cid: str, extra_env: Optional[Dict[str, str]] = None):
    judge = profile.judge(cid) or {}
    env, missing, env_record = build_env(judge, extra_env)
    if judge.get("safe_in_copy") is not True:
        return None, env_record, (UNSAFE_REASON, "主人核对裁判和 git 操作的读写、对外访问符合 §2.6 后，"
                                                 "把 judge.safe_in_copy 设为 true 再跑 verify")
    if missing:
        return None, env_record, (f"缺环境变量 {', '.join(missing)}", "设置这些变量后重跑 verify")
    return env, env_record, None


def _run_in_copy(root: Path, copy: Path, judge: dict, env: Dict[str, str], log_stem: str) -> dict:
    """Run setup_cmd then judge.cmd; logs are `<state>/receipts/<log_stem>.{setup,judge}.log`."""
    timeout = judge["timeout_s"]
    record: Dict[str, object] = {"setup": None}
    setup_cmd = (judge.get("setup_cmd") or "").strip()
    if setup_cmd:
        setup = run_shell(setup_cmd, copy, env, timeout, receipts_dir(root) / f"{log_stem}.setup.log")
        record["setup"] = {"exit_code": setup.exit_code, "timed_out": setup.timed_out,
                           "elapsed_s": setup.elapsed_s, "log": str(setup.log)}
        if setup.exit_code != 0:
            return record
    run = run_shell(judge["cmd"], copy, env, timeout, receipts_dir(root) / f"{log_stem}.judge.log")
    output = run.log.read_bytes()
    record["run"] = {"exit_code": run.exit_code, "timed_out": run.timed_out, "elapsed_s": run.elapsed_s,
                     "log": str(run.log), "output_sha256": hashlib.sha256(output).hexdigest()}
    record["result"] = parse_output(output.decode("utf-8", "replace")).as_dict()
    return record


def verify_component(root: Path, profile: Profile, cid: str, *, work_root: Optional[Path] = None) -> dict:
    judge = profile.judge(cid)
    if not judge_configured(judge):
        raise AgentReadyError(f"组件 {cid} 没有可运行的 judge.cmd")
    commit = gitio.head(root)
    if not commit:
        raise AgentReadyError("仓库还没有提交，无法建副本")
    started = time.monotonic()
    receipt = _base_receipt(root, profile, cid, "verify", commit)
    env, env_record, blocked = _preflight(profile, cid)
    receipt["environment"] = env_record
    if blocked:
        _pending(receipt, *blocked)
        receipt["elapsed_s"] = round(time.monotonic() - started, 3)
        _store(root, receipt)
        return receipt
    copy = make_copy(root, commit, work_root)
    try:
        findings = [{"q": "Q3", "blacklist": True, "text": text} for text in rerun_findings(judge, copy)]
        ran = _run_in_copy(root, copy, judge, env, receipt["id"])
    finally:
        remove_copy(root, copy)
    receipt.update(ran)
    setup = ran.get("setup")
    if setup and setup["exit_code"] != 0:
        reason = "setup_cmd 超时" if setup["timed_out"] else f"setup_cmd 失败（exit {setup['exit_code']}）"
        if setup["timed_out"]:
            _pending(receipt, reason, "缩短 setup 或调大 judge.timeout_s 后重跑 verify")
        else:
            receipt["outcome"] = "failed"
            findings.append({"q": "Q3", "blacklist": False, "text": reason})
    else:
        run = ran["run"]
        if run["timed_out"]:
            _pending(receipt, f"裁判超时（{judge['timeout_s']} 秒）", "缩短套件或调大 judge.timeout_s 后重跑 verify")
            findings.append({"q": "Q3", "blacklist": False, "text": f"裁判超时（{judge['timeout_s']} 秒）"})
        else:
            receipt["outcome"] = "ran" if run["exit_code"] == 0 else "failed"
            if run["exit_code"] != 0:
                findings.append({"q": "Q3", "blacklist": False, "text": f"裁判退出码 {run['exit_code']}"})
            findings.extend(output_findings(profile, cid, ran["result"]))
    receipt["findings"] = receipt.get("findings", []) + findings
    receipt["cases"] = len((ran.get("result") or {}).get("passed", []))
    receipt["assertions"] = (ran.get("result") or {}).get("failed", {})
    receipt["elapsed_s"] = round(time.monotonic() - started, 3)
    _store(root, receipt)
    return receipt


# ---------------------------------------------------------------- injection (manual flow)

def machine_defects(events: List[dict], cid: str) -> List[dict]:
    """Machine-checkable defects of a component, newest first (after corrections)."""
    effective, _ = apply_corrections(events)
    defects = [(index, e) for index, e in enumerate(effective) if e.get("type") == "defect"
               and e.get("component") == cid and e.get("regression_kind") == "test"]
    defects.sort(key=lambda pair: (parse_time(pair[1].get("at")) or utc_now(), pair[0]), reverse=True)
    return [{k: v for k, v in d.items() if not k.startswith("_")} for _, d in defects]


def _latest_inject(receipts: List[dict], defect_id: str, commit: str, key: str) -> Optional[dict]:
    matches = [r for r in receipts if r.get("kind") == "inject" and r.get("defect") == defect_id
               and r.get("commit") == commit and r.get("judge_key") == key]
    return matches[-1] if matches else None


def injection_sample(defects: List[dict], receipts: List[dict], commit: str, key: str) -> Tuple[List[dict], List[dict]]:
    """(sample members newest first, skipped not-applicable). Up to 2 members, no picking (§2.5.2)."""
    members, skipped = [], []
    for defect in defects:
        latest = _latest_inject(receipts, defect["id"], commit, key)
        if latest and latest.get("outcome") == "not-applicable":
            skipped.append(defect)
            continue
        members.append(defect)
        if len(members) == 2:
            break
    return members, skipped


def injection_summary(root: Path, profile: Profile, cid: str, events: List[dict], receipts: List[dict]) -> dict:
    commit = gitio.head(root) or ""
    key = judge_key(profile.judge(cid) or {})
    members, skipped = injection_sample(machine_defects(events, cid), receipts, commit, key)
    rows = []
    for defect in members:
        latest = _latest_inject(receipts, defect["id"], commit, key)
        rows.append({"defect": defect["id"], "path": defect.get("path"), "case": defect.get("regression"),
                     "outcome": latest.get("outcome") if latest else "not-run",
                     "receipt": latest.get("id") if latest else None,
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


def _apply_patch(copy: Path, patch: bytes, reverse: bool) -> bool:
    if not patch.strip():
        return False
    args = ["apply", "--binary"] + (["-R"] if reverse else []) + ["-"]
    try:
        gitio.git(copy, *args, input_bytes=patch)
    except AgentReadyError:
        return False
    return True


def construct_prefix(root: Path, profile: Profile, cid: str, copy: Path, defect: dict) -> Tuple[Optional[dict], Optional[str], Dict[str, str]]:
    """Turn the copy into the pre-fix product. Returns (construction, not-applicable reason, extra env)."""
    kind, target = parse_fix(defect.get("fix"))  # type: ignore[misc]
    case_file = normalize_relative(path_of(defect.get("regression", ""))) if path_of(defect.get("regression", "")) else ""
    if kind == "switch":
        name, sep, value = target.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            return None, "switch 要写成 switch:<环境变量>=<关闭值>", {}
        return {"method": "switch", "env": {name: value}}, None, {name: value}
    if kind == "commit":
        commit = gitio.resolve_commit(root, target)
        if not commit:
            return None, f"修复提交解析不到：{target}", {}
        parent = gitio.resolve_commit(root, commit + "^")
        if not parent:
            return None, "修复提交没有父提交，撤不回", {}
        changed = [p for _, p in gitio.diff_name_status(root, parent, commit)]
        paths = [p for p in changed if not is_test_path(p) and normalize_relative(p) != case_file]
        if not paths:
            return None, "修复提交里没有非测试路径", {}
        patch = gitio.git(root, "diff", "--binary", "--no-renames", parent, commit, "--", *paths)
        if not _apply_patch(copy, patch, reverse=True):
            return None, "撤不回：修复提交的非测试改动在现行版本上反向应用失败", {}
        return {"method": "revert-fix-commit", "fix_commit": commit, "paths": paths}, None, {}
    # tag: restore the component's non-test files from the pre-fix tag
    if not gitio.is_tag(root, target):
        return None, f"没有这个标签：{target}", {}
    head = gitio.head(root)
    tag_commit = gitio.resolve_commit(root, "refs/tags/" + target)
    changed = [p for _, p in gitio.diff_name_status(root, head, tag_commit)]
    paths = [p for p in changed if profile.inside_component(cid, p) and not is_test_path(p)
             and normalize_relative(p) != case_file]
    if not paths:
        return None, "修复前的标签和现行版本在本组件的非测试路径上没有差别", {}
    patch = gitio.git(root, "diff", "--binary", "--no-renames", head, tag_commit, "--", *paths)
    if not _apply_patch(copy, patch, reverse=False):
        return None, "撤不回：修复前标签的产品代码应用到现行版本失败", {}
    return {"method": "checkout-pre-fix-tag", "tag": target, "tag_commit": tag_commit, "paths": paths}, None, {}


def _case_passed_now(root, profile, cid, case, commit, receipts, env, work_root, receipt_id):
    key = judge_key(profile.judge(cid) or {})
    for existing in reversed(receipts):
        if existing.get("kind") == "verify" and existing.get("commit") == commit and existing.get("judge_key") == key \
                and existing.get("outcome") == "ran":
            return case in (existing.get("result") or {}).get("passed", []), {"receipt": existing["id"]}
    copy = make_copy(root, commit, work_root)
    try:
        ran = _run_in_copy(root, copy, profile.judge(cid), dict(env, **{CASE_ENV: case}),
                           receipt_id + "-current")
    finally:
        remove_copy(root, copy)
    passed = case in (ran.get("result") or {}).get("passed", [])
    return passed, {"run": ran.get("run"), "setup": ran.get("setup")}


def inject(root: Path, profile: Profile, defect_id: str, *, not_applicable: Optional[str] = None,
           work_root: Optional[Path] = None) -> dict:
    events = read_events(ledger_path(root, create=False))
    effective, _ = apply_corrections(events)
    defect = next((e for e in effective if e.get("id") == defect_id and e.get("type") == "defect"), None)
    if defect is None:
        raise AgentReadyError(f"账上没有缺陷事件 {defect_id}")
    if defect.get("regression_kind") != "test":
        raise AgentReadyError("人判残余缺陷没有机器回归，不能做注入测试")
    cid = defect["component"]
    if cid not in profile.components:
        raise AgentReadyError(f"profile 里没有组件 {cid}")
    judge = profile.judge(cid)
    if not judge_configured(judge):
        raise AgentReadyError(f"组件 {cid} 没有可运行的 judge.cmd")
    commit = gitio.head(root)
    receipts = load_receipts(root)
    members, _ = injection_sample(machine_defects(events, cid), receipts, commit, judge_key(judge))
    if defect_id not in [m["id"] for m in members]:
        raise AgentReadyError(f"取样不挑：组件 {cid} 当前应取 {[m['id'] for m in members]}，不是 {defect_id}")
    started = time.monotonic()
    case = defect["regression"]
    receipt = _base_receipt(root, profile, cid, "inject", commit)
    receipt.update({"defect": defect_id, "fix": defect.get("fix"), "path": defect.get("path"), "case": case})
    if not_applicable:
        receipt.update({"outcome": "not-applicable", "reason": f"评估方标注：{not_applicable}",
                        "environment": build_env(judge)[2], "findings": []})
    else:
        env, env_record, blocked = _preflight(profile, cid)
        receipt["environment"] = env_record
        if blocked:
            _pending(receipt, *blocked)
            receipt["reason"] = blocked[0]
        else:
            receipt.update(_run_injection(root, profile, cid, defect, case, commit, receipts, env, work_root,
                                          receipt["id"]))
    receipt["elapsed_s"] = round(time.monotonic() - started, 3)
    _store(root, receipt)
    receipt["summary"] = injection_summary(root, profile, cid, events, load_receipts(root))
    _store(root, receipt)
    return receipt


def _run_injection(root, profile, cid, defect, case, commit, receipts, env, work_root, receipt_id) -> dict:
    passed_now, current = _case_passed_now(root, profile, cid, case, commit, receipts, env, work_root, receipt_id)
    result: Dict[str, object] = {"current": current, "current_passed": passed_now, "findings": []}
    if not passed_now:
        result.update({"outcome": "not-blocked", "reason": "同一用例在现行版本上没有通过"})
        result["findings"].append({"q": "Q4", "blacklist": False, "text": f"注入未拦住：{case} 在现行版本上不通过"})
        return result
    copy = make_copy(root, commit, work_root)
    try:
        construction, unavailable, extra = construct_prefix(root, profile, cid, copy, defect)
        result["construction"] = construction
        if unavailable:
            result.update({"outcome": "not-applicable", "reason": unavailable})
            return result
        judge = profile.judge(cid)
        ran = _run_in_copy(root, copy, judge, dict(env, **extra, **{CASE_ENV: case}),
                           receipt_id + "-prefix")
    finally:
        remove_copy(root, copy)
    result["prefix"] = {k: ran.get(k) for k in ("setup", "run")}
    setup = ran.get("setup")
    run = ran.get("run")
    parsed = ran.get("result") or {}
    if setup and setup["exit_code"] != 0:
        outcome, reason = "not-blocked", "修复前的产品不能构建（setup 失败）"
    elif run["timed_out"]:
        outcome, reason = "pending", f"注入运行超时（{profile.judge(cid)['timeout_s']} 秒）"
    elif case in parsed.get("passed", []):
        outcome, reason = "not-blocked", "回归用例在修复前的产品上仍然通过"
    elif case not in parsed.get("failed", {}):
        outcome, reason = "not-blocked", "输出里没有这条回归用例的失败记录"
    elif parsed["failed"][case]["kind"] != "assertion":
        outcome, reason = "not-blocked", "失败不在行为断言上（构建、导入或其他错误）"
    elif [name for name in parsed.get("failed", {}) if name != case]:
        outcome, reason = "not-blocked", "别的用例也失败了"
    else:
        outcome, reason = "blocked", "修复前的产品能构建，回归用例在行为断言上失败，现行版本通过"
    result.update({"outcome": outcome, "reason": reason, "case_result": parsed.get("failed", {}).get(case)})
    if outcome == "not-blocked":
        result["findings"].append({"q": "Q4", "blacklist": False, "text": f"注入未拦住 {defect['id']}：{reason}"})
    elif outcome == "pending":
        result["pending"] = {"reason": reason, "how": "调大 judge.timeout_s 或让裁判支持 AGENT_READY_CASE 只跑单条后重做"}
    return result

