"""`record gaps` (B2): alignment records that are approved but have no align or start in the ledger.

Read-only. Approval lines are parsed exactly as `status` parses them (r6–r8): only the real text above the
approval separator counts, not code blocks or quotes.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

from . import gitio
from .docs import approvals, plain_lines
from .ledger import evidence_checker, fold, ledger_path, read_events
from .profile import Profile, resolve, split_pointer

_TITLE = re.compile(r"^ {0,3}#[ \t]+对齐单")
_TASK = re.compile(r"任务号[ \t]*[:：]?[ \t]*([A-Za-z0-9][\w.-]*)")
_MARKDOWN = (".md", ".markdown")


def record_files(root: Path, profile: Profile) -> List[Path]:
    pointer = profile.data.get("alignment_records") or ""
    base = resolve(root, split_pointer(pointer)[0]) if pointer else None
    if base is None or not base.exists():
        return []
    if base.is_file():
        return [base]
    return sorted(p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in _MARKDOWN)


def task_of(content: str, path: Path) -> tuple:
    """(task id, where it came from): the `任务号` in the `# 对齐单` heading, else the file name."""
    for _, line, plain in plain_lines(content):
        if plain and _TITLE.match(line):
            found = _TASK.search(line)
            if found:
                return found.group(1), "标题"
            break
    return path.stem, "文件名"


def scan(root: Path, profile: Profile) -> dict:
    tasks, _ = fold(read_events(ledger_path(root, create=False)), evidence_checker(root))
    pointer = profile.data.get("alignment_records") or ""
    result = {"alignment_records": pointer, "scanned": 0, "gaps": [], "recorded": [], "not_approved": []}
    for path in record_files(root, profile):
        result["scanned"] += 1
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = gitio.evidence_name(root, path, str(path))
        found = approvals(content)
        first = found["first"]
        is_record = first is not None or any(plain and _TITLE.match(line) for _, line, plain in plain_lines(content))
        if not is_record:
            continue  # neither an alignment record nor an approval line: e.g. an approvals file
        task, origin = task_of(content, path)
        if first is None or first["problem"]:
            reason = "没有 `主人批准：` 行（代码块和引用里的不算）" if first is None else f"批准行{first['problem']}"
            result["not_approved"].append({"task": task, "file": name, "reason": reason})
            continue
        line = next((i + 1 for i, text, plain in plain_lines(content) if plain and text.strip() == first["line"]), None)
        entry = {"task": task, "task_from": origin, "file": name, "line": line, "approval": first["line"],
                 "problems": list(found["problems"])}
        folded = tasks.get(task)
        present = {"align": bool(folded and folded.by_type.get("align")), "start": bool(folded and folded.start)}
        entry["missing"] = [kind for kind in ("align", "start") if not present[kind]]
        (result["gaps"] if entry["missing"] else result["recorded"]).append(entry)
    return result


def render(result: dict) -> str:
    lines = [f"对齐单目录：{result['alignment_records'] or '（profile 没写 alignment_records）'}，扫描 {result['scanned']} 个文件"]
    words = {("align", "start"): "未入账（align 和 start 都没有）", ("start",): "已入账 align，还没有 start",
             ("align",): "有 start，没有 align"}
    lines.append(f"已批准、账上缺 align 或 start：{len(result['gaps'])} 件")
    for item in result["gaps"]:
        lines.append(f"  {item['task']}  {item['file']}:{item['line']}  {words[tuple(item['missing'])]}")
        lines.extend(f"    问题：{p}" for p in item["problems"])
    lines.append(f"已批准、已入账：{len(result['recorded'])} 件"
                 + (f"（{'、'.join(i['task'] for i in result['recorded'])}）" if result["recorded"] else ""))
    lines.append(f"没有有效批准行的对齐单：{len(result['not_approved'])} 个")
    lines.extend(f"  {item['task']}  {item['file']}：{item['reason']}" for item in result["not_approved"])
    return "\n".join(lines) + "\n"
