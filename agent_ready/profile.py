"""`.agent-ready/profile.json`: loading and structural validation (SPEC §2.1, appendix A).

The profile holds only components, pointers to existing project files and
budgets. v2.0 checks structure (known fields, pointer-shaped values); it does
not scan the project for duplicated facts.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from .errors import AgentReadyError, Problems
from .state import read_json

PROFILE_RELATIVE = ".agent-ready/profile.json"
TYPES = ("web-service", "desktop-app", "firmware-hardware", "cli-tool", "library")
RISKS = ("reversible", "costly", "irreversible")
BUDGET_KEYS = ("must_read_bytes", "untracked_max", "worktrees_max")

TOP_REQUIRED = ("version", "components", "must_read", "knowledge", "authority",
                "alignment_records", "temp_roots", "budgets")
COMPONENT_REQUIRED = ("id", "paths", "type", "product", "risk")
COMPONENT_OPTIONAL = ("exclude_paths", "judge", "human_residuals", "interfaces_with")
JUDGE_REQUIRED = ("cmd", "timeout_s", "setup_cmd", "env", "gaps")
JUDGE_OPTIONAL = ("safe_in_copy", "defer_exit", "inputs")
TIERS_KEY = "tiers"
DEFAULT_TIER = "default"

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MAX_POINTER = 200


def profile_path(root: Path) -> Path:
    return root / PROFILE_RELATIVE


def normalize_relative(value: str) -> str:
    """Repo-relative POSIX path without './' or trailing '/'; '' means the repository root."""
    raw = value.strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    raw = raw.rstrip("/")
    return "" if raw in ("", ".") else str(PurePosixPath(raw))


def under(path: str, prefix: str) -> bool:
    """True when repo-relative `path` equals or lies below `prefix` (segment-wise)."""
    return prefix == "" or path == prefix or path.startswith(prefix + "/")


def split_pointer(value: str) -> Tuple[str, str]:
    path, _, anchor = value.partition("#")
    return path.strip(), anchor.strip()


def resolve(root: Path, value: str) -> Path:
    """Profile paths are relative to the repository root unless absolute."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else root / path


def _todo_paths(value, label: str, found: List[str]) -> None:
    if isinstance(value, str):
        if "TODO" in value:
            found.append(label)
    elif isinstance(value, dict):
        for key, item in value.items():
            _todo_paths(item, f"{label}.{key}", found)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _todo_paths(item, f"{label}[{index}]", found)


def _is_todo(value) -> bool:
    return isinstance(value, str) and "TODO" in value


def _unknown(obj: dict, allowed, label: str, problems: Problems) -> None:
    for key in obj:
        if key not in allowed:
            problems.add(f"{label}.{key}: 未知字段（profile 只放组件、指针和预算）")


def _pointer(value, label: str, problems: Problems, *, allow_empty: bool = False) -> None:
    if _is_todo(value):
        return
    if not isinstance(value, str):
        problems.add(f"{label}: 必须是字符串指针 `文件#小节`")
        return
    if not value.strip():
        if not allow_empty:
            problems.add(f"{label}: 不能为空")
        return
    if "\n" in value or "\r" in value or len(value) > MAX_POINTER:
        problems.add(f"{label}: 只写指针 `文件#小节`，不抄原文（单行、不超过 {MAX_POINTER} 字符）")
        return
    if not split_pointer(value)[0]:
        problems.add(f"{label}: 指针缺少文件路径")


def _relative_path(value, label: str, problems: Problems) -> Optional[str]:
    if _is_todo(value):
        return None
    if not isinstance(value, str) or not value.strip():
        problems.add(f"{label}: 必须是非空的相对路径")
        return None
    pure = PurePosixPath(value.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts:
        problems.add(f"{label}: 必须是仓库内的相对路径，不能是绝对路径或含 ..")
        return None
    return normalize_relative(value)


def _string_list(value, label: str, problems: Problems) -> List[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        problems.add(f"{label}: 必须是字符串列表")
        return []
    return list(value)


def _judge(judge, label: str, problems: Problems, *, tier: bool = False) -> None:
    if not isinstance(judge, dict):
        problems.add(f"{label}: 必须是对象 {{cmd, timeout_s, setup_cmd, env, gaps}}")
        return
    _unknown(judge, JUDGE_REQUIRED + JUDGE_OPTIONAL + (() if tier else (TIERS_KEY,)), label, problems)
    for key in JUDGE_REQUIRED:
        if key not in judge:
            problems.add(f"{label}.{key}: 缺少字段")
    cmd = judge.get("cmd")
    if "cmd" in judge and not _is_todo(cmd) and (not isinstance(cmd, str) or not cmd.strip()):
        problems.add(f"{label}.cmd: 必须是非空命令，且能输出通过名单")
    timeout = judge.get("timeout_s")
    if "timeout_s" in judge and not _is_todo(timeout) and (
            isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0):
        problems.add(f"{label}.timeout_s: 必须是正整数（秒）")
    if "setup_cmd" in judge and not _is_todo(judge["setup_cmd"]) and not isinstance(judge["setup_cmd"], str):
        problems.add(f"{label}.setup_cmd: 必须是字符串（可为空）")
    if "env" in judge:
        names = _string_list(judge["env"], f"{label}.env", problems)
        for name in names:
            if not _ENV_NAME.fullmatch(name):
                problems.add(f"{label}.env: 不是合法的环境变量名：{name!r}")
        if len(set(names)) != len(names):
            problems.add(f"{label}.env: 有重复的变量名")
    if "gaps" in judge:
        _pointer(judge["gaps"], f"{label}.gaps", problems, allow_empty=True)
    if "safe_in_copy" in judge and not isinstance(judge["safe_in_copy"], bool):
        problems.add(f"{label}.safe_in_copy: 必须是布尔值（由主人确认）")
    if "defer_exit" in judge:
        codes = judge["defer_exit"]
        if not isinstance(codes, list) or not all(
                isinstance(code, int) and not isinstance(code, bool) and 1 <= code <= 255 for code in codes):
            problems.add(f"{label}.defer_exit: 必须是 1 到 255 的整数列表（延后退出码，不能含 0）")
        elif len(set(codes)) != len(codes):
            problems.add(f"{label}.defer_exit: 有重复的退出码")
    if "inputs" in judge:
        inputs = judge["inputs"]
        if not isinstance(inputs, list) or not inputs:
            problems.add(f"{label}.inputs: 必须是非空的路径列表（不登记就删掉这个字段）")
        else:
            seen = []
            for position, item in enumerate(inputs):
                path = _relative_path(item, f"{label}.inputs[{position}]", problems)
                if path == "":
                    problems.add(f"{label}.inputs[{position}]: 不能是仓库根（要按整个提交判就不写 inputs）")
                elif path is not None:
                    seen.append(path)
            if len(set(seen)) != len(seen):
                problems.add(f"{label}.inputs: 有重复的路径")
    if not tier and TIERS_KEY in judge:
        tiers = judge[TIERS_KEY]
        if not isinstance(tiers, dict):
            problems.add(f"{label}.tiers: 必须是对象 {{<层名>: {{cmd, timeout_s, setup_cmd, env, gaps}}}}")
            return
        for name, item in tiers.items():
            if name == DEFAULT_TIER:
                problems.add(f"{label}.tiers.{name}: 层名 default 留给 judge 本身（默认层），换一个名字")
            elif not _ID.fullmatch(name):
                problems.add(f"{label}.tiers: 层名必须是字母数字开头的标识（可含 . _ -）：{name!r}")
            _judge(item, f"{label}.tiers.{name}", problems, tier=True)


def _component(component, index: int, problems: Problems) -> Optional[str]:
    label = f"components[{index}]"
    if not isinstance(component, dict):
        problems.add(f"{label}: 必须是对象")
        return None
    cid = component.get("id")
    if isinstance(cid, str) and _ID.fullmatch(cid):
        label = f"components[{cid}]"
    _unknown(component, COMPONENT_REQUIRED + COMPONENT_OPTIONAL, label, problems)
    for key in COMPONENT_REQUIRED:
        if key not in component:
            problems.add(f"{label}.{key}: 缺少字段")
    if "id" in component and not (isinstance(cid, str) and _ID.fullmatch(cid)):
        problems.add(f"{label}.id: 必须是字母数字开头的标识（可含 . _ -）")
        cid = None
    if "paths" in component:
        paths = component["paths"]
        if not isinstance(paths, list) or not paths:
            problems.add(f"{label}.paths: 必须是非空列表")
        else:
            for position, item in enumerate(paths):
                _relative_path(item, f"{label}.paths[{position}]", problems)
    if "exclude_paths" in component:
        excludes = component["exclude_paths"]
        if not isinstance(excludes, list):
            problems.add(f"{label}.exclude_paths: 必须是列表")
        else:
            for position, item in enumerate(excludes):
                _relative_path(item, f"{label}.exclude_paths[{position}]", problems)
    ctype = component.get("type")
    if "type" in component and not _is_todo(ctype):
        if isinstance(ctype, list):
            problems.add(f"{label}.type: 只能单选，兼有两种性质的拆成两个组件")
        elif ctype is not None and ctype not in TYPES:
            problems.add(f"{label}.type: 必须是 {' / '.join(TYPES)} 之一，或 null（非产品数据目录）")
    product = component.get("product")
    if "product" in component and not _is_todo(product) and not isinstance(product, bool):
        problems.add(f"{label}.product: 必须是布尔值")
    if ctype is None and "type" in component and product is True:
        problems.add(f"{label}: type 为空的组件只进熵账，不能是产品组件")
    risk = component.get("risk")
    if "risk" in component and not _is_todo(risk) and risk not in RISKS:
        problems.add(f"{label}.risk: 必须是 {' / '.join(RISKS)} 之一")
    if "judge" in component:
        _judge(component["judge"], f"{label}.judge", problems)
    if "human_residuals" in component:
        residuals = component["human_residuals"]
        if not isinstance(residuals, list):
            problems.add(f"{label}.human_residuals: 必须是列表")
        else:
            names = []
            for position, residual in enumerate(residuals):
                rlabel = f"{label}.human_residuals[{position}]"
                if not isinstance(residual, dict):
                    problems.add(f"{rlabel}: 必须是对象 {{name, source}}")
                    continue
                _unknown(residual, ("name", "source"), rlabel, problems)
                name = residual.get("name")
                if not isinstance(name, str) or not name.strip():
                    problems.add(f"{rlabel}.name: 必须有稳定名字，供 defect.regression 引用")
                else:
                    names.append(name)
                if "source" not in residual:
                    problems.add(f"{rlabel}.source: 缺少字段")
                else:
                    _pointer(residual["source"], f"{rlabel}.source", problems)
            if len(set(names)) != len(names):
                problems.add(f"{label}.human_residuals: name 有重复")
    if "interfaces_with" in component:
        _string_list(component["interfaces_with"], f"{label}.interfaces_with", problems)
    return cid


def _overlaps(components: List[dict], problems: Problems) -> None:
    normalized = []
    for component in components:
        if not isinstance(component, dict) or not isinstance(component.get("paths"), list):
            continue
        paths = [normalize_relative(p) for p in component["paths"] if isinstance(p, str) and not _is_todo(p)]
        raw_excludes = component.get("exclude_paths")
        excludes = [normalize_relative(p) for p in (raw_excludes if isinstance(raw_excludes, list) else [])
                    if isinstance(p, str) and not _is_todo(p)]
        normalized.append((component.get("id"), paths, excludes))
        for exclude in excludes:
            if not any(under(exclude, path) and exclude != path for path in paths):
                problems.add(f"components[{component.get('id')}].exclude_paths: {exclude or '.'} 不在本组件的路径之内")
    for i, (a_id, a_paths, a_ex) in enumerate(normalized):
        for b_id, b_paths, b_ex in normalized[i + 1:]:
            for a in a_paths:
                for b in b_paths:
                    if a == b:
                        problems.add(f"components: {a_id} 和 {b_id} 的路径重叠：{a or '.'}")
                    elif under(b, a) and not any(under(b, e) for e in a_ex):
                        problems.add(f"components: {b_id} 的 {b} 落在 {a_id} 的 {a or '.'} 里，"
                                     f"要在 {a_id}.exclude_paths 里排除")
                    elif under(a, b) and not any(under(a, e) for e in b_ex):
                        problems.add(f"components: {a_id} 的 {a} 落在 {b_id} 的 {b or '.'} 里，"
                                     f"要在 {b_id}.exclude_paths 里排除")


def validate_profile_data(data) -> List[str]:
    problems = Problems()
    if not isinstance(data, dict):
        return ["profile: 必须是 JSON 对象"]
    todos: List[str] = []
    _todo_paths(data, "profile", todos)
    for label in todos:
        problems.add(f"{label}: 含 TODO，待主人确认")
    _unknown(data, TOP_REQUIRED, "profile", problems)
    for key in TOP_REQUIRED:
        if key not in data:
            problems.add(f"profile.{key}: 缺少字段")
    if "version" in data and (data["version"] != 2 or isinstance(data["version"], bool)):
        problems.add("profile.version: 必须是 2")
    components = data.get("components")
    ids: List[str] = []
    if "components" in data:
        if not isinstance(components, list) or not components:
            problems.add("profile.components: 必须是非空列表")
            components = []
        for index, component in enumerate(components):
            cid = _component(component, index, problems)
            if cid:
                ids.append(cid)
        duplicates = sorted({cid for cid in ids if ids.count(cid) > 1})
        for cid in duplicates:
            problems.add(f"components: id 重复：{cid}")
        _overlaps(components, problems)
        for component in components:
            if isinstance(component, dict) and isinstance(component.get("interfaces_with"), list):
                for other in component["interfaces_with"]:
                    if isinstance(other, str) and other not in ids:
                        problems.add(f"components[{component.get('id')}].interfaces_with: 没有组件 {other}")
                    elif other == component.get("id"):
                        problems.add(f"components[{component.get('id')}].interfaces_with: 不能指向自己")
    if "must_read" in data:
        for position, item in enumerate(_string_list(data["must_read"], "profile.must_read", problems)):
            _pointer(item, f"profile.must_read[{position}]", problems)
    if "knowledge" in data:
        knowledge = data["knowledge"]
        if not isinstance(knowledge, dict):
            problems.add("profile.knowledge: 必须是对象 {名称: `文件#小节`}")
        else:
            for key, value in knowledge.items():
                _pointer(value, f"profile.knowledge.{key}", problems)
    if "authority" in data:
        authority = data["authority"]
        if not isinstance(authority, dict):
            problems.add("profile.authority: 必须是对象 {source, gates}")
        else:
            _unknown(authority, ("source", "gates"), "profile.authority", problems)
            if "source" not in authority:
                problems.add("profile.authority.source: 缺少字段")
            else:
                _pointer(authority["source"], "profile.authority.source", problems, allow_empty=True)
            if "gates" not in authority:
                problems.add("profile.authority.gates: 缺少字段（没有闸门写 []）")
            else:
                _string_list(authority["gates"], "profile.authority.gates", problems)
    if "alignment_records" in data:
        _pointer(data["alignment_records"], "profile.alignment_records", problems)
    if "temp_roots" in data:
        _string_list(data["temp_roots"], "profile.temp_roots", problems)
    if "budgets" in data:
        budgets = data["budgets"]
        if not isinstance(budgets, dict):
            problems.add("profile.budgets: 必须是对象")
        else:
            _unknown(budgets, BUDGET_KEYS, "profile.budgets", problems)
            for key, value in budgets.items():
                if key in BUDGET_KEYS and not _is_todo(value) and (
                        isinstance(value, bool) or not isinstance(value, int) or value < 0):
                    problems.add(f"profile.budgets.{key}: 必须是非负整数")
    return problems.items if problems.count <= len(problems.items) else problems.items + [
        f"……另有 {problems.count - len(problems.items)} 条"]


def _pointers(data: dict):
    """(label, path) for every file pointer and component path in the profile (temp_roots excluded)."""
    if not isinstance(data, dict):
        return
    for index, item in enumerate(data.get("must_read") or [] if isinstance(data.get("must_read"), list) else []):
        yield f"profile.must_read[{index}]", item
    knowledge = data.get("knowledge")
    if isinstance(knowledge, dict):
        for key, item in knowledge.items():
            yield f"profile.knowledge.{key}", item
    authority = data.get("authority")
    if isinstance(authority, dict):
        yield "profile.authority.source", authority.get("source")
        for index, gate in enumerate(authority.get("gates") or [] if isinstance(authority.get("gates"), list) else []):
            yield f"profile.authority.gates[{index}]", gate
    yield "profile.alignment_records", data.get("alignment_records")
    components = data.get("components")
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, dict):
            continue
        label = f"components[{component.get('id')}]"
        for key in ("paths", "exclude_paths"):
            values = component.get(key)
            for index, item in enumerate(values if isinstance(values, list) else []):
                yield f"{label}.{key}[{index}]", item
        judge = component.get("judge")
        if isinstance(judge, dict):
            yield f"{label}.judge.gaps", judge.get("gaps")
            tiers = judge.get(TIERS_KEY)
            layers = [("judge", judge)] + [(f"judge.tiers.{name}", item) for name, item in
                                           (tiers.items() if isinstance(tiers, dict) else []) if isinstance(item, dict)]
            for prefix, item in layers:
                if prefix != "judge":
                    yield f"{label}.{prefix}.gaps", item.get("gaps")
                inputs = item.get("inputs")
                for index, path in enumerate(inputs if isinstance(inputs, list) else []):
                    yield f"{label}.{prefix}.inputs[{index}]", path
        residuals = component.get("human_residuals")
        for index, residual in enumerate(residuals if isinstance(residuals, list) else []):
            if isinstance(residual, dict):
                yield f"{label}.human_residuals[{index}].source", residual.get("source")


def profile_path_problems(root: Path, data: dict) -> List[str]:
    """Every pointer must stay inside the repository after resolving `..` and symlinks (N23)."""
    problems = []
    real_root = Path(root).resolve()
    for label, value in _pointers(data):
        if not isinstance(value, str) or not value.strip() or _is_todo(value):
            continue
        path_part = split_pointer(value)[0]
        if not path_part:
            continue
        pure = PurePosixPath(path_part.replace("\\", "/"))
        if pure.is_absolute() or Path(path_part).expanduser().is_absolute():
            problems.append(f"{label}: 必须是仓库内的相对路径，不能写绝对路径：{path_part}")
            continue
        if ".." in pure.parts:
            problems.append(f"{label}: 不能用 .. 指到仓库外：{path_part}")
            continue
        if normalize_relative(path_part).startswith(".git/hooks/"):
            continue  # resolved through Git's hook directory, not the working tree
        resolved = (real_root / path_part).resolve()
        if resolved != real_root and real_root not in resolved.parents:
            problems.append(f"{label}: 解析后（含符号链接）落在仓库外：{path_part} → {resolved}")
    return problems


class Profile:
    """A validated profile with path ownership helpers."""

    def __init__(self, data: dict, path: Path):
        self.data = data
        self.path = path
        self.components: Dict[str, dict] = {c["id"]: c for c in data["components"]}
        self._owned = []
        for component in data["components"]:
            excludes = [normalize_relative(p) for p in component.get("exclude_paths") or []]
            for item in component["paths"]:
                self._owned.append((normalize_relative(item), component["id"], excludes))
        # Deepest prefix first, so nested components with exclusions resolve correctly.
        self._owned.sort(key=lambda entry: -len(entry[0]))

    def owner(self, relative: str) -> Optional[str]:
        path = normalize_relative(relative)
        for prefix, cid, excludes in self._owned:
            if under(path, prefix) and not any(under(path, e) for e in excludes):
                return cid
        return None

    def inside_component(self, cid: str, relative: str) -> bool:
        return self.owner(relative) == cid

    def residual_names(self, cid: str) -> List[str]:
        return [r["name"] for r in self.components[cid].get("human_residuals") or []]

    def judge(self, cid: str, tier: str = DEFAULT_TIER) -> Optional[dict]:
        """The judge of one tier; the component's own `judge` is the default tier (SPEC §2.1, F4)."""
        judge = self.components[cid].get("judge")
        if tier == DEFAULT_TIER or not isinstance(judge, dict):
            return judge if tier == DEFAULT_TIER else None
        tiers = judge.get(TIERS_KEY)
        return tiers.get(tier) if isinstance(tiers, dict) else None

    def tier_names(self, cid: str) -> List[str]:
        """Registered tiers of a component, default first."""
        judge = self.components[cid].get("judge")
        tiers = judge.get(TIERS_KEY) if isinstance(judge, dict) else None
        return [DEFAULT_TIER] + (sorted(tiers) if isinstance(tiers, dict) else [])

    @property
    def budgets(self) -> dict:
        return self.data.get("budgets") or {}


def load_profile(root: Path, *, strict: bool = True) -> Profile:
    path = profile_path(root)
    if not path.is_file():
        raise AgentReadyError(f"没有 profile：{PROFILE_RELATIVE}（先运行 init 起草，主人确认后生效）")
    data = read_json(path)
    problems = validate_profile_data(data)
    if not problems:
        problems = profile_path_problems(root, data)
    if problems and strict:
        raise AgentReadyError([f"{PROFILE_RELATIVE}: {item}" for item in problems])
    return Profile(data, path)
