"""Read alignment records and delivery notes (SPEC §4.2, appendices B and C).

Only existence and shape are checked here: the approval line, cited
references, and the backticked case names in delivery-note item 1.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .profile import normalize_relative, resolve, split_pointer
from .state import find_time

_BACKTICK = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_APPROVAL = re.compile(r"主人批准\s*[:：]\s*(.*)$")
_APPROVAL_LINE = re.compile(r"批准线")
_DELIVERY = re.compile(r"^#{1,6}\s*交付")
_HEADING = re.compile(r"^#{1,6}\s")
_ITEM = re.compile(r"^\s*(\d+)\s*[.、)）]")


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


def pointer_exists(root: Path, pointer: str) -> bool:
    """File exists; when an anchor is given, its text appears in the file."""
    content = read_pointer(root, pointer)
    if content is None:
        return False
    anchor = split_pointer(pointer)[1]
    return not anchor or anchor in content


def approval(content: str) -> Optional[dict]:
    """First owner-approval line above the approval separator: {time, source, line}."""
    for line in content.splitlines():
        if _DELIVERY.match(line):
            break
        match = _APPROVAL.search(line)
        if match:
            body = match.group(1).strip()
            when = find_time(body)
            inner = re.search(r"[（(](.*)[)）]", body)
            source = ""
            if inner:
                parts = re.split(r"[，,]", inner.group(1), maxsplit=1)
                source = parts[1].strip() if len(parts) > 1 else ""
            return {"time": when, "source": source, "line": line.strip()}
        if _APPROVAL_LINE.search(line) and "──" in line:
            break
    return None


def references(content: str) -> List[str]:
    found = [m.group(1).strip() for m in _BACKTICK.finditer(content)]
    found += [m.group(1).strip() for m in _LINK.finditer(content)]
    return [ref for ref in found if ref]


def cites_any(content: str, root: Path, pointers: List[str]) -> Tuple[List[str], List[str]]:
    """(cited knowledge pointers that exist, cited ones that do not)."""
    wanted = {normalize_relative(split_pointer(p)[0]) for p in pointers if split_pointer(p)[0]}
    ok, missing = [], []
    for ref in references(content):
        path_part = split_pointer(ref)[0]
        if not path_part or normalize_relative(path_part) not in wanted:
            continue
        (ok if pointer_exists(root, ref) else missing).append(ref)
    return ok, missing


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


def case_names_by_component(lines: List[str], components: List[str]) -> Tuple[Dict[str, List[str]], List[str]]:
    """Backticked case names per component; single-component tasks need no labels.

    Returns ({component: [names]}, unattributed names).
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
        bare = _BACKTICK.sub(" ", line)
        mentioned = [cid for cid in components if re.search(r"(?<![\w-])" + re.escape(cid) + r"(?![\w-])", bare)]
        if not mentioned:
            unattributed.extend(names)
        for cid in mentioned:
            attributed[cid].extend(names)
    return attributed, unattributed
