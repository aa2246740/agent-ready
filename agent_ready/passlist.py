"""Parse a judge's output into structured results (SPEC §2.1 judge.cmd, §2.3 Q3/Q4).

ANSI colour codes are removed first. The protocol is detected per run, never
by substring matching:

* pytest: any pytest marker (session banner, "short test summary info",
  the final count line in normal or `-q` form). Names come from the `-rA`
  short summary and the `-v` per-test lines; captured test output is never
  read, so a test printing "PASS x" cannot add itself. Node IDs are parsed
  structurally (`path::Class::func[params]`); params may contain spaces,
  `::` and ` - `. A FAILED / ERROR summary line whose ID could end at more
  than one `]` is resolved with the `-v` lines or the failure section
  headers; when that still is not unique the entry is "ambiguous": neither
  passed nor failed, and pending (r6 ruling 13). The final count line is
  the collection evidence.
* pass lines: whole lines `PASS|FAIL|SKIP|ERROR|DESELECTED <name>` plus a
  `COLLECTED <N>` declaration as the collection evidence.
* unittest: `python -m unittest -v` (SPEC §7.5): result lines `method (module.Class) ... ok` (3.10 and
  earlier) or `method (module.Class.method) ... ok` (3.11+), the failure titles `FAIL: ...` /
  `ERROR: ...` / `UNEXPECTED SUCCESS: ...`, `Ran N tests in ...` as the collection evidence and the
  `OK` / `FAILED (...)` line after it. Names stay `module.Class.method` here; the verify step maps the
  module to a tracked file (`path.py::Class::method`).
* unknown: none of these recognised. This is not "zero passes".

SKIPPED, XFAIL and XPASS never count as passed. A name reported in more
than one outcome is a conflict and does not count as passed.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SESSION = re.compile(r"^=+ test session starts =+$")
_SUMMARY = re.compile(r"^=+ short test summary info =+$")
_BANNER = re.compile(r"^=+ .* =+$")
_COUNT_PHRASE = (
    r"(?:subtests?\s+(?:passed|failed|skipped|xfailed|xpassed|errors?)"
    r"|passed|failed|skipped|xfailed|xpassed|errors?|warnings?|deselected|reruns?)"
)
_COUNTS = r"(?:no tests ran|\d+ " + _COUNT_PHRASE + r"(?:, \d+ " + _COUNT_PHRASE + r")*)"
_FINAL = re.compile(r"^(?:=+ )?(" + _COUNTS + r") in [0-9.]+s(?: \([^)]*\))?(?: =+)?$")
_FINAL_CANDIDATE = re.compile(r"^(?:=+\s*)?(?:\d+\s+[A-Za-z]|no tests ran).*\bin\s+[0-9.]+s(?:\s*\([^)]*\))?(?:\s*=+)?$")
_COUNT = re.compile(r"(\d+) (" + _COUNT_PHRASE + r")")
_COLLECTED_HEADER = re.compile(r"collected (\d+) items?(?: / (\d+) deselected)?")
_WORDS = ("PASSED", "FAILED", "ERROR", "SKIPPED", "XFAIL", "XPASS")
_SUMMARY_LINE = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) (.+)$")
_SUBFAILED_LINE = re.compile(r"^SUBFAILED(?:\[[^\]]*\])?(?:\s*\([^)]*\))?\s+(.+)$")
_PERCENT = re.compile(r"\s*\[\s*\d+%\]$")
_PROTOCOL_LINE = re.compile(r"^(PASS|FAIL|SKIP|ERROR|DESELECTED) (\S.*)$")
_PROTOCOL_COLLECTED = re.compile(r"^COLLECTED (\d+)$")
_SKIP_GROUP = re.compile(r"^\[(\d+)\] ")
_SEGMENT = re.compile(r"[^\s:\[\]]+")
_AFTER_ID = re.compile(r"$|\s+-\s|\s+(?:" + "|".join(_WORDS) + r")\b|\s*\[\s*\d+%\]")


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


_NO_MESSAGE_AFTER = re.compile(r"\s*$|\s+(?:" + "|".join(_WORDS) + r")\b|\s*\[\s*\d+%\]")


def _matching_bracket(text: str, start: int) -> Optional[int]:
    """Index of the `]` closing the `[` at `start`, counting nested brackets; None when unbalanced."""
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "[":
            depth += 1
        elif text[index] == "]":
            depth -= 1
            if depth == 0:
                return index
    return None


def _param_start(text: str) -> Optional[int]:
    """Index after `path::Class::func` (where a `[params]` block would start); None without `::`."""
    match = re.match(r"[^\s:][^:]*?::", text)
    if not match:
        return None
    pos = match.end()
    while True:
        segment = _SEGMENT.match(text, pos)
        if not segment:
            break
        pos = segment.end()
        if text.startswith("::", pos):
            pos += 2
            continue
        break
    return pos


def split_candidates(text: str) -> List[Tuple[str, str]]:
    """Every structural split of `nodeid - message`: one per `]` that could end the parameter block."""
    pos = _param_start(text)
    if pos is None:
        return [split_nodeid(text)]
    if text.startswith("[", pos):
        closes = [i for i in range(pos + 1, len(text)) if text[i] == "]" and _AFTER_ID.match(text, i + 1)]
        if closes:
            return [(text[:i + 1], text[i + 1:]) for i in closes]
    return [(text[:pos], text[pos:])]


def short_name(nodeid: str) -> str:
    """The title pytest prints over a failure: `Class.func[params]` for `path::Class::func[params]`."""
    rest = nodeid.split("::", 1)[1] if "::" in nodeid else nodeid
    cut = rest.find("[")
    head, params = (rest, "") if cut < 0 else (rest[:cut], rest[cut:])
    return head.replace("::", ".") + params


def split_nodeid(text: str, message: bool = True) -> Tuple[str, str]:
    """Split `nodeid<rest>` structurally; rest starts with ' - msg', ' STATUS', '' etc.

    Parameters are matched as balanced brackets (r5 ruling 8), so `t[[a] - b]` stays whole. With
    `message=False` (PASSED summary lines, `-v` status lines: nothing but a status can follow the ID),
    the ID runs to the last `]` that is followed only by the end or a status word.
    """
    pos = _param_start(text)
    if pos is None:
        # No '::' (e.g. a collection error on a file): the ID ends at ' - ' or a status word.
        end = re.search(r"\s+-\s|\s+(?:" + "|".join(_WORDS) + r")\b|\s*\[\s*\d+%\]|$", text)
        return text[:end.start()].strip(), text[end.start():]
    if text.startswith("[", pos):
        closes = [i for i in range(pos + 1, len(text)) if text[i] == "]" and _AFTER_ID.match(text, i + 1)]
        if not message:
            final = [i for i in closes if _NO_MESSAGE_AFTER.match(text, i + 1)]
            if final:
                return text[:final[-1] + 1], text[final[-1] + 1:]
        balanced = _matching_bracket(text, pos)
        if balanced is not None and balanced in closes:
            return text[:balanced + 1], text[balanced + 1:]
        if closes:
            return text[:closes[0] + 1], text[closes[0] + 1:]
    return text[:pos], text[pos:]


def _kind(message: str) -> str:
    stripped = message.lstrip()
    if stripped.startswith(("assert", "AssertionError", "Failed: DID NOT RAISE")):
        return "assertion"
    return "other"


class JudgeOutput:
    def __init__(self) -> None:
        self.protocol = "unknown"
        self.passed: List[str] = []
        self.failed: Dict[str, Dict[str, str]] = {}
        self.errors: List[str] = []
        self.skipped: List[str] = []
        self.skipped_count = 0
        self.other: List[str] = []  # XFAIL / XPASS
        self.deselected: List[str] = []
        self.deselected_count = 0
        self.conflicting: List[str] = []
        self.collected_names: Optional[List[str]] = None
        self.collected_count: Optional[int] = None
        self.collection_source = ""
        self.final_counts: Optional[Dict[str, int]] = None
        self.problems: List[str] = []
        self.parse_errors: List[dict] = []
        self.fail_aliases: set = set()
        self.names_missing = False
        self.ambiguous: List[dict] = []

    def add_pass(self, name: str) -> None:
        self.passed.append(name)

    def finish(self) -> "JudgeOutput":
        outcomes: Dict[str, set] = {}
        for name in self.fail_aliases:  # raw FAIL/ERROR text, so `PASS x - y` vs `FAIL x - y` still conflicts
            outcomes.setdefault(name, set()).add("fail")
        for name in self.passed:
            outcomes.setdefault(name, set()).add("pass")
        for name in self.failed:
            outcomes.setdefault(name, set()).add("fail")
        for name in self.errors:
            outcomes.setdefault(name, set()).add("error")
        for name in self.skipped:
            outcomes.setdefault(name, set()).add("skip")
        for name in self.other:
            outcomes.setdefault(name, set()).add("other")
        self.conflicting = sorted(name for name, kinds in outcomes.items() if len(kinds) > 1)
        self.passed = [name for name in dict.fromkeys(self.passed) if name not in self.conflicting]
        return self

    def reported(self) -> List[str]:
        names = list(self.passed) + list(self.failed) + self.errors + self.skipped + self.other + self.conflicting
        return sorted(set(names))

    def as_dict(self) -> dict:
        return {
            "protocol": self.protocol,
            "passed": self.passed,
            "failed": self.failed,
            "errors": sorted(set(self.errors)),
            "skipped": sorted(set(self.skipped)),
            "skipped_count": self.skipped_count,
            "other": sorted(set(self.other)),
            "deselected": sorted(set(self.deselected)),
            "deselected_count": self.deselected_count,
            "conflicting": self.conflicting,
            "collected": {"names": self.collected_names, "count": self.collected_count,
                          "source": self.collection_source},
            "final_counts": self.final_counts,
            "problems": self.problems,
            "parse_errors": self.parse_errors,
            "names_missing": self.names_missing,
            "ambiguous": self.ambiguous,
        }


def _record(result: JudgeOutput, word: str, name: str, message: str, verbose: Dict[str, set]) -> None:
    if word == "PASSED":
        result.add_pass(name)
    elif word == "FAILED":
        result.failed[name] = {"kind": _kind(message), "message": message[:300]}
    elif word == "ERROR":
        result.errors.append(name)
        result.failed.setdefault(name, {"kind": "error", "message": message[:300]})
    elif word == "SKIPPED":
        result.skipped.append(name)
    else:
        result.other.append(name)
    verbose.setdefault(name, set()).add(word)


_FAILURE_TITLE = re.compile(r"^_{2,} (.+?) _{2,}$")


def _known_names(lines: List[str]) -> Tuple[Dict[str, set], set]:
    """Names to resolve an ambiguous summary line: `-v` lines (name -> status words) and failure titles."""
    verbose: Dict[str, set] = {}
    titles = set()
    section = "start"
    for line in lines:
        if _SESSION.match(line):
            section = "progress"
        elif _SUMMARY.match(line) or _FINAL.match(line):
            section = "summary"
        elif _BANNER.match(line):
            section = line.strip("= ").strip()
        elif section in ("start", "progress") and "::" in line and _PERCENT.search(line):
            name, tail = split_nodeid(_PERCENT.sub("", line), message=False)
            word = tail.strip().split(" ", 1)[0] if tail.strip() else ""
            if word in _WORDS:
                verbose.setdefault(name, set()).add(word)
        elif section in ("FAILURES", "ERRORS"):
            title = _FAILURE_TITLE.match(line)
            if title:
                titles.add(title.group(1))
    return verbose, titles


def _resolve(word: str, rest: str, verbose: Dict[str, set], titles: set) -> Optional[Tuple[str, str]]:
    candidates = split_candidates(rest)
    if len(candidates) == 1:
        return candidates[0]
    known = [c for c in candidates if word in verbose.get(c[0], ()) or short_name(c[0]) in titles]
    return known[0] if len(known) == 1 else None


def _is_pytest(lines: List[str]) -> bool:
    return any(_SESSION.match(line) or _SUMMARY.match(line) or _FINAL.match(line) for line in lines)


def _count_key(kind: str) -> str:
    parts = kind.split()
    if len(parts) == 2:
        sub = "error" if parts[1].startswith("error") else parts[1]
        return f"subtests_{sub}"
    if kind.startswith("error"):
        return "error"
    if kind.startswith("warning"):
        return "warning"
    if kind.startswith("rerun"):
        return "rerun"
    return kind


def _parse_pytest(lines: List[str], result: JudgeOutput) -> None:
    result.protocol = "pytest"
    in_summary = False
    summed_skips = 0
    statuses: Dict[str, set] = {}
    verbose_names: List[str] = []
    regular_failed: set = set()
    subfailed_entries = 0
    bad_final: Optional[Tuple[int, str]] = None
    header_count = header_deselected = None
    section = "start"  # start -> progress (after the session banner) -> other sections
    # Only the LAST short test summary is pytest's own; earlier ones were printed by tests (N13).
    summaries = [index for index, line in enumerate(lines) if _SUMMARY.match(line)]
    last_summary = summaries[-1] if summaries else -1
    verbose, titles = _known_names(lines)
    for index, line in enumerate(lines):
        if _SESSION.match(line):
            section = "progress"
            continue
        if _SUMMARY.match(line):
            in_summary = index == last_summary
            section = "summary"
            continue
        final = _FINAL.match(line)
        if final:
            counts: Dict[str, int] = {}
            for number, kind in _COUNT.findall(final.group(1)):
                key = _count_key(kind)
                counts[key] = counts.get(key, 0) + int(number)
            result.final_counts = counts
            in_summary = False
            continue
        if _FINAL_CANDIDATE.match(line) and (section in ("start", "progress", "summary") or index >= len(lines) - 3):
            bad_final = (index + 1, line)
            in_summary = False
            continue
        if _BANNER.match(line):
            in_summary = False
            section = "other"
            continue
        header = _COLLECTED_HEADER.search(line)
        if header and not in_summary and ("collected" in line and line.lstrip().startswith(("collected", "collecting"))):
            header_count = int(header.group(1))
            header_deselected = int(header.group(2) or 0)
            continue
        if in_summary:
            match = _SUMMARY_LINE.match(line)
            if not match:
                subfail = _SUBFAILED_LINE.match(line)
                if subfail:
                    rest = subfail.group(1)
                    chosen = _resolve("FAILED", rest, verbose, titles)
                    if chosen is None:
                        result.ambiguous.append({"word": "FAILED", "line": rest[:300],
                                                 "candidates": [c[0] for c in split_candidates(rest)]})
                        continue
                    name, tail = chosen
                    message = tail.split(" - ", 1)[1] if " - " in tail else ""
                    _record(result, "FAILED", name, message, statuses)
                    subfailed_entries += 1
                continue
            word, rest = match.groups()
            if word == "SKIPPED":
                group = _SKIP_GROUP.match(rest)
                if group:
                    summed_skips += int(group.group(1))
                    continue
            if word == "PASSED":
                name, tail = split_nodeid(rest, message=False)
            else:
                chosen = _resolve(word, rest, verbose, titles)
                if chosen is None:  # r6 ruling 13: not unique even with -v and the failure titles
                    result.ambiguous.append({"word": word, "line": rest[:300],
                                             "candidates": [c[0] for c in split_candidates(rest)]})
                    continue
                name, tail = chosen
            message = tail.split(" - ", 1)[1] if " - " in tail else ""
            _record(result, word, name, message, statuses)
            if word == "FAILED":
                regular_failed.add(name)
            continue
        # `-v` per-test line: "<nodeid> STATUS [...] [ NN%]"
        if section in ("start", "progress") and "::" in line and _PERCENT.search(line):
            name, tail = split_nodeid(_PERCENT.sub("", line), message=False)
            word = tail.strip().split(" ", 1)[0] if tail.strip() else ""
            if word in _WORDS:
                verbose_names.append(name)
                if word != "SKIPPED" or name not in result.skipped:
                    _record(result, word, name, "", statuses)
                if word == "FAILED":
                    regular_failed.add(name)
    counts = result.final_counts or {}
    result.skipped_count = counts.get("skipped", max(summed_skips, len(set(result.skipped))))
    result.deselected_count = counts.get("deselected", header_deselected or 0)
    for name, words in statuses.items():
        if len(words) > 1 and words != {"FAILED", "ERROR"}:
            result.conflicting.append(name)
    if verbose_names:
        result.collected_names = sorted(set(verbose_names))
        result.collection_source = "pytest -v"
    if header_count is not None:
        result.collected_count = header_count - (header_deselected or 0)
        result.collection_source = result.collection_source or "pytest collected N items"
    elif result.final_counts is not None:
        result.collected_count = sum(counts.get(k, 0) for k in ("passed", "failed", "skipped", "xfailed", "xpassed"))
        result.collection_source = result.collection_source or "pytest final counts"
    # Plain `-q` prints only the count of passes, never their names: that is "names missing"
    # (pending), not "zero passes" and not a contradiction.
    result.names_missing = counts.get("passed", 0) > 0 and not result.passed and not verbose_names
    if result.final_counts is None:
        if bad_final is not None:
            lineno, raw = bad_final
            result.parse_errors.append({"line_no": lineno, "line": raw[:200], "reason": "pytest 汇总行格式解析不了"})
            result.problems.append(f"第 {lineno} 行解析失败（pytest 汇总行格式不认识）：{raw[:200]}")
        else:
            last_no = len(lines)
            last_line = lines[-1][:200] if lines else ""
            result.parse_errors.append({"line_no": last_no, "line": last_line, "reason": "pytest 输出没有最后的计数行"})
            result.problems.append(f"pytest 输出没有最后的计数行，核对不了收集数（共 {last_no} 行）")
    else:
        passed_names = set(result.passed)
        if not result.names_missing and len(passed_names) != counts.get("passed", 0):
            result.problems.append(f"通过名单 {len(passed_names)} 条，和最后计数行的 {counts.get('passed', 0)} passed 不一致")
        failed_names = {n for n, v in result.failed.items() if v["kind"] != "error"}
        unresolved = sum(1 for entry in result.ambiguous if entry["word"] == "FAILED")
        failed_total = (len(regular_failed) + subfailed_entries + unresolved) if subfailed_entries \
            else (len(failed_names) + unresolved)
        if failed_total != counts.get("failed", 0):
            result.problems.append(f"失败名单 {failed_total} 条，和最后计数行的 {counts.get('failed', 0)} failed 不一致")


def _parse_protocol(lines: List[str], result: JudgeOutput) -> None:
    seen = False
    for line in lines:
        collected = _PROTOCOL_COLLECTED.match(line)
        if collected:
            seen = True
            if result.collected_count is not None and result.collected_count != int(collected.group(1)):
                result.problems.append("COLLECTED 声明了不止一次，而且数字不同")
            result.collected_count = int(collected.group(1))
            result.collection_source = "COLLECTED 声明"
            continue
        match = _PROTOCOL_LINE.match(line)
        if not match:
            continue
        seen = True
        word, name = match.group(1), match.group(2).rstrip()
        if word in ("FAIL", "ERROR", "SKIP"):
            raw = name
            # `FAIL x - reason`: the reason is not part of the name (N18).
            name = split_nodeid(raw)[0] if "::" in raw else raw.partition(" - ")[0].rstrip()
            if word != "SKIP" and raw != name:
                result.fail_aliases.add(raw)
        if word == "PASS":
            result.add_pass(name)
        elif word == "FAIL":
            result.failed[name] = {"kind": "assertion", "message": ""}
        elif word == "ERROR":
            result.errors.append(name)
            result.failed.setdefault(name, {"kind": "error", "message": ""})
        elif word == "SKIP":
            result.skipped.append(name)
        else:
            result.deselected.append(name)
    if not seen:
        return
    result.protocol = "pass-lines"
    result.skipped_count = len(set(result.skipped))
    result.deselected_count = len(set(result.deselected))


_UT_HEAD = r"(?P<method>[A-Za-z_]\w*) \((?P<id>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\)"
# A result starts the line, or (3.10 and earlier, after a subtest failure) right after the previous `... `.
_UT_START = re.compile(r"(?:^|(?<=\.\.\. ))(?=[A-Za-z_]\w* \([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\)(?: \([^)]*\))?(?: \.\.\.|$))")
_UT_SEGMENT = re.compile(r"^" + _UT_HEAD + r"(?P<sub> \(.*?\))?(?: \.\.\.(?: (?P<status>.*))?)?$")
_UT_STATUS = re.compile(r"^(ok|FAIL|ERROR|skipped(?: .*)?|expected failure|unexpected success)$")
_UT_TAIL = re.compile(r"^(?P<text>.*) \.\.\. (?P<status>ok|FAIL|ERROR|skipped(?: .*)?|expected failure|unexpected success)$")
_UT_TITLE = re.compile(r"^(FAIL|ERROR|UNEXPECTED SUCCESS): " + _UT_HEAD + r"(?: \(.*\))?$")
_UT_RAN = re.compile(r"^Ran (\d+) tests? in [0-9.]+s$")
_UT_FINAL = re.compile(r"^(OK|FAILED)(?: \((.*)\))?$")
_UT_COUNT = re.compile(r"(failures|errors|skipped|expected failures|unexpected successes)=(\d+)")


def _ut_name(method: str, ident: str) -> str:
    """`module.Class.method` from either bracket form (3.11+ repeats the method)."""
    return ident if ident.endswith("." + method) and ident.count(".") >= 2 else f"{ident}.{method}"


def _is_unittest(lines: List[str]) -> bool:
    return any(_UT_RAN.match(line) for line in lines) or any(
        (m := _UT_SEGMENT.match(line)) and m.group("status") is not None and _UT_STATUS.match(m.group("status") or "")
        for line in lines)


def _parse_unittest(lines: List[str], result: JudgeOutput) -> None:
    result.protocol = "unittest"
    statuses: Dict[str, str] = {}
    order: List[str] = []
    titles: Dict[str, str] = {}
    waiting: Optional[str] = None  # the last test whose result is not on its own line yet
    ran = final = None
    for number, line in enumerate(lines, 1):
        title = _UT_TITLE.match(line)
        if title:
            titles.setdefault(_ut_name(title.group("method"), title.group("id")), title.group(1))
            waiting = None
            continue
        match = _UT_RAN.match(line)
        if match:
            ran = (number, int(match.group(1)))
            waiting = None
            continue
        if ran is not None and final is None:
            done = _UT_FINAL.match(line)
            if done:
                final = (done.group(1), {k: int(v) for k, v in _UT_COUNT.findall(done.group(2) or "")})
                continue
        stripped = line.strip()
        pieces = [piece for piece in _UT_START.split(stripped) if piece] if _UT_START.match(stripped) else []
        if pieces:
            for piece in pieces:
                seg = _UT_SEGMENT.match(piece.rstrip())
                if not seg:
                    continue
                name = _ut_name(seg.group("method"), seg.group("id"))
                status = (seg.group("status") or "").strip()
                if seg.group("sub"):  # a failing subtest (3.11+): the whole test does not pass
                    if status in ("FAIL", "ERROR"):
                        titles.setdefault(name, status)
                    continue
                if name not in statuses:
                    order.append(name)
                    statuses[name] = ""
                if _UT_STATUS.match(status):
                    statuses[name] = status
                    waiting = None
                else:
                    waiting = name  # docstring line, or the test's own output after `...`: result comes later
            continue
        if waiting is not None:
            tail = _UT_TAIL.match(stripped)
            status = tail.group("status") if tail else (stripped if _UT_STATUS.match(stripped) else None)
            if status:
                statuses[waiting] = status
                waiting = None
    for name in order:
        status = statuses[name]
        if name in titles:
            if titles[name] == "UNEXPECTED SUCCESS":
                result.other.append(name)
            elif titles[name] == "ERROR":
                result.errors.append(name)
            else:
                result.failed[name] = {"kind": "assertion", "message": ""}
        elif status == "ok":
            result.add_pass(name)
        elif status == "FAIL":
            result.failed[name] = {"kind": "assertion", "message": ""}
        elif status == "ERROR":
            result.errors.append(name)
        elif status.startswith("skipped"):
            result.skipped.append(name)
        elif status in ("expected failure", "unexpected success"):
            result.other.append(name)
        else:
            result.ambiguous.append({"word": "unittest", "line": name, "candidates": [name]})
    for name, kind in titles.items():  # a failure title for a test with no result line (e.g. a load error)
        if name not in statuses:
            if kind == "ERROR":
                result.errors.append(name)
            elif kind == "FAIL":
                result.failed[name] = {"kind": "assertion", "message": ""}
            else:
                result.other.append(name)
    result.skipped_count = len(set(result.skipped))
    if order:
        result.collected_names = sorted(set(order) | set(titles))
    if ran is None or final is None:
        missing = "`Ran N tests` 这一行" if ran is None else "`Ran` 后面的 `OK` 或 `FAILED (…)` 汇总行"
        last = (len(lines), lines[-1][:200]) if lines else (0, "")
        result.parse_errors.append({"line_no": last[0], "line": last[1], "reason": f"unittest 输出没有 {missing}（可能中途崩溃）"})
        result.problems.append(f"unittest 输出没有 {missing}，核对不了收集数")
        return
    result.collected_count = ran[1]
    result.collection_source = "unittest Ran N tests"
    word, counts = final
    result.final_counts = {"passed": len(set(result.passed)), "failed": counts.get("failures", 0),
                           "error": counts.get("errors", 0), "skipped": counts.get("skipped", 0)}
    result.skipped_count = counts.get("skipped", result.skipped_count)
    if not order and ran[1] > 0:
        result.names_missing = True  # dots only: unittest without -v
        return
    if len(set(order)) != ran[1]:
        result.problems.append(f"unittest 结果行 {len(set(order))} 条，和 `Ran {ran[1]} tests` 不一致")
    fail_titles = sum(1 for line in lines if line.startswith("FAIL: "))
    error_titles = sum(1 for line in lines if line.startswith("ERROR: "))
    if (fail_titles, error_titles) != (counts.get("failures", 0), counts.get("errors", 0)):
        result.problems.append(f"unittest 汇总行的失败 {counts.get('failures', 0)}、错误 {counts.get('errors', 0)}，"
                               f"和详情标题的 {fail_titles}、{error_titles} 不一致")
    if word == "OK" and (result.failed or result.errors):
        result.problems.append("unittest 汇总行写 OK，但有失败或错误")


def parse_output(text: str) -> JudgeOutput:
    lines = [strip_ansi(line).rstrip("\r") for line in strip_ansi(text).splitlines()]
    result = JudgeOutput()
    if _is_pytest(lines):
        _parse_pytest(lines, result)
    else:
        _parse_protocol(lines, result)
        if result.protocol == "unknown" and _is_unittest(lines):
            _parse_unittest(lines, result)
    result.finish()
    if result.protocol == "unknown":
        first = next(((idx + 1, ln) for idx, ln in enumerate(lines) if ln.strip()), None)
        if first is not None:
            result.parse_errors.append({"line_no": first[0], "line": first[1][:200], "reason": "识别不了通过名单协议"})
        else:
            result.parse_errors.append({"line_no": 0, "line": "", "reason": "裁判没有任何输出"})
    if result.protocol == "pass-lines" and result.collected_count is not None:
        reported = set(result.reported())
        if len(reported) != result.collected_count:
            result.problems.append(f"COLLECTED 声明 {result.collected_count} 条，实际报告了 {len(reported)} 条")
    if result.collected_names is not None:
        unknown = [name for name in result.passed if name not in result.collected_names]
        if unknown:
            result.problems.append(f"通过名单里有没收集到的用例：{', '.join(unknown[:5])}")
            result.passed = [name for name in result.passed if name not in unknown]
    return result


def path_of(name: str) -> str:
    """File part of a test name (`path::case` -> path); '' when the name carries no path."""
    if "::" in name:
        return name.split("::", 1)[0]
    return ""


def function_of(name: str) -> str:
    """Last `::` segment without parametrisation (`a.py::T::f[x::y]` -> `f`).

    The parameter block is cut off before splitting on `::`, so `::` inside parameters is kept out (P2-3).
    """
    nodeid, _ = split_nodeid(name)
    if "::" not in nodeid:
        return ""
    segments = nodeid.split("::", 1)[1]
    cut = segments.find("[")
    if cut >= 0:
        segments = segments[:cut]
    return segments.split("::")[-1]
