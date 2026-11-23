"""Read alignment records and delivery notes (SPEC §4.2, appendices B and C).

Only existence and shape are checked here: the approval line and its
re-readable source, exact-section citations above the approval line, and
the backticked case names in delivery-note item 1 (cross-component lines
start with `[component-id]`).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .profile import normalize_relative, resolve, split_pointer
from .state import find_time, parse_time

_BACKTICK = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_APPROVAL = re.compile(r"主人批准\s*[:：]\s*(.*)$")
_SEPARATOR = re.compile(r"──.*批准线|批准线.*──")
_DELIVERY = re.compile(r"^#{1,6}\s*交付")
_HEADING = re.compile(r"^#{1,6}\s")
_ITEM = re.compile(r"^\s*(\d+)\s*[.、)）]")
_MARKER = re.compile(r"^\s*(?:\d+\s*[.、)）]|[-*+])\s*")
_LABEL = re.compile(r"^\[([A-Za-z0-9][A-Za-z0-9._-]*)\]")
_MARKDOWN = (".md", ".markdown")


def read_pointer(root: Path, pointer: str) -> Optional[str]:
    path_part, _ = split_pointer(pointer)
    if not path_part:
        return None
    path = resolve(root, path_part)
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _heading_text(line: str) -> str:
    return line.strip().lstrip("#").strip()


def _same_anchor(a: str, b: str) -> bool:
    """Exact match after trimming; ASCII letters compare case-insensitively (P1-4)."""
    fold = lambda text: "".join(ch.lower() if ch.isascii() else ch for ch in text.strip())  # noqa: E731
    return fold(a) == fold(b)


def section_text(content: str, path_part: str, anchor: str) -> Optional[str]:
    """Body of the Markdown section whose heading equals `anchor` exactly; for other files the
    lines containing it. None when the section is not there."""
    lines = content.splitlines()
    if not anchor:
        return content
    if path_part.lower().endswith(_MARKDOWN):
        for index, line in enumerate(lines):
            if _HEADING.match(line) and _same_anchor(_heading_text(line), anchor):
                level = len(line) - len(line.lstrip("#"))
                body = []
                for following in lines[index + 1:]:
                    stripped = following.lstrip()
                    if _HEADING.match(stripped) and len(stripped) - len(stripped.lstrip("#")) <= level:
                        break
                    body.append(following)
                return "\n".join(body)
        return None
    hits = [line for line in lines if anchor in line]
    return "\n".join(hits) if hits else None


def section_exists(root: Path, pointer: str) -> bool:
    """`file#section`: the file exists and the section is found (exact heading in Markdown, a line otherwise)."""
    path_part, anchor = split_pointer(pointer)
    content = read_pointer(root, pointer)
    if content is None or not anchor:
        return False
    return section_text(content, path_part, anchor) is not None


def pointer_section(root: Path, pointer: str) -> Optional[str]:
    """Text a pointer designates: the whole file without an anchor, else the exact section."""
    path_part, anchor = split_pointer(pointer)
    content = read_pointer(root, pointer)
    if content is None:
        return None
    return section_text(content, path_part, anchor)


def pointer_exists(root: Path, pointer: str) -> bool:
    """File exists; when an anchor is given, the section is found."""
    if read_pointer(root, pointer) is None:
        return False
    return not split_pointer(pointer)[1] or section_exists(root, pointer)


def approved_part(content: str) -> str:
    """Text above the approval separator (owner page + technical page)."""
    lines = []
    for line in content.splitlines():
        if _SEPARATOR.search(line) or _DELIVERY.match(line):
            break
        lines.append(line)
    return "\n".join(lines)


def approval(content: str) -> Optional[dict]:
    """The owner-approval line above the separator: {time, source, line}."""
    for line in approved_part(content).splitlines():
        match = _APPROVAL.search(line)
        if match:
            body = match.group(1).strip()
            inner = re.search(r"[（(](.*)[)）]", body)
            source = ""
            when = None
            if inner:
                parts = re.split(r"[，,]", inner.group(1), maxsplit=1)
                when = find_time(parts[0])
                source = parts[1].strip() if len(parts) > 1 else ""
            return {"time": when, "source": source, "line": line.strip()}
    return None


def references(content: str) -> List[str]:
    found = [m.group(1).strip() for m in _BACKTICK.finditer(content)]
    found += [m.group(1).strip() for m in _LINK.finditer(content)]
    return [ref for ref in found if ref]


def cites_any(content: str, root: Path, pointers: List[str]) -> Tuple[List[str], List[str]]:
    """Citations of knowledge files above the approval line: (valid exact-section ones, broken ones).

    A citation without `#section`, or whose section cannot be found, counts as broken.
    """
    wanted = {normalize_relative(split_pointer(p)[0]) for p in pointers if split_pointer(p)[0]}
    ok, broken = [], []
    for ref in references(approved_part(content)):
        path_part = split_pointer(ref)[0]
        if not path_part or normalize_relative(path_part) not in wanted:
            continue
        (ok if section_exists(root, ref) else broken).append(ref)
    return ok, broken


def delivery_item_one(content: str) -> Optional[List[str]]:
    """Lines of item 1 in the last delivery note; None when there is no delivery note."""
    lines = content.splitlines()
    starts = [i for i, line in enumerate(lines) if _DELIVERY.match(line)]
    if not starts:
        return None
    item: List[str] = []
    inside = False
    for line in lines[starts[-1] + 1:]:
        if _HEADING.match(line):
            break
        number = _ITEM.match(line)
        if number:
            if number.group(1) == "1":
                inside = True
                item.append(line)
                continue
            if inside:
                break
        elif inside:
            item.append(line)
    return item


def item_is_empty(lines: List[str]) -> bool:
    """Item 1 with nothing after its marker and heading words."""
    text = " ".join(_MARKER.sub("", line).replace("每条验收", "").strip(" ：:") for line in lines)
    return not text.strip()


def case_names_by_component(lines: List[str], components: List[str]) -> Tuple[Dict[str, List[str]], List[str]]:
    """Backticked case names per component.

    Single-component tasks need no labels. Cross-component tasks need each line
    to start with `[component-id]` (after the list marker); names on unlabelled
    lines are returned as unattributed (that line is not checked).
    """
    attributed: Dict[str, List[str]] = {cid: [] for cid in components}
    unattributed: List[str] = []
    for line in lines:
        names = [m.group(1).strip() for m in _BACKTICK.finditer(line)]
        if not names:
            continue
        if len(components) == 1:
            attributed[components[0]].extend(names)
            continue
        label = _LABEL.match(_MARKER.sub("", line, count=1).lstrip())
        if label and label.group(1) in attributed:
            attributed[label.group(1)].extend(names)
        else:
            unattributed.extend(names)
    return attributed, unattributed


def machine_rows(content: str, components: List[str]) -> List[Tuple[Optional[str], List[str]]]:
    """Acceptance-table rows judged by machine, above the approval line: (component or None, case names).

    A row is a line with `|` cells whose judge cell mentions 机器 (header rows naming 判法 are skipped).
    Single-component tasks attribute every row to that component; otherwise a cell must equal a component id.
    """
    rows: List[Tuple[Optional[str], List[str]]] = []
    for line in approved_part(content).splitlines():
        if "|" not in line or "机器" not in line or "判法" in line:
            continue
        cells = [cell.strip() for cell in line.split("|")]
        names = [m.group(1).strip() for m in _BACKTICK.finditer(line)]
        if len(components) == 1:
            owner: Optional[str] = components[0]
        else:
            owner = next((cell for cell in cells if cell in components), None)
        rows.append((owner, names))
    return rows


def line_labels(lines: List[str]) -> List[str]:
    """`[component-id]` labels at the start of delivery item-1 lines (after the list marker)."""
    labels = []
    for line in lines:
        label = _LABEL.match(_MARKER.sub("", line, count=1).lstrip())
        if label:
            labels.append(label.group(1))
    return labels


def machine_lines_without_names(lines: List[str]) -> List[str]:
    """Delivery item-1 lines that say they were judged by machine but name no case (N17)."""
    return [line.strip() for line in lines if ("机器" in line or "machine" in line.lower())
            and not _BACKTICK.search(line)]


def source_readable(root: Path, source: str) -> bool:
    """An approval source is re-readable when it is a file pointer that exists (section too, if given)."""
    source = source.strip().strip("`")
    return bool(source) and pointer_exists(root, source)


_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})")


def approval_record_problem(root: Path, source: str, task_id: str, when) -> Optional[str]:
    """The approval source must hold one line naming the task and the approval time to the minute (P1-4)."""
    source = source.strip().strip("`")
    if not source_readable(root, source):
        return f"批准出处回读不到：{source or '（空）'}"
    text = pointer_section(root, source) or ""
    token = re.compile(r"(?<![\w.-])" + re.escape(task_id) + r"(?![\w.-])")
    for line in text.splitlines():
        if not token.search(line):
            continue
        for stamp in _STAMP.findall(line):
            parsed = parse_time(stamp)
            if parsed is not None and when is not None and \
                    parsed.replace(second=0, microsecond=0) == when.replace(second=0, microsecond=0):
                return None
    return f"批准出处 {source} 里没有一行同时写着任务号 {task_id} 和批准时间 {when:%Y-%m-%dT%H:%MZ}" if when else \
        f"批准出处 {source} 里没有任务号和批准时间"


def same_pointer(a: str, b: str) -> bool:
    path_a, anchor_a = split_pointer(a.strip().strip("`"))
    path_b, anchor_b = split_pointer(b.strip().strip("`"))
    return normalize_relative(path_a) == normalize_relative(path_b) and _same_anchor(anchor_a, anchor_b)

