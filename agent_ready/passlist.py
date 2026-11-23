"""Parse a judge's output into a pass list (SPEC §2.1 judge.cmd, §2.3 Q3/Q4).

Exactly one of two protocols applies to a run, never substring matching:

* pytest: when the output contains pytest's "test session starts" banner, only
  the "short test summary info" section printed by `-rA` is read. `PASSED
  <nodeid>` lines are passes; captured test output elsewhere is ignored, so a
  test printing "PASS x" cannot add itself.
* line protocol: otherwise, whole lines `PASS <name>` (and `FAIL`, `SKIP`,
  `ERROR`) define the result.

SKIPPED, XFAIL and XPASS never count as passed. A name reported both passed
and failed counts as not passed.
"""

from __future__ import annotations

import re
from typing import Dict, List

_SESSION = re.compile(r"^=+ test session starts =+$")
_SUMMARY = re.compile(r"^=+ short test summary info =+$")
_BANNER = re.compile(r"^=+ .* =+$")
_FINAL = re.compile(r"^=+ (.*) in [0-9.]+s( \([^)]*\))? =+$")
_COUNT = re.compile(r"(\d+) (passed|failed|skipped|xfailed|xpassed|errors?|warnings?|deselected)")
_PYTEST_LINE = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) (.+)$")
_PROTOCOL_LINE = re.compile(r"^(PASS|FAIL|SKIP|ERROR) (\S.*)$")
_SKIP_GROUP = re.compile(r"^\[(\d+)\] ")


class JudgeOutput:
    def __init__(self) -> None:
        self.protocol = "none"
        self.passed: List[str] = []
        self.failed: Dict[str, Dict[str, str]] = {}
        self.errors: List[str] = []
        self.skipped = 0
        self.not_passed_other: List[str] = []  # XFAIL / XPASS

    def finish(self) -> "JudgeOutput":
        conflicting = [name for name in self.passed if name in self.failed]
        self.passed = [name for name in dict.fromkeys(self.passed) if name not in self.failed]
        self.conflicting = conflicting
        return self

    def as_dict(self) -> dict:
        return {
            "protocol": self.protocol,
            "passed": self.passed,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "not_passed_other": self.not_passed_other,
            "conflicting": getattr(self, "conflicting", []),
        }


def _split_message(rest: str):
    name, sep, message = rest.partition(" - ")
    return name.strip(), message.strip() if sep else ""


def _failure_kind(message: str) -> str:
    lowered = message.lstrip()
    if lowered.startswith("assert") or lowered.startswith("AssertionError"):
        return "assertion"
    return "other"


def _parse_pytest(lines: List[str], result: JudgeOutput) -> None:
    result.protocol = "pytest"
    in_summary = False
    summed_skips = 0
    final_skips = None
    for line in lines:
        if _SUMMARY.match(line):
            in_summary = True
            continue
        final = _FINAL.match(line)
        if final:
            counts = {kind: int(n) for n, kind in _COUNT.findall(final.group(1))}
            final_skips = counts.get("skipped", 0)
            in_summary = False
            continue
        if _BANNER.match(line):
            in_summary = False
            continue
        if not in_summary:
            continue
        match = _PYTEST_LINE.match(line)
        if not match:
            continue
        word, rest = match.groups()
        if word == "PASSED":
            name = rest.strip()
            if "::" in name:
                result.passed.append(name)
        elif word == "FAILED":
            name, message = _split_message(rest)
            result.failed[name] = {"kind": _failure_kind(message), "message": message[:300]}
        elif word == "ERROR":
            name, message = _split_message(rest)
            result.errors.append(name)
            result.failed.setdefault(name, {"kind": "error", "message": message[:300]})
        elif word == "SKIPPED":
            group = _SKIP_GROUP.match(rest)
            summed_skips += int(group.group(1)) if group else 1
        else:
            result.not_passed_other.append(_split_message(rest)[0])
    result.skipped = final_skips if final_skips is not None else summed_skips


def _parse_protocol(lines: List[str], result: JudgeOutput) -> None:
    result.protocol = "pass-lines"
    for line in lines:
        match = _PROTOCOL_LINE.match(line)
        if not match:
            continue
        word, name = match.group(1), match.group(2).rstrip()
        if word == "PASS":
            result.passed.append(name)
        elif word == "FAIL":
            result.failed[name] = {"kind": "assertion", "message": ""}
        elif word == "ERROR":
            result.errors.append(name)
            result.failed.setdefault(name, {"kind": "error", "message": ""})
        else:
            result.skipped += 1


def parse_output(text: str) -> JudgeOutput:
    lines = [line.rstrip("\r") for line in text.splitlines()]
    result = JudgeOutput()
    if any(_SESSION.match(line) for line in lines):
        _parse_pytest(lines, result)
    else:
        _parse_protocol(lines, result)
    return result.finish()


def path_of(name: str) -> str:
    """File part of a test name (`path::case` -> path); '' when the name carries no path."""
    if "::" in name:
        return name.split("::", 1)[0]
    return ""

