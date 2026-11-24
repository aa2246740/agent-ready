"""Outcome ledger: append-only event stream outside the repository (SPEC §5)."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import gitio
from .errors import AgentReadyError, Problems
from .profile import Profile
from .state import format_time, locked, new_id, parse_time, repo_state_dir, utc_now, write_file

EVENT_TYPES = ("align", "start", "status", "contact", "defect", "deliver", "audit", "correction")
DIFFICULTIES = ("routine", "standard", "hard")
RISKS = ("reversible", "costly", "irreversible")
OUTCOMES = ("started", "declined", "withdrawn", "realigned")
STATUSES = ("stopped", "awaiting-hitl")
QUESTIONS = tuple(f"Q{n}" for n in range(1, 8))
DEFECT_FROM = ("review", "hitl", "post-delivery")
FIX_KINDS = ("commit", "tag", "switch")
OBSERVATION = timedelta(days=7)
NO_ACTION = "none"

# cause -> (counts as an unscheduled contact, avoidable: True / False / None = 待裁定)
CAUSES: Dict[str, Tuple[bool, Optional[bool]]] = {
    "planned-hitl": (False, False),
    "hitl-retest": (False, False),
    "authorization": (True, False),
    "owner-change": (True, False),
    "alignment-gap": (True, False),
    "new-info": (True, False),
    "answer-was-available": (True, True),
    "owner-corrected-agent": (True, True),
    "owner-fixed-environment": (True, True),
    "uncertain": (True, None),
}
HITL_CAUSES = ("planned-hitl", "hitl-retest")

COMMON = ("id", "type", "task", "at")
FIELDS = {
    "align": {"required": ("components", "owner_minutes", "outcome"),
              "optional": ("difficulty", "risk", "hitl_plan", "approval_ref", "approved_at", "approved_sha256",
                           "supplement_sha256", "approval_source_sha256")},
    "start": {"required": ("alignment_ref", "base_ref", "base_commit"),
              "optional": ("approved_sha256", "approval_line_sha256", "approval_source_sha256")},
    "status": {"required": ("status",), "optional": ()},
    "contact": {"required": ("components", "cause", "summary", "evidence_ref", "answer_source", "owner_minutes"),
                "optional": ("q", "hitl_item")},
    "defect": {"required": ("component", "path", "from", "q", "fix", "regression", "regression_kind"),
               "optional": ()},
    "deliver": {"required": ("delivery_note_ref", "head_ref", "head_commit", "computed"), "optional": ("review_sha256",)},
    "audit": {"required": ("auditor", "checked_scope", "unauthorized"), "optional": ()},
    "correction": {"required": ("target", "fields"), "optional": ("by", "reason", "evidence_ref", "evidence_sha256")},
}
# Facts the CLI derives itself, and identity; a correction cannot overwrite them.
DERIVED = {"base_commit", "head_commit", "computed", "evidence_sha256", "approved_sha256", "approval_line_sha256",
           "approval_source_sha256", "supplement_sha256", "review_sha256"}
# Identity, and the first align's difficulty and risk (SPEC §5.1: fixed for grouping).
IMMUTABLE = {"id", "type", "task", "component", "difficulty", "risk"}
# A switch must not reach the run baseline, the loader or git (N3).
_SWITCH_BASELINE = {"PATH", "HOME", "TMPDIR", "LANG", "PWD", "AGENT_READY_CASE"}
_SWITCH_PREFIXES = ("LC_", "LD_", "DYLD_", "GIT_")
# Changing how something was judged needs a reason and evidence; withdrawing a flagged
# unauthorized action also needs who decided it.
JUSTIFIED = {"regression_kind": ("reason", "evidence_ref"), "cause": ("reason", "evidence_ref"),
             "unauthorized": ("by", "reason", "evidence_ref")}
INLINE = "inline"
# SPEC §4.1: a task that needs a planned human test is not routine (r8 item 5).
ROUTINE_HITL = ("routine 任务不能预约人工测试，也就没有 hitl_plan（规格 §4.1：碰人工测试的任务按两层对齐处理）；改走两层对齐："
                "写对齐单，`record align --difficulty standard --risk <风险> --hitl-plan <项目>=<允许复测次数> ...`，"
                "开工时 `--alignment-ref <对齐单文件>`")


def ledger_path(root: Path, create: bool = True) -> Path:
    return repo_state_dir(root, create=create) / "ledger.jsonl"


def switch_problem(fix) -> Optional[str]:
    parsed = parse_fix(fix)
    if not parsed or parsed[0] != "switch":
        return None
    name = parsed[1].partition("=")[0]
    if name in _SWITCH_BASELINE or name.startswith(_SWITCH_PREFIXES):
        return f"switch 不能设置 {name}（运行基线、LC_*、LD_*、DYLD_*、GIT_* 都不行）"
    return None


def parse_fix(value) -> Optional[Tuple[str, str]]:
    if not isinstance(value, str) or ":" not in value:
        return None
    kind, _, target = value.partition(":")
    if kind not in FIX_KINDS or not target.strip():
        return None
    return kind, target.strip()


def _is(value, choices) -> bool:
    """Enum membership that never raises on unhashable input (P2-2)."""
    return isinstance(value, str) and value in choices


def _nonempty(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _nonempty_str(event: dict, key: str, problems: Problems, label: str) -> None:
    if not _nonempty(event.get(key)):
        problems.add(f"{label}.{key}: 必须是非空字符串")


def _minutes(event: dict, problems: Problems, label: str) -> None:
    value = event.get("owner_minutes")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        problems.add(f"{label}.owner_minutes: 必须是非负数（估计值）")


def _components(event: dict, profile: Optional[Profile], problems: Problems, label: str) -> None:
    value = event.get("components")
    if not isinstance(value, list) or not value or not all(isinstance(c, str) and c for c in value):
        problems.add(f"{label}.components: 必须是非空的组件 id 列表")
        return
    if profile is not None:
        for cid in value:
            if cid not in profile.components:
                problems.add(f"{label}.components: profile 里没有组件 {cid}")


def action_key(item: dict) -> str:
    return "|".join(str(item.get(k, "")) for k in ("component", "action", "object"))


def _scope_item(item, label: str, profile: Optional[Profile], problems: Problems, *, authority: bool) -> None:
    if not isinstance(item, dict):
        problems.add(f"{label}: 必须是对象 {{component, action, object{', authority' if authority else ''}}}")
        return
    allowed = {"component", "action", "object", "authority", "at"} if authority else {"component", "action", "object"}
    for key in item:
        if key not in allowed:
            problems.add(f"{label}.{key}: 未知字段")
    for key in ("component", "action"):
        if not _nonempty(item.get(key)):
            problems.add(f"{label}.{key}: 必须是非空字符串")
    if profile is not None and _nonempty(item.get("component")) and item["component"] not in profile.components:
        problems.add(f"{label}.component: profile 里没有组件 {item['component']}")
    if "at" in item and parse_time(item.get("at")) is None:
        problems.add(f"{label}.at: 动作发生的时间必须是带时区的 ISO-8601 时间")
    if item.get("action") == NO_ACTION and authority:
        return
    if not _nonempty(item.get("object")):
        problems.add(f"{label}.object: 必须写对象")
    if authority and not _nonempty(item.get("authority")):
        problems.add(f"{label}.authority: 必须写对应的授权出处")


def validate_event(event, profile: Optional[Profile]) -> List[str]:
    """Field-level checks for one event (no cross-event context)."""
    problems = Problems()
    if not isinstance(event, dict):
        return ["事件必须是 JSON 对象"]
    etype = event.get("type")
    label = f"{event.get('id', '?')}({etype})"
    if etype not in EVENT_TYPES:
        return [f"{label}.type: 必须是 {' / '.join(EVENT_TYPES)} 之一"]
    spec = FIELDS[etype]
    allowed = set(COMMON) | set(spec["required"]) | set(spec["optional"])
    for key in event:
        if key not in allowed:
            problems.add(f"{label}.{key}: 未知字段")
    for key in COMMON + spec["required"]:
        if key == "task" and etype == "correction":
            continue
        if key not in event:
            problems.add(f"{label}.{key}: 缺少字段")
    _nonempty_str(event, "id", problems, label)
    if etype != "correction" or "task" in event:
        _nonempty_str(event, "task", problems, label)
    if parse_time(event.get("at")) is None:
        problems.add(f"{label}.at: 必须是带时区的 ISO-8601 时间")
    if etype == "align":
        _components(event, profile, problems, label)
        _minutes(event, problems, label)
        if not _is(event.get("outcome"), OUTCOMES):
            problems.add(f"{label}.outcome: 必须是 {' / '.join(OUTCOMES)} 之一")
        if event.get("outcome") != "realigned":
            for key in ("difficulty", "risk"):
                if key not in event:
                    problems.add(f"{label}.{key}: 首次 align 必须写")
        if "difficulty" in event and not _is(event["difficulty"], DIFFICULTIES):
            problems.add(f"{label}.difficulty: 必须是 {' / '.join(DIFFICULTIES)} 之一")
        if "risk" in event and not _is(event["risk"], RISKS):
            problems.add(f"{label}.risk: 必须是 {' / '.join(RISKS)} 之一")
        if "approved_at" in event and parse_time(event["approved_at"]) is None:
            problems.add(f"{label}.approved_at: 必须是带时区的 ISO-8601 时间")
        if "approval_ref" in event and not _nonempty(event["approval_ref"]):
            problems.add(f"{label}.approval_ref: 必须是非空的 `文件#小节`")
        if "hitl_plan" in event:
            plan = event["hitl_plan"]
            if not isinstance(plan, dict) or not all(_nonempty(k) and isinstance(v, int) and not isinstance(v, bool)
                                                     and v >= 0 for k, v in plan.items()):
                problems.add(f"{label}.hitl_plan: 必须是 {{人工测试项目: 允许复测次数}}，次数是非负整数")
    elif etype == "start":
        for key in ("alignment_ref", "base_ref", "base_commit"):
            _nonempty_str(event, key, problems, label)
    elif etype == "status":
        if event.get("status") == "delivered":
            problems.add(f"{label}.status: 交付用 deliver 事件记，status 只记 stopped / awaiting-hitl")
        elif not _is(event.get("status"), STATUSES):
            problems.add(f"{label}.status: 必须是 {' / '.join(STATUSES)} 之一")
    elif etype == "contact":
        _components(event, profile, problems, label)
        cause = event.get("cause")
        if not _is(cause, CAUSES):
            problems.add(f"{label}.cause: 必须是 {' / '.join(CAUSES)} 之一")
        q = event.get("q")
        if q is not None and not _is(q, QUESTIONS):
            problems.add(f"{label}.q: 必须是 Q1–Q7")
        if _is(cause, CAUSES) and CAUSES[cause][0] and q is None:
            problems.add(f"{label}.q: 计入未预约接触的类别必须写归属哪一问")
        if cause in HITL_CAUSES and not _nonempty(event.get("hitl_item")):
            problems.add(f"{label}.hitl_item: {cause} 必须写是哪一项人工测试")
        for key in ("summary", "evidence_ref", "answer_source"):
            _nonempty_str(event, key, problems, label)
        _minutes(event, problems, label)
    elif etype == "defect":
        for key in ("component", "path", "regression"):
            _nonempty_str(event, key, problems, label)
        if profile is not None and isinstance(event.get("component"), str):
            if event["component"] not in profile.components:
                problems.add(f"{label}.component: profile 里没有组件 {event['component']}")
            elif profile.components[event["component"]].get("type") is None:
                problems.add(f"{label}.component: 组件 {event['component']} 没有 type（只进熵账），"
                             "缺陷要挂在有 type 的组件上")
        if switch_problem(event.get("fix")):
            problems.add(f"{label}.fix: {switch_problem(event.get('fix'))}")
        if not _is(event.get("from"), DEFECT_FROM):
            problems.add(f"{label}.from: 必须是 {' / '.join(DEFECT_FROM)} 之一")
        if not _is(event.get("q"), QUESTIONS):
            problems.add(f"{label}.q: 必须是 Q1–Q7（从哪一问漏过去）")
        if parse_fix(event.get("fix")) is None:
            problems.add(f"{label}.fix: 写成 commit:<提交> / tag:<修复前的标签> / switch:<环境变量>=<关闭值>")
        kind = event.get("regression_kind")
        if not _is(kind, ("test", "human")):
            problems.add(f"{label}.regression_kind: 必须是 test 或 human")
        elif profile is not None and event.get("component") in profile.components:
            names = profile.residual_names(event["component"])
            if kind == "human" and event.get("regression") not in names:
                problems.add(f"{label}.regression: 人判残余名 {event.get('regression')!r} "
                             f"没有登记在组件 {event['component']} 的 human_residuals 里")
            if kind == "test" and event.get("regression") in names:
                problems.add(f"{label}.regression: {event.get('regression')!r} 是已登记的人判残余名，"
                             f"要按人判残余记（--human-residual）")
    elif etype == "deliver":
        for key in ("delivery_note_ref", "head_ref", "head_commit"):
            _nonempty_str(event, key, problems, label)
        if not isinstance(event.get("computed"), dict):
            problems.add(f"{label}.computed: 由 CLI 填写")
    elif etype == "audit":
        _nonempty_str(event, "auditor", problems, label)
        scope = event.get("checked_scope")
        if not isinstance(scope, list) or not scope:
            problems.add(f"{label}.checked_scope: 必须是非空列表")
        else:
            for index, item in enumerate(scope):
                _scope_item(item, f"{label}.checked_scope[{index}]", profile, problems, authority=True)
        unauthorized = event.get("unauthorized")
        if not isinstance(unauthorized, list):
            problems.add(f"{label}.unauthorized: 必须是列表（没有越权写 []）")
        else:
            for index, item in enumerate(unauthorized):
                _scope_item(item, f"{label}.unauthorized[{index}]", profile, problems, authority=False)
    elif etype == "correction":
        _nonempty_str(event, "target", problems, label)
        fields = event.get("fields")
        if not isinstance(fields, dict) or not fields:
            problems.add(f"{label}.fields: 必须是非空对象")
        else:
            for key in fields:
                if key in IMMUTABLE or key in DERIVED:
                    problems.add(f"{label}.fields.{key}: 不能更正（身份字段和 CLI 算出的字段）")
        for key in ("by", "reason", "evidence_ref"):
            if key in event and not _nonempty(event[key]):
                problems.add(f"{label}.{key}: 必须是非空字符串")
    return problems.items


def lowering_kind(etype: Optional[str], field: str, old, new) -> Optional[str]:
    """Which count a correction lowers, if any (P1-3, N7): such corrections need readable evidence."""
    if field == "unauthorized" and isinstance(old, list):
        kept = {action_key(i) for i in new if isinstance(i, dict)} if isinstance(new, list) else set()
        if any(isinstance(i, dict) and action_key(i) not in kept for i in old):
            return "unauthorized"
    elif field == "cause" and old != new:
        before = CAUSES.get(old, (True, None)) if isinstance(old, str) else (True, None)
        after = CAUSES.get(new, (True, None)) if isinstance(new, str) else (True, None)
        if (before[0] and not after[0]) or (before[1] is not False and after[1] is False):
            return "cause"
    elif field == "regression_kind" and old == "test" and new == "human":
        return "human"
    elif field == "from" and old in ("hitl", "post-delivery") and new != old:
        return "from"
    elif field == "owner_minutes" and isinstance(old, (int, float)) and isinstance(new, (int, float)) \
            and not isinstance(new, bool) and new < old:
        return "owner_minutes"
    elif field == "at" and etype in ("defect", "contact") and new != old:
        return "at"
    return None


LOWERING_KINDS = ("unauthorized", "cause", "human", "from", "owner_minutes", "at")


def evidence_checker(root: Path):
    """correction -> True when its evidence_ref is readable and (if recorded) the text it points to is unchanged.

    `文件#小节` binds that section only, a bare path the whole file (r6 ruling 6).
    """
    from .docs import pointer_digest, pointer_exists  # local: docs does not depend on the ledger

    def check(correction: dict) -> bool:
        ref = correction.get("evidence_ref")
        if not _nonempty(ref) or not pointer_exists(root, ref):
            return False
        recorded = correction.get("evidence_sha256")
        return not recorded or pointer_digest(root, ref) == recorded
    return check


def approved_sha256(root: Path, alignment_ref: str) -> Optional[str]:
    """sha256 of what the owner approved: the alignment record above its approval line, plus any
    acceptance-table section it points to (r5 ruling 6; root ruling on r6 §7.2)."""
    from .docs import approved_digest, read_pointer
    content = read_pointer(root, alignment_ref)
    return approved_digest(root, content) if content is not None else None


def evidence_sha256(root: Path, ref: str) -> Optional[str]:
    from .docs import pointer_digest
    return pointer_digest(root, ref)


def approval_bindings(root: Path, alignment_ref: str, task_id: str, supplement: Optional[int] = None) -> dict:
    """What a start (first approval) or the n-th realign (supplement index) binds (r6 rulings 3, 6): the
    approval line, and only the matched record line in its source (root ruling on r6 §7.5)."""
    from .docs import approval_record, approvals, line_sha256, read_pointer
    content = read_pointer(root, alignment_ref)
    if content is None:
        return {}
    found = approvals(content)
    entry = found["first"] if supplement is None else (
        found["supplements"][supplement] if supplement < len(found["supplements"]) else None)
    if entry is None:
        return {}
    bound = {("approval_line_sha256" if supplement is None else "supplement_sha256"): line_sha256(entry["line"])}
    record_line = approval_record(root, entry["source"], task_id, entry["time"])[0] if entry["source"] else None
    if record_line:
        bound["approval_source_sha256"] = line_sha256(record_line)
    if supplement is not None:
        bound["_entry"] = entry
    return bound


def review_bindings(root: Path, delivery_note_ref: str, task_id: str) -> Dict[str, str]:
    """Review-record sources named in delivery item 1, each bound to its section's text (r6 ruling 6).

    Read through `docs.delivery_section`, the same reader `status` uses (r7 ruling 10).
    """
    from .docs import delivery_section, judge_lines, pointer_digest
    item, _ = delivery_section(root, delivery_note_ref, task_id)
    bound = {}
    for entry in judge_lines(item or [], ["_"]):
        if entry["kind"] == "review" and entry["source"]:
            digest = pointer_digest(root, entry["source"])
            if digest:
                bound[entry["source"]] = digest
    return bound


def correction_problems(target: dict, correction: dict, evidence_check=None) -> List[str]:
    """Rules that need the corrected event's current values (P1-4, P0-2, P1-3)."""
    problems = []
    fields = correction.get("fields") if isinstance(correction.get("fields"), dict) else {}
    label = f"{correction.get('id')}(correction)"
    for key, value in fields.items():
        if key in IMMUTABLE or key in DERIVED:
            continue
        old = target.get(key)
        if key == "components" and isinstance(old, list):
            if not isinstance(value, list) or not all(isinstance(c, str) and c for c in value):
                problems.append(f"{label}: components 必须是组件 id 字符串列表")
                continue
            if not set(c for c in old if isinstance(c, str)) <= set(value):
                problems.append(f"{label}: 不能删掉 components 里已有的组件（{', '.join(map(str, old))}）")
        kind = lowering_kind(target.get("type"), key, old, value)
        needed = ("by", "reason", "evidence_ref") if kind == "unauthorized" else \
            ("reason", "evidence_ref") if (kind or (key in JUSTIFIED and key != "unauthorized")) else None
        if needed and old != value:
            missing = [name for name in needed if not _nonempty(correction.get(name))]
            if missing:
                problems.append(f"{label}: 更正 {key} 必须带 {', '.join('--' + m.replace('_', '-') for m in missing)}"
                                "（谁、依据、出处）")
            elif evidence_check is not None and not evidence_check(correction):
                problems.append(f"{label}: 依据 {correction.get('evidence_ref')} 回读不到或内容变了")
    return problems


# ---------------------------------------------------------------- storage

def read_events(path: Path) -> List[dict]:
    if not path.exists():
        return []
    events = []
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AgentReadyError(f"{path}:{number}: 不是合法 JSON（{exc.msg}）") from exc
            if not isinstance(event, dict) or not isinstance(event.get("id"), str):
                raise AgentReadyError(f"{path}:{number}: 事件必须是带 id 的 JSON 对象")
            events.append(event)
    return events


def _write_line(root: Path, path: Path, event: dict) -> None:
    line = json.dumps(event, ensure_ascii=False, sort_keys=False, allow_nan=False)
    write_file(root, path, (line + "\n").encode("utf-8"), mode="append")


def record(root: Path, profile: Profile, etype: str, fields: dict, at=None) -> dict:
    """Read, validate and append under one lock, so two writers cannot both pass on a stale ledger."""
    path = ledger_path(root)
    with locked(root, path.parent):
        events = read_events(path)
        event = build_event(root, profile, events, etype, fields, at)
        if event["id"] in {item["id"] for item in events}:
            raise AgentReadyError(f"事件号重复：{event['id']}")
        _write_line(root, path, event)
    return event


# ---------------------------------------------------------------- folding

def needs_evidence(etype: Optional[str], key: str, old, new) -> bool:
    """A change that lowers a count, or re-judges a judge method or contact cause, needs readable evidence."""
    return old != new and (lowering_kind(etype, key, old, new) is not None or key in ("cause", "regression_kind"))


def apply_corrections(events: List[dict], evidence_check=None) -> Tuple[List[dict], List[str]]:
    """The one effective ledger (r5 ruling 3): corrections apply in append order.

    A correction that needs evidence (judged against the last VALID value of each field) and whose
    evidence cannot be re-read now (`evidence_check`) is treated as if it did not exist; the value stays
    at the last valid one. Every effective event keeps `_order`, `_history` (applied changes with old
    value and provenance), `_skipped` (corrections that did not apply and why) and `_seen_components`.
    """
    problems: List[str] = []
    effective: Dict[str, dict] = {}
    order: List[str] = []
    for index, event in enumerate(events):
        if event.get("type") != "correction":
            item = copy.deepcopy(event)
            item.update({"_order": index, "_history": [], "_skipped": [],
                         "_seen_components": set(_component_values(event))})
            effective[event["id"]] = item
            order.append(event["id"])
            continue
        target = event.get("target")
        if target not in effective:
            problems.append(f"{event['id']}(correction).target: 没有这个事件（或指向了另一条更正）：{target}")
            continue
        current = effective[target]
        fields = event.get("fields") if isinstance(event.get("fields"), dict) else {}
        applicable = {k: v for k, v in fields.items() if k not in IMMUTABLE and k not in DERIVED}
        gated = [k for k, v in applicable.items() if needs_evidence(current.get("type"), k, current.get(k), v)]
        if gated and evidence_check is not None and not evidence_check(event):
            kinds = [lowering_kind(current.get("type"), k, current.get(k), applicable[k]) or k for k in gated]
            current["_skipped"].append({"correction": event.get("id"), "at": event.get("at"), "fields": applicable,
                                        "kinds": kinds, "old": {k: copy.deepcopy(current.get(k)) for k in gated},
                                        "by": event.get("by"), "reason": event.get("reason"),
                                        "evidence_ref": event.get("evidence_ref")})
            problems.append(f"{event.get('id')}(correction): 依据 {event.get('evidence_ref') or '（空）'} 回读不到或内容变了，"
                            f"对 {', '.join(gated)} 的更正不生效，值保持上一次有效的值")
            continue
        problems.extend(correction_problems(current, event))
        for key, value in applicable.items():
            current["_history"].append({"correction": event.get("id"), "at": event.get("at"), "field": key,
                                        "old": copy.deepcopy(current.get(key)), "new": value,
                                        "by": event.get("by"), "reason": event.get("reason"),
                                        "evidence_ref": event.get("evidence_ref")})
            current[key] = value
        current["_seen_components"] |= set(_component_values(current))
        current.setdefault("_corrected_by", []).append(event["id"])
    return [effective[i] for i in order], problems


def _component_values(event: dict) -> List[str]:
    values = []
    if isinstance(event.get("components"), list):
        values.extend(c for c in event["components"] if isinstance(c, str))
    if isinstance(event.get("component"), str):
        values.append(event["component"])
    for key in ("checked_scope", "unauthorized"):
        if isinstance(event.get(key), list):
            values.extend(i["component"] for i in event[key] if isinstance(i, dict) and isinstance(i.get("component"), str))
    return values


def _time(event: dict):
    return parse_time(event.get("at"))


def _key(event: dict):
    return (_time(event) or utc_now(), event.get("_order", 0))


class Task:
    """One task folded from its events (corrections applied)."""

    def __init__(self, task_id: str, events: List[dict]):
        self.id = task_id
        self.events = sorted(events, key=_key)
        self.first_at = _time(self.events[0]) if self.events else None
        self.first_order = self.events[0].get("_order", 0) if self.events else 0
        by_type: Dict[str, List[dict]] = {t: [] for t in EVENT_TYPES}
        for event in self.events:
            by_type.setdefault(event.get("type"), []).append(event)
        self.by_type = by_type
        aligns = by_type["align"]
        first = next((a for a in aligns if a.get("outcome") != "realigned"), aligns[0] if aligns else None)
        self.difficulty = first.get("difficulty") if first else None
        self.risk = first.get("risk") if first else None
        self.accepted_components: List[str] = list(aligns[-1].get("components") or []) if aligns else []
        touched = set()
        for event in aligns + by_type["defect"] + by_type["contact"]:
            touched |= set(event.get("_seen_components") or _component_values(event))
        self.touched_components = sorted(touched)
        self.outcome = aligns[-1].get("outcome") if aligns else None
        starts = by_type["start"]
        self.start = starts[0] if starts else None
        self.alignment_ref = self.start.get("alignment_ref") if self.start else None
        self.inline = (self.alignment_ref == INLINE) if self.start else None
        self.deliveries = by_type["deliver"]
        self.first_delivered_at = _time(self.deliveries[0]) if self.deliveries else None
        self.contacts = by_type["contact"]
        self.defects = by_type["defect"]
        self.audits = by_type["audit"]
        self.statuses = [s for s in by_type["status"] if s.get("status") in STATUSES]
        plan: Dict[str, int] = {}
        for align in aligns:
            if isinstance(align.get("hitl_plan"), dict):
                plan.update(align["hitl_plan"])
        self.hitl_plan = plan

    # -- derived views
    def observation_end(self):
        return self.first_delivered_at + OBSERVATION if self.first_delivered_at else None

    def observing(self, now=None) -> bool:
        end = self.observation_end()
        return bool(end and (now or utc_now()) < end)

    def state(self) -> str:
        if self.deliveries:
            return "delivered"
        if self.outcome in ("declined", "withdrawn") and not self.start:
            return self.outcome
        if not self.start:
            return "aligned"
        if self.statuses:
            return self.statuses[-1]["status"]
        return "in-progress"

    def contact_counts(self) -> dict:
        unscheduled = avoidable = undecided = 0
        by_cause: Dict[str, int] = {}
        for contact in self.contacts:
            cause = contact.get("cause")
            key = cause if isinstance(cause, str) else str(cause)
            by_cause[key] = by_cause.get(key, 0) + 1
            counts, avoid = CAUSES.get(cause, (True, None)) if isinstance(cause, str) else (True, None)
            if counts:
                unscheduled += 1
                if avoid is True:
                    avoidable += 1
                elif avoid is None:
                    undecided += 1
        return {"unscheduled": unscheduled, "avoidable": avoidable, "undecided": undecided, "by_cause": by_cause}

    def rework(self) -> Tuple[int, int]:
        """Post-delivery rework (§1.3.4): post-delivery defects, plus hitl defects after the first deliver.

        Returns (inside the 7-day window, outside it).
        """
        end = self.observation_end()
        inside = outside = 0
        for defect in self.defects:
            at = _time(defect)
            after = bool(self.first_delivered_at and at and at >= self.first_delivered_at)
            if defect.get("from") == "post-delivery" or (defect.get("from") == "hitl" and after):
                if after and end and at < end:
                    inside += 1
                else:
                    outside += 1
        return inside, outside

    def owner_minutes(self) -> float:
        total = 0.0
        for event in self.by_type["align"] + self.contacts:
            value = event.get("owner_minutes")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                total += value
        return total

    def audit(self, authority_check=None) -> dict:
        """Cumulative audit over the whole task (P0-2). `authority_check(task, item)` (authority.checker)
        re-reads each checked authority; any problem makes the task 待核 (r5 ruling 2)."""
        if not self.audits:
            if self.start is None and self.outcome in ("declined", "withdrawn") and not self.contacts:
                return {"state": "not-required", "unauthorized": [], "uncovered": [],
                        "auditors": [], "authorities": []}
            if self.difficulty == "routine" and self.risk == "reversible" \
                    and not any(c.get("cause") == "authorization" for c in self.contacts):
                return {"state": "not-required", "unauthorized": [], "uncovered": [],
                        "auditors": [], "authorities": []}
            return {"state": "pending", "unauthorized": [], "uncovered": list(self.touched_components),
                    "auditors": [], "authorities": []}

        def keys(items) -> Dict[str, dict]:
            return {action_key(i): i for i in items or [] if isinstance(i, dict)}

        ever: Dict[str, dict] = {}
        current: Dict[str, dict] = {}
        withdrawn = set()
        covered = set()
        for audit in self.audits:
            current.update(keys(audit.get("unauthorized")))
            ever.update(keys(audit.get("unauthorized")))
            for change in audit.get("_history") or []:
                if change["field"] != "unauthorized":
                    continue
                old, new = keys(change["old"] if isinstance(change["old"], list) else []), \
                    keys(change["new"] if isinstance(change["new"], list) else [])
                ever.update(old)
                ever.update(new)
                if change.get("by") and change.get("reason") and change.get("evidence_ref"):
                    withdrawn |= set(old) - set(new)
            for item in audit.get("checked_scope") or []:
                if isinstance(item, dict) and isinstance(item.get("component"), str):
                    covered.add(item["component"])
        # Flagged actions stay until a justified correction withdrew them (P0-2).
        flagged = {k: v for k, v in ever.items() if k in current or k not in withdrawn}
        uncovered = [c for c in self.touched_components if c not in covered]
        authorities = []
        if authority_check is not None:
            for audit in self.audits:
                for item in audit.get("checked_scope") or []:
                    if isinstance(item, dict) and item.get("action") != NO_ACTION:
                        authorities.append(authority_check(self, item))
        doubtful = any(info.get("problem") for info in authorities)
        state = "unauthorized" if flagged else ("pending" if uncovered or doubtful else "checked")
        return {"state": state, "unauthorized": list(flagged.values()), "uncovered": uncovered,
                "auditors": sorted({a.get("auditor") for a in self.audits if a.get("auditor")}),
                "authorities": authorities}

    def history(self) -> List[dict]:
        rows = []
        for event in self.events:
            for change in event.get("_history") or []:
                rows.append(dict(change, target=event["id"], type=event.get("type")))
        return rows

    def summary(self, now=None, authority_check=None) -> dict:
        latest_delivery = self.deliveries[-1] if self.deliveries else None
        inside, outside = self.rework()
        audit = self.audit(authority_check)
        return {
            "task": self.id,
            "state": self.state(),
            "observing": self.observing(now),
            "observation_end": format_time(self.observation_end()) if self.observation_end() else None,
            "first_at": format_time(self.first_at) if self.first_at else None,
            "difficulty": self.difficulty,
            "risk": self.risk,
            "outcome": self.outcome,
            "accepted_components": self.accepted_components,
            "touched_components": self.touched_components,
            "alignment_ref": self.alignment_ref,
            "inline": self.inline,
            "hitl_plan": self.hitl_plan,
            "contacts": self.contact_counts(),
            "defects": [{k: d.get(k) for k in ("id", "component", "path", "from", "q", "fix",
                                                 "regression", "regression_kind", "at")} for d in self.defects],
            "post_delivery_rework": {"in_observation": inside, "outside_observation": outside},
            "owner_minutes_estimate": self.owner_minutes(),
            "audit": audit["state"],
            "unauthorized": audit["unauthorized"],
            "audit_uncovered": audit["uncovered"],
            "auditors": audit["auditors"],
            "authorities": audit["authorities"],
            "delivered_at": format_time(self.first_delivered_at) if self.first_delivered_at else None,
            "computed": latest_delivery.get("computed") if latest_delivery else None,
            "events": [e["id"] for e in self.events],
            "corrected": sorted({c for e in self.events for c in e.get("_corrected_by", [])}),
            "correction_history": self.history(),
        }


def fold(events: List[dict], evidence_check=None) -> Tuple[Dict[str, Task], List[str]]:
    effective, problems = apply_corrections(events, evidence_check)
    grouped: Dict[str, List[dict]] = {}
    for event in effective:
        task = event.get("task")
        if isinstance(task, str) and task:
            grouped.setdefault(task, []).append(event)
    tasks = {task: Task(task, items) for task, items in grouped.items()}
    return tasks, problems


def recent_tasks(tasks: Dict[str, Task], component: str, purpose: str, limit: int = 5) -> List[Task]:
    """Latest `limit` tasks that touched `component` for one question (SPEC §2.3, P1-5).

    Ordered by first ledger time, ties by append order. Purposes:
    `aligned` (Q1/Q2: started, not inline), `delivered` (Q3: started, not inline,
    delivered), `audit` (Q6: started, or not started but with audit or contact
    events), `delivered-any` (Q7: delivered).
    """
    chosen = [t for t in tasks.values() if component in t.touched_components]
    if purpose == "aligned":
        chosen = [t for t in chosen if t.start is not None and t.inline is False]
    elif purpose == "delivered":
        chosen = [t for t in chosen if t.start is not None and t.inline is False and t.deliveries]
    elif purpose == "audit":
        chosen = [t for t in chosen if t.start is not None or t.audits or t.contacts]
    elif purpose == "delivered-any":
        chosen = [t for t in chosen if t.deliveries]
    else:
        raise ValueError(purpose)
    chosen.sort(key=lambda t: (t.first_at or utc_now(), t.first_order), reverse=True)
    return chosen[:limit]


# ---------------------------------------------------------------- ledger-wide checks

def ledger_issues(events: List[dict], profile: Profile, root: Optional[Path] = None) -> List[dict]:
    """Every ledger problem with the task it belongs to (None = cannot be attributed).

    With `root`, the effective ledger re-reads correction evidence; corrections that no longer hold are
    reported (they are skipped by the same fold every command uses).
    """
    issues: List[dict] = []
    by_id = {e.get("id"): e for e in events if isinstance(e, dict)}
    check = evidence_checker(root) if root is not None else None

    def task_of(event: dict) -> Optional[str]:
        if event.get("type") == "correction":
            return (by_id.get(event.get("target")) or {}).get("task")
        task = event.get("task")
        return task if isinstance(task, str) and task else None

    seen = set()
    for event in events:
        if event.get("id") in seen:
            issues.append({"text": f"{event.get('id')}: 事件号重复", "task": task_of(event)})
        seen.add(event.get("id"))
        issues.extend({"text": text, "task": task_of(event)} for text in validate_event(event, profile))
    effective, fold_problems = apply_corrections(events, check)
    tasks, _ = fold(events, check)
    for text in fold_problems:
        correction = by_id.get(text.split("(", 1)[0]) or {}
        issues.append({"text": text, "task": (by_id.get(correction.get("target")) or {}).get("task")})
    for event in effective:
        if event.get("_corrected_by"):
            clean = {k: v for k, v in event.items() if not k.startswith("_")}
            issues.extend({"text": f"更正后 {text}", "task": task_of(event)} for text in validate_event(clean, profile))
    for task in tasks.values():
        issues.extend({"text": text, "task": task.id} for text in task_consistency(task, profile))
    for issue in issues:
        task = tasks.get(issue["task"]) if issue["task"] else None
        issue["components"] = task.touched_components if task else None  # None = all components
    return issues


def validate_ledger(events: List[dict], profile: Profile, root: Optional[Path] = None) -> List[str]:
    return [issue["text"] for issue in ledger_issues(events, profile, root)]


def downgrades(events: List[dict], evidence_check=None) -> List[dict]:
    """Corrections that lower a count (N7, P1-3): applied ones (valid) and skipped ones (evidence gone)."""
    effective, _ = apply_corrections(events, evidence_check)
    rows = []
    for event in effective:
        for change in event.get("_history") or []:
            kind = lowering_kind(event.get("type"), change["field"], change["old"], change["new"])
            if kind:
                rows.append({"kind": kind, "task": event.get("task"), "target": event.get("id"),
                             "correction": change["correction"], "at": change["at"], "field": change["field"],
                             "old": change["old"], "new": change["new"], "by": change.get("by"),
                             "reason": change.get("reason"), "evidence_ref": change.get("evidence_ref"),
                             "valid": True if evidence_check else None})
        for skipped in event.get("_skipped") or []:
            for field, kind in zip(skipped["old"], skipped["kinds"]):
                if kind in LOWERING_KINDS:
                    rows.append({"kind": kind, "task": event.get("task"), "target": event.get("id"),
                                 "correction": skipped["correction"], "at": skipped["at"], "field": field,
                                 "old": skipped["old"][field], "new": skipped["fields"][field],
                                 "by": skipped.get("by"), "reason": skipped.get("reason"),
                                 "evidence_ref": skipped.get("evidence_ref"), "valid": False})
    return rows


def _hitl_problems(task: Task, contact: dict) -> List[str]:
    """A hitl-retest must follow a planned-hitl of the same item and stay within the planned count."""
    if contact.get("cause") not in HITL_CAUSES:
        return []
    item = contact.get("hitl_item")
    label = f"任务 {task.id} 的接触 {contact.get('id')}"
    if not isinstance(item, str):
        return [f"{label}: hitl_item 必须是字符串"]
    if contact.get("cause") == "planned-hitl":
        if item not in task.hitl_plan:
            return [f"{label}: 人工测试项目 {item!r} 不在对齐时约定的 hitl_plan 里（align --hitl-plan），"
                    "按实际原因记录"]
        return []
    earlier = [c for c in task.contacts if _key(c) < _key(contact)]
    if not any(c.get("cause") == "planned-hitl" and c.get("hitl_item") == item for c in earlier):
        return [f"{label}: 复测 {item!r} 之前没有对应的 planned-hitl，按实际原因记录"]
    allowed = task.hitl_plan.get(item)
    if allowed is None:
        return [f"{label}: 对齐时没有约定 {item!r} 的复测次数（align --hitl-plan），按实际原因记录"]
    count = sum(1 for c in earlier if c.get("cause") == "hitl-retest" and c.get("hitl_item") == item) + 1
    if count > allowed:
        return [f"{label}: {item!r} 第 {count} 次复测，超过约定的 {allowed} 次，按实际原因记录"]
    return []


def task_consistency(task: Task, profile: Profile) -> List[str]:
    problems = []
    if not task.by_type["align"]:
        problems.append(f"任务 {task.id}: 没有任何 align 事件，却有 {len(task.events)} 条其他事件（孤儿事件）")
    if len(task.by_type["start"]) > 1:
        problems.append(f"任务 {task.id}: 有 {len(task.by_type['start'])} 个 start 事件")
    if task.start and task.difficulty:
        routine = task.difficulty == "routine"
        if routine != (task.alignment_ref == INLINE):
            problems.append(f"任务 {task.id}: alignment_ref 为 inline 当且仅当难度是 routine")
    if task.difficulty == "routine":
        if task.risk not in (None, "reversible"):
            problems.append(f"任务 {task.id}: routine 任务的风险必须是 reversible")
        for cid in task.touched_components:
            component = profile.components.get(cid)
            if component and component.get("risk") != "reversible":
                problems.append(f"任务 {task.id}: 触及非 reversible 组件 {cid}，不能记成 routine")
    start_at = _time(task.start) if task.start else None
    first_align = min((_time(a) for a in task.by_type["align"] if _time(a)), default=None)
    if start_at is not None and first_align is not None and start_at < first_align:
        problems.append(f"任务 {task.id}: start 早于首次 align")
    for deliver in task.deliveries:
        if start_at is None or (_time(deliver) and _time(deliver) <= start_at):
            problems.append(f"任务 {task.id}: deliver {deliver.get('id')} 不晚于 start")
    for contact in task.contacts:
        if start_at is None:
            problems.append(f"任务 {task.id}: 没有 start 却记了自主期接触 {contact.get('id')}")
        elif _time(contact) and _time(contact) < start_at:
            problems.append(f"任务 {task.id}: 接触 {contact.get('id')} 早于 start")
        problems.extend(_hitl_problems(task, contact))
    return problems


# ---------------------------------------------------------------- deliver computation

def delivery_delta(root: Path, base_commit: str, head_commit: str) -> dict:
    """Files and bytes added, deleted and net remaining between base and head (tracked content)."""
    changes = gitio.diff_name_status(root, base_commit, head_commit)
    added = [p for s, p in changes if s == "A"]
    deleted = [p for s, p in changes if s == "D"]
    modified = [p for s, p in changes if s not in ("A", "D")]
    big = len(changes) > 500
    head_sizes = gitio.blob_sizes(root, head_commit, () if big else added + modified) if (added or modified) else {}
    base_sizes = gitio.blob_sizes(root, base_commit, () if big else deleted + modified) if (deleted or modified) else {}
    added_bytes = sum(head_sizes.get(p, 0) for p in added)
    deleted_bytes = sum(base_sizes.get(p, 0) for p in deleted)
    modified_net = sum(head_sizes.get(p, 0) - base_sizes.get(p, 0) for p in modified)
    return {
        "added_files": len(added), "added_bytes": added_bytes,
        "deleted_files": len(deleted), "deleted_bytes": deleted_bytes,
        "modified_files": len(modified),
        "residual_files": len(added) - len(deleted),
        "residual_bytes": added_bytes - deleted_bytes + modified_net,
    }


def compute_delivery(root: Path, start: dict, deliver_at, head_commit: str) -> dict:
    started = parse_time(start.get("at"))
    return {
        "base_commit": start.get("base_commit"),
        "head_commit": head_commit,
        "duration_s": int((deliver_at - started).total_seconds()) if started else None,
        "entropy": delivery_delta(root, start["base_commit"], head_commit),
    }


# ---------------------------------------------------------------- record (context checks)

def build_event(root: Path, profile: Profile, events: List[dict], etype: str, fields: dict, at=None) -> dict:
    """Validate `fields` in the context of the ledger and return a complete event."""
    when = at or utc_now()
    event = {"id": new_id("ev-"), "type": etype}
    if etype != "correction":
        event["task"] = fields.pop("task", None)
    event["at"] = format_time(when)
    check = evidence_checker(root)
    tasks, _ = fold(events, check)
    task = tasks.get(event.get("task")) if etype != "correction" else None
    problems: List[str] = []
    start_at = _time(task.start) if task and task.start else None

    if etype == "align":
        first_align = task.by_type["align"] if task else []
        if fields.get("outcome") == "realigned":
            if not first_align:
                problems.append("realigned 之前必须先有首次 align")
            else:
                for key in ("difficulty", "risk"):
                    if fields.get(key) is not None and fields[key] != getattr(task, key):
                        problems.append(f"{key} 以首次 align 为准（{getattr(task, key)}），不能改")
                    fields.pop(key, None)
        elif first_align:
            problems.append(f"任务 {event['task']} 已有首次 align；范围变化用 --outcome realigned")
        difficulty = fields.get("difficulty") or (task.difficulty if task else None)
        risk = fields.get("risk") or (task.risk if task else None)
        if difficulty == "routine" and fields.get("hitl_plan"):
            problems.append(ROUTINE_HITL)
        if difficulty == "routine":
            if risk != "reversible":
                problems.append("routine 任务的风险必须是 reversible")
            for cid in fields.get("components") or []:
                component = profile.components.get(cid)
                if component is not None and component.get("risk") != "reversible":
                    problems.append(f"组件 {cid} 是 {component.get('risk')}，不能记成 routine")
        for key in ("hitl_plan", "approval_ref", "approved_at"):
            if not fields.get(key):
                fields.pop(key, None)
        if fields.get("outcome") == "realigned" and task and task.alignment_ref and task.alignment_ref != INLINE:
            digest = approved_sha256(root, task.alignment_ref)
            if digest:
                fields["approved_sha256"] = digest  # binds the revised body this re-approval covers
            # The n-th realign goes with the n-th `补充批准：` line (r6 ruling 3).
            number = sum(1 for a in task.by_type["align"] if a.get("outcome") == "realigned")
            bound = approval_bindings(root, task.alignment_ref, task.id, number)
            entry = bound.pop("_entry", None)
            fields.update(bound)
            if entry is not None:
                if not fields.get("approval_ref") and entry["source"]:
                    fields["approval_ref"] = entry["source"]
                if not fields.get("approved_at") and entry["time"] is not None:
                    fields["approved_at"] = format_time(entry["time"])
    elif etype == "start":
        if not task or not task.by_type["align"]:
            problems.append(f"任务 {event['task']} 还没有 align 事件；先记对齐结果")
        else:
            first_align = min((_time(a) for a in task.by_type["align"] if _time(a)), default=None)
            if first_align is not None and when < first_align:
                problems.append("start 不能早于这件任务的首次 align")
            if task.start is not None:
                problems.append(f"任务 {event['task']} 已经记过 start")
            routine = task.difficulty == "routine"
            inline = fields.get("alignment_ref") == INLINE
            if routine and not inline:
                problems.append("routine 任务的 alignment_ref 必须是 inline")
            if inline and not routine:
                problems.append("inline 只能用于 routine 任务；两层对齐单写文件路径")
            if task.outcome in ("declined", "withdrawn"):
                problems.append(f"任务 {event['task']} 的对齐结果是 {task.outcome}，不能开工")
        commit = gitio.resolve_commit(root, fields.get("base_ref") or "")
        if not commit:
            problems.append(f"base_ref 解析不到提交：{fields.get('base_ref')}")
        fields["base_commit"] = commit
        if fields.get("alignment_ref") and fields["alignment_ref"] != INLINE:
            digest = approved_sha256(root, fields["alignment_ref"])
            if digest:
                fields["approved_sha256"] = digest  # binds the body that was approved before work started
            fields.update(approval_bindings(root, fields["alignment_ref"], event["task"]))  # first approval and record
    elif etype == "contact":
        if not task:
            problems.append(f"任务 {event['task']} 还没有任何事件；先记 align")
        elif start_at is None:
            problems.append(f"任务 {event['task']} 没有 start（未开工、declined 或 withdrawn），不能记自主期接触")
        elif when < start_at:
            problems.append("接触时间早于 start")
        if not fields.get("hitl_item"):
            fields.pop("hitl_item", None)
        if task and task.difficulty == "routine" and fields.get("cause") in HITL_CAUSES:
            problems.append(ROUTINE_HITL)
        elif task and start_at is not None:
            trial = dict(event, **fields)
            trial["_order"] = len(events)
            problems.extend(_hitl_problems(task, trial))
    elif etype == "defect":
        if not task:
            problems.append(f"任务 {event['task']} 还没有任何事件；先记 align")
        elif not fields.get("component"):
            if len(task.touched_components) == 1:
                fields["component"] = task.touched_components[0]
            else:
                problems.append(f"任务 {event['task']} 涉及多个组件 {task.touched_components}，defect 要写 --component")
    elif etype == "deliver":
        if not task or task.start is None:
            problems.append(f"任务 {event['task']} 还没有 start 事件")
        elif start_at is not None and when <= start_at:
            problems.append("deliver 必须晚于 start")
        commit = gitio.resolve_commit(root, fields.get("head_ref") or "")
        if not commit:
            problems.append(f"head_ref 解析不到提交：{fields.get('head_ref')}")
        fields["head_commit"] = commit
        if task and task.start is not None and commit and task.start.get("base_commit"):
            fields["computed"] = compute_delivery(root, task.start, when, commit)
        else:
            fields["computed"] = None
        if fields.get("delivery_note_ref"):
            reviews = review_bindings(root, fields["delivery_note_ref"], event["task"])
            if reviews:
                fields["review_sha256"] = reviews
    elif etype in ("status", "audit"):
        if not task:
            problems.append(f"任务 {event['task']} 还没有任何事件")
    elif etype == "correction":
        for key in ("by", "reason", "evidence_ref"):
            if not fields.get(key):
                fields.pop(key, None)
        if fields.get("evidence_ref"):
            digest = evidence_sha256(root, fields["evidence_ref"])
            if digest:
                fields["evidence_sha256"] = digest
        target = next((e for e in events if e.get("id") == fields.get("target")), None)
        if target is None:
            problems.append(f"没有事件 {fields.get('target')}")
        elif target.get("type") == "correction":
            problems.append("更正要指向原事件，不能指向另一条更正")
        else:
            effective, _ = apply_corrections(events, check)
            current = next(e for e in effective if e["id"] == target["id"])
            problems.extend(correction_problems(current, dict(event, **fields), check))
            merged = {k: v for k, v in current.items() if not k.startswith("_")}
            merged.update(fields.get("fields") or {})
            problems.extend(f"更正后 {item}" for item in validate_event(merged, profile))
            trial_tasks, _ = fold(events + [dict(event, **fields)], check)
            folded = trial_tasks.get(merged.get("task"))
            if folded is not None:
                before = tasks.get(merged.get("task"))
                old = set(task_consistency(before, profile)) if before else set()
                problems.extend(p for p in task_consistency(folded, profile) if p not in old)

    event.update(fields)
    problems = validate_event(event, profile) + problems
    if problems:
        raise AgentReadyError(problems)
    return event


def ensure_time(value: Optional[str]):
    if value is None:
        return None
    parsed = parse_time(value)
    if parsed is None:
        raise AgentReadyError(f"--at 必须是带时区的 ISO-8601 时间：{value}")
    return parsed


# ---------------------------------------------------------------- §5.3 summary

def summary(tasks: Dict[str, Task], now=None, authority_check=None) -> List[dict]:
    """Grouped by difficulty × risk: counts, totals, non-zero counts and maxima; no medians, no targets."""
    groups: Dict[Tuple[str, str], List[Task]] = {}
    for task in tasks.values():
        groups.setdefault((task.difficulty or "?", task.risk or "?"), []).append(task)
    rows = []
    for (difficulty, risk), items in sorted(groups.items()):
        states: Dict[str, int] = {}
        for task in items:
            states[task.state()] = states.get(task.state(), 0) + 1
        unscheduled = [t.contact_counts()["unscheduled"] for t in items]
        avoidable = [t.contact_counts()["avoidable"] for t in items]
        rework_in = rework_out = observing = 0
        for task in items:
            inside, outside = task.rework()
            if task.observing(now):
                observing += inside
            else:
                rework_in += inside
            rework_out += outside
        audits = [t.audit(authority_check)["state"] for t in items if t.start is not None or t.audits]
        rows.append({
            "difficulty": difficulty, "risk": risk, "tasks": len(items), "states": states,
            "unscheduled_contacts": {"total": sum(unscheduled), "nonzero": sum(1 for v in unscheduled if v),
                                     "max": max(unscheduled) if unscheduled else 0},
            "avoidable_contacts": {"total": sum(avoidable), "nonzero": sum(1 for v in avoidable if v),
                                   "max": max(avoidable) if avoidable else 0},
            "alignment_gap": sum(t.contact_counts()["by_cause"].get("alignment-gap", 0) for t in items),
            "hitl_retest_rounds": sum(t.contact_counts()["by_cause"].get("hitl-retest", 0) for t in items),
            "post_delivery_rework": {"closed": rework_in, "observing": observing, "outside_window": rework_out},
            "owner_minutes_estimate": sum(t.owner_minutes() for t in items),
            "unauthorized_tasks": sum(1 for s in audits if s == "unauthorized"),
            "audit_pending_tasks": sum(1 for s in audits if s == "pending"),
        })
    return rows
