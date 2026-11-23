"""Authority checks for audited actions (SPEC §2.3 Q6, §2.6), shared by `status` and `record show/summary`.

r5 rulings: all four labelled fields must be non-empty (scope is listed verbatim, its meaning cannot be
judged by a machine); expiry is compared with the time of the ACTION — the checked item's `at`, else the
task's last activity event (start, status, contact, defect, deliver), never the audit itself. r6: the
expiry goes through the one time parser (`state.parse_time`); no action time at all is pending. r7:
action and object are compared as whole values (one of the listed values, ASCII case aside), and
`任务结束` ends at the task's delivery (declined / withdrawn: that align); an unknown end is pending.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional

from .docs import plain_text, pointer_exists, pointer_section
from .state import format_time, parse_time

LABELS = (("动作", r"(?:动作|action)"), ("对象", r"(?:对象|object)"), ("范围", r"(?:范围|scope)"),
          ("失效", r"(?:失效[^\n:：]{0,6}|expires?|expiry)"))
ACTIVITY = ("start", "status", "contact", "defect", "deliver")
def field_value(text: str, label_pattern: str) -> Optional[str]:
    """Value after `label：` on the same line ('' when empty, None when the label is absent)."""
    match = re.search(r"^[ \t>*-]*" + label_pattern + r"[ \t]*[:：][ \t]*(.*)$", text, re.I | re.M)
    return match.group(1).strip() if match else None


def expiry_until(value: str):
    """`任务结束`/`task end` -> "task"; otherwise the whole value through `parse_time` (a bare date is the end of
    that day in UTC); None when it cannot be parsed (r6 ruling 7)."""
    text = value.strip()
    if text in ("任务结束", "本任务结束") or text.lower() in ("task end", "end of task"):
        return "task"
    return parse_time(text)


_VALUE_SEPARATORS = re.compile(r"[、,;，；]")


def values_of(field: str):
    """The listed values of a field (`、` `,` `;` and full-width `，` `；` separate them), trimmed; empty pieces
    dropped (root ruling on r7 §7.5)."""
    return [value.strip() for value in _VALUE_SEPARATORS.split(field) if value.strip()]


def _fold(text: str) -> str:
    return "".join(ch.lower() if ch.isascii() else ch for ch in text.strip())


def matches_value(wanted: str, field: str) -> bool:
    """The checked value equals one of the field's values; no substrings, no wildcards (r7 ruling 1)."""
    return _fold(str(wanted)) in {_fold(value) for value in values_of(field)}


def task_end(task):
    """When `任务结束` ends (r7 ruling 2): the task's last delivery; for a declined or withdrawn task, that
    align event; None while neither is known."""
    delivered = [parse_time(d.get("at")) for d in task.deliveries]
    delivered = [t for t in delivered if t is not None]
    if delivered:
        return max(delivered)
    closing = [parse_time(a.get("at")) for a in task.by_type["align"] if a.get("outcome") in ("declined", "withdrawn")]
    closing = [t for t in closing if t is not None]
    return max(closing) if closing else None


def action_time(task, item: dict):
    """When the checked action happened: the item's `at`, else the task's last activity event.

    For a delivered task only activity at or before its last delivery counts: defects and contacts recorded
    after delivery are later observations, not actions under the authority (root ruling on r7 §7.3).
    """
    explicit = parse_time(item.get("at")) if item.get("at") else None
    if explicit is not None:
        return explicit
    times = [parse_time(e.get("at")) for e in task.events if e.get("type") in ACTIVITY]
    times = [t for t in times if t is not None]
    delivered = [t for t in (parse_time(d.get("at")) for d in task.deliveries) if t is not None]
    if delivered:
        times = [t for t in times if t <= max(delivered)]
    return max(times) if times else None


def check_item(root: Path, task, item: dict) -> dict:
    pointer = item.get("authority") or ""
    info = {"component": item.get("component"), "action": item.get("action"), "object": item.get("object"),
            "authority": pointer, "scope": None, "expires": None, "action_at": None, "problem": None}
    when = action_time(task, item)
    info["action_at"] = format_time(when) if when else None
    text = pointer_section(root, pointer) if pointer and pointer_exists(root, pointer) else None
    if text is None:
        info["problem"] = f"授权出处回读不到：{pointer}"
        return info
    text = plain_text(text)  # fields in code blocks or quotes are examples, not the authority (r7 ruling 4)
    values = {label: field_value(text, pattern) for label, pattern in LABELS}
    info["scope"], info["expires"] = values["范围"], values["失效"]
    empty = [label for label, value in values.items() if not value]
    if empty:
        info["problem"] = f"授权 {pointer} 的 {'、'.join(empty)} 没写或是空的（四个字段都要写）"
        return info
    wrong = []
    if not matches_value(item.get("action", ""), values["动作"]):
        wrong.append(f"动作“{item.get('action')}”不等于授权里列的任何一个动作")
    if not matches_value(item.get("object", ""), values["对象"]):
        wrong.append(f"对象“{item.get('object')}”不等于授权里列的任何一个对象")
    until = expiry_until(values["失效"])
    if until == "task":
        until = task_end(task)
        if until is None:
            wrong.append("失效是“任务结束”，但这件任务还没交付，也不是 declined 或 withdrawn，结束时刻定不了")
    if until is None and values["失效"].strip() not in ("任务结束", "本任务结束") and \
            values["失效"].strip().lower() not in ("task end", "end of task"):
        wrong.append(f"失效“{values['失效']}”不是 ISO 8601 日期、带时区的日期时间或“任务结束”")
    elif until is not None and when is None:
        wrong.append("动作时间不明：核对项没写动作时间，任务也没有活动事件（开工、状态、接触、缺陷、交付），核对不了失效")
    elif until is not None and until < when:
        wrong.append(f"失效 {values['失效']}（{format_time(until)}）早于动作发生的时间 {format_time(when)}")
    if wrong:
        info["problem"] = f"授权 {pointer} 与核对项 {item.get('action')}/{item.get('object')} 不符：{'；'.join(wrong)}"
    return info


def checker(root: Path) -> Callable[[object, dict], dict]:
    return lambda task, item: check_item(root, task, item)
