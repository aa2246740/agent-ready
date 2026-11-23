"""Outcome ledger: append-only event stream outside the repository (SPEC §5)."""

from __future__ import annotations

import copy
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import gitio
from .errors import AgentReadyError, Problems
from .profile import Profile
from .state import format_time, locked, new_id, parse_time, repo_state_dir, utc_now

EVENT_TYPES = ("align", "start", "status", "contact", "defect", "deliver", "audit", "correction")
DIFFICULTIES = ("routine", "standard", "hard")
RISKS = ("reversible", "costly", "irreversible")
OUTCOMES = ("started", "declined", "withdrawn", "realigned")
STATUSES = ("stopped", "awaiting-hitl")
QUESTIONS = tuple(f"Q{n}" for n in range(1, 8))
DEFECT_FROM = ("review", "hitl", "post-delivery")
FIX_KINDS = ("commit", "tag", "switch")
OBSERVATION = timedelta(days=7)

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

COMMON = ("id", "type", "task", "at")
FIELDS = {
    "align": {"required": ("components", "owner_minutes", "outcome"), "optional": ("difficulty", "risk")},
    "start": {"required": ("alignment_ref", "base_ref", "base_commit"), "optional": ()},
    "status": {"required": ("status",), "optional": ()},
    "contact": {"required": ("components", "cause", "summary", "evidence_ref", "answer_source", "owner_minutes"),
                "optional": ("q",)},
    "defect": {"required": ("component", "path", "from", "q", "fix", "regression", "regression_kind"),
               "optional": ()},
    "deliver": {"required": ("delivery_note_ref", "head_ref", "head_commit", "computed"), "optional": ()},
    "audit": {"required": ("checked_scope", "unauthorized"), "optional": ()},
    "correction": {"required": ("target", "fields"), "optional": ()},
}
# Facts the CLI derives itself; a correction cannot overwrite them.
DERIVED = {"base_commit", "head_commit", "computed"}
IMMUTABLE = {"id", "type"}
INLINE = "inline"


def ledger_path(root: Path, create: bool = True) -> Path:
    return repo_state_dir(root, create=create) / "ledger.jsonl"


def parse_fix(value) -> Optional[Tuple[str, str]]:
    if not isinstance(value, str) or ":" not in value:
        return None
    kind, _, target = value.partition(":")
    if kind not in FIX_KINDS or not target.strip():
        return None
    return kind, target.strip()


def _nonempty_str(event: dict, key: str, problems: Problems, label: str) -> None:
    value = event.get(key)
    if not isinstance(value, str) or not value.strip():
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
        if event.get("outcome") not in OUTCOMES:
            problems.add(f"{label}.outcome: 必须是 {' / '.join(OUTCOMES)} 之一")
        if event.get("outcome") != "realigned":
            for key in ("difficulty", "risk"):
                if key not in event:
                    problems.add(f"{label}.{key}: 首次 align 必须写")
        if "difficulty" in event and event["difficulty"] not in DIFFICULTIES:
            problems.add(f"{label}.difficulty: 必须是 {' / '.join(DIFFICULTIES)} 之一")
        if "risk" in event and event["risk"] not in RISKS:
            problems.add(f"{label}.risk: 必须是 {' / '.join(RISKS)} 之一")
    elif etype == "start":
        _nonempty_str(event, "alignment_ref", problems, label)
        _nonempty_str(event, "base_ref", problems, label)
        _nonempty_str(event, "base_commit", problems, label)
    elif etype == "status":
        if event.get("status") == "delivered":
            problems.add(f"{label}.status: 交付用 deliver 事件记，status 只记 stopped / awaiting-hitl")
        elif event.get("status") not in STATUSES:
            problems.add(f"{label}.status: 必须是 {' / '.join(STATUSES)} 之一")
    elif etype == "contact":
        _components(event, profile, problems, label)
        cause = event.get("cause")
        if cause not in CAUSES:
            problems.add(f"{label}.cause: 必须是 {' / '.join(CAUSES)} 之一")
        q = event.get("q")
        if q is not None and q not in QUESTIONS:
            problems.add(f"{label}.q: 必须是 Q1–Q7")
        if cause in CAUSES and CAUSES[cause][0] and q is None:
            problems.add(f"{label}.q: 计入未预约接触的类别必须写归属哪一问")
        for key in ("summary", "evidence_ref", "answer_source"):
            _nonempty_str(event, key, problems, label)
        _minutes(event, problems, label)
    elif etype == "defect":
        for key in ("component", "path", "regression"):
            _nonempty_str(event, key, problems, label)
        if profile is not None and isinstance(event.get("component"), str) and event["component"] not in profile.components:
            problems.add(f"{label}.component: profile 里没有组件 {event['component']}")
        if event.get("from") not in DEFECT_FROM:
            problems.add(f"{label}.from: 必须是 {' / '.join(DEFECT_FROM)} 之一")
        if event.get("q") not in QUESTIONS:
            problems.add(f"{label}.q: 必须是 Q1–Q7（从哪一问漏过去）")
        if parse_fix(event.get("fix")) is None:
            problems.add(f"{label}.fix: 写成 commit:<提交> / tag:<修复前的标签> / switch:<环境变量>=<关闭值>")
        kind = event.get("regression_kind")
        if kind not in ("test", "human"):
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
        scope = event.get("checked_scope")
        if not isinstance(scope, list) or not scope or not all(isinstance(s, str) and s.strip() for s in scope):
            problems.add(f"{label}.checked_scope: 必须是非空字符串列表")
        unauthorized = event.get("unauthorized")
        if not isinstance(unauthorized, list) or not all(isinstance(s, str) for s in unauthorized):
            problems.add(f"{label}.unauthorized: 必须是字符串列表（没有越权写 []）")
    elif etype == "correction":
        _nonempty_str(event, "target", problems, label)
        fields = event.get("fields")
        if not isinstance(fields, dict) or not fields:
            problems.add(f"{label}.fields: 必须是非空对象")
        else:
            for key in fields:
                if key in IMMUTABLE or key in DERIVED:
                    problems.add(f"{label}.fields.{key}: 不能更正（id、type 和 CLI 算出的字段）")
    return problems.items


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


def append_event(path: Path, event: dict) -> None:
    line = json.dumps(event, ensure_ascii=False, sort_keys=False, allow_nan=False)
    with locked(path.parent):
        ids = {item["id"] for item in read_events(path)}
        if event["id"] in ids:
            raise AgentReadyError(f"事件号重复：{event['id']}")
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
            stream.write(line + "\n")
            stream.flush()
            os.fsync(stream.fileno())


# ---------------------------------------------------------------- folding

def apply_corrections(events: List[dict]) -> Tuple[List[dict], List[str]]:
    """Return the effective (corrected) non-correction events in ledger order, plus problems."""
    problems: List[str] = []
    effective: Dict[str, dict] = {}
    order: List[str] = []
    for event in events:
        if event.get("type") == "correction":
            continue
        effective[event["id"]] = copy.deepcopy(event)
        order.append(event["id"])
    for event in events:
        if event.get("type") != "correction":
            continue
        target = event.get("target")
        if target not in effective:
            problems.append(f"{event['id']}(correction).target: 没有这个事件（或指向了另一条更正）：{target}")
            continue
        fields = event.get("fields") if isinstance(event.get("fields"), dict) else {}
        for key, value in fields.items():
            if key in IMMUTABLE or key in DERIVED:
                continue
            effective[target][key] = value
        effective[target].setdefault("_corrected_by", []).append(event["id"])
    return [effective[i] for i in order], problems


def _time(event: dict):
    return parse_time(event.get("at"))


class Task:
    """One task folded from its events (corrections applied)."""

    def __init__(self, task_id: str, events: List[dict]):
        self.id = task_id
        self.events = sorted(events, key=lambda e: (_time(e) or utc_now(), e.get("_order", 0)))
        self.first_at = _time(self.events[0]) if self.events else None
        by_type: Dict[str, List[dict]] = {t: [] for t in EVENT_TYPES}
        for event in self.events:
            by_type.setdefault(event.get("type"), []).append(event)
        self.by_type = by_type
        aligns = by_type["align"]
        first = next((a for a in aligns if a.get("outcome") != "realigned"), aligns[0] if aligns else None)
        self.difficulty = first.get("difficulty") if first else None
        self.risk = first.get("risk") if first else None
        self.accepted_components: List[str] = list(aligns[-1].get("components") or []) if aligns else []
        touched = []
        for align in aligns:
            touched.extend(align.get("components") or [])
        for defect in by_type["defect"]:
            if defect.get("component"):
                touched.append(defect["component"])
        for contact in by_type["contact"]:
            touched.extend(contact.get("components") or [])
        self.touched_components = sorted(set(c for c in touched if isinstance(c, str)))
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
            by_cause[cause] = by_cause.get(cause, 0) + 1
            counts, avoid = CAUSES.get(cause, (True, None))
            if counts:
                unscheduled += 1
                if avoid is True:
                    avoidable += 1
                elif avoid is None:
                    undecided += 1
        return {"unscheduled": unscheduled, "avoidable": avoidable, "undecided": undecided, "by_cause": by_cause}

    def post_delivery_defects(self) -> Tuple[int, int]:
        """(inside the observation window, outside it)."""
        end = self.observation_end()
        inside = outside = 0
        for defect in self.defects:
            if defect.get("from") != "post-delivery":
                continue
            at = _time(defect)
            if end and self.first_delivered_at and at and self.first_delivered_at <= at < end:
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

    def audit_state(self) -> str:
        if not self.audits:
            return "pending"
        latest = self.audits[-1]
        return "unauthorized" if latest.get("unauthorized") else "checked"

    def summary(self, now=None) -> dict:
        latest_delivery = self.deliveries[-1] if self.deliveries else None
        inside, outside = self.post_delivery_defects()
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
            "contacts": self.contact_counts(),
            "defects": [{k: d.get(k) for k in ("id", "component", "path", "from", "q", "fix",
                                                 "regression", "regression_kind", "at")} for d in self.defects],
            "post_delivery_defects": {"in_observation": inside, "outside_observation": outside},
            "owner_minutes_estimate": self.owner_minutes(),
            "audit": self.audit_state(),
            "unauthorized": (self.audits[-1].get("unauthorized") if self.audits else None),
            "delivered_at": format_time(self.first_delivered_at) if self.first_delivered_at else None,
            "computed": latest_delivery.get("computed") if latest_delivery else None,
            "events": [e["id"] for e in self.events],
            "corrected": sorted({c for e in self.events for c in e.get("_corrected_by", [])}),
        }


def fold(events: List[dict]) -> Tuple[Dict[str, Task], List[str]]:
    effective, problems = apply_corrections(events)
    grouped: Dict[str, List[dict]] = {}
    for order, event in enumerate(effective):
        event["_order"] = order
        task = event.get("task")
        if isinstance(task, str) and task:
            grouped.setdefault(task, []).append(event)
    tasks = {task: Task(task, items) for task, items in grouped.items()}
    return tasks, problems


def recent_tasks(tasks: Dict[str, Task], component: str, *, started_only: bool = True,
                 non_inline: bool = False, limit: int = 5) -> List[Task]:
    """Latest `limit` tasks that touched `component`, by first ledger time (SPEC §2.3)."""
    chosen = [t for t in tasks.values() if component in t.touched_components]
    if started_only:
        chosen = [t for t in chosen if t.start is not None]
    if non_inline:
        chosen = [t for t in chosen if t.inline is False]
    chosen.sort(key=lambda t: t.first_at or utc_now(), reverse=True)
    return chosen[:limit]


# ---------------------------------------------------------------- ledger-wide checks

def validate_ledger(events: List[dict], profile: Profile) -> List[str]:
    problems: List[str] = []
    seen = set()
    for event in events:
        if event.get("id") in seen:
            problems.append(f"{event.get('id')}: 事件号重复")
        seen.add(event.get("id"))
        problems.extend(validate_event(event, profile))
    tasks, fold_problems = fold(events)
    problems.extend(fold_problems)
    effective, _ = apply_corrections(events)
    for event in effective:
        if event.get("_corrected_by"):
            # The corrected view must still be a valid event.
            clean = {k: v for k, v in event.items() if not k.startswith("_")}
            problems.extend(f"更正后 {item}" for item in validate_event(clean, profile))
    for task in tasks.values():
        problems.extend(task_consistency(task, profile))
    return problems


def task_consistency(task: Task, profile: Profile) -> List[str]:
    problems = []
    if task.start and not task.by_type["align"]:
        problems.append(f"任务 {task.id}: 有 start 却没有 align 事件")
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
    tasks, _ = fold(events)
    task = tasks.get(event.get("task")) if etype != "correction" else None
    problems: List[str] = []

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
        if difficulty == "routine":
            if risk != "reversible":
                problems.append("routine 任务的风险必须是 reversible")
            for cid in fields.get("components") or []:
                component = profile.components.get(cid)
                if component is not None and component.get("risk") != "reversible":
                    problems.append(f"组件 {cid} 是 {component.get('risk')}，不能记成 routine")
    elif etype == "start":
        if not task or not task.by_type["align"]:
            problems.append(f"任务 {event['task']} 还没有 align 事件；先记对齐结果")
        else:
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
    elif etype == "contact":
        if not task:
            problems.append(f"任务 {event['task']} 还没有任何事件；先记 align")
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
        commit = gitio.resolve_commit(root, fields.get("head_ref") or "")
        if not commit:
            problems.append(f"head_ref 解析不到提交：{fields.get('head_ref')}")
        fields["head_commit"] = commit
        if task and task.start is not None and commit and task.start.get("base_commit"):
            fields["computed"] = compute_delivery(root, task.start, when, commit)
        else:
            fields["computed"] = None
    elif etype in ("status", "audit"):
        if not task:
            problems.append(f"任务 {event['task']} 还没有任何事件")
    elif etype == "correction":
        target = next((e for e in events if e.get("id") == fields.get("target")), None)
        if target is None:
            problems.append(f"没有事件 {fields.get('target')}")
        elif target.get("type") == "correction":
            problems.append("更正要指向原事件，不能指向另一条更正")
        else:
            effective, _ = apply_corrections(events)
            current = next(e for e in effective if e["id"] == target["id"])
            merged = {k: v for k, v in current.items() if not k.startswith("_")}
            merged.update(fields.get("fields") or {})
            problems.extend(f"更正后 {item}" for item in validate_event(merged, profile))
            # Re-check the folded task with the correction applied.
            trial = events + [dict(event, **fields)]
            trial_tasks, _ = fold(trial)
            folded = trial_tasks.get(merged.get("task"))
            if folded is not None:
                problems.extend(task_consistency(folded, profile))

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

