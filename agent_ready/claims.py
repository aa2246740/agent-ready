"""Unsourced conclusions in alignment records (SPEC §4.4): a reminder, never a level or a gate.

Only the approved body (above the approval line) is read, only ordinary text lines (no code blocks, quotes,
headings or approval lines). A line is cut into sentences (`。！？；` `!?;`, `. `, table cells) and each
sentence into clauses (`，：` `,:`). A clause is reported when it carries a conclusion word, its own clause
carries no hedge, the sentence does not start with or contain 待证 / TBD, and the sentence names no source:
a path or `文件#小节` in backticks, a Markdown link, a commit id, a receipt id or a URL.
"""

from __future__ import annotations

import re
from typing import List

from .docs import approved_part, plain_lines

_CONCLUSION = re.compile(
    r"兼容|可行|可逆|稳定(?:低于|高于|小于|大于|不超过|在)|覆盖(?:了)?(?:全部|所有)|全部覆盖|全覆盖"
    r"|都能|均能|全部能|全都能|做得完|相互独立|互相独立|彼此独立|互不影响|本来(?:就)?(?:不)?成立"
    r"|一定|必然|肯定|完全|总是|永远|从不|从来不|不可能|零风险|无风险|没有风险|完整(?=\s*\d)"
    r"|(?<![A-Za-z0-9_-])(?:in)?compatible|(?<![A-Za-z0-9_-])(?:in)?feasible|(?<![A-Za-z0-9_-])(?:ir)?reversible"
    r"|(?<![A-Za-z0-9_-])(?:always|never|guaranteed?|guarantees|all|impossible|independent|fully|completely)"
    r"(?![A-Za-z0-9_-])", re.I)
_HEDGE = re.compile(r"估计|预计|假设|(?<!不)可能|(?<![A-Za-z0-9_-])(?:estimated?|estimates|expected|expect|assumed?"
                    r"|assuming|assumption|may|might|likely|probably|possibly|perhaps)(?![A-Za-z0-9_-])", re.I)
_PENDING = re.compile(r"待证|未证|(?<![A-Za-z0-9_-])(?:TBD|unverified|to be verified)(?![A-Za-z0-9_-])", re.I)
_HEAD_HEDGE = re.compile(r"^\s*(?:待证|估计|预计|假设|可能)\s*[：:]")
_BACKTICK = re.compile(r"`([^`\n]+)`")
_PATH = re.compile(r"^[^\s<>`]*(?:/|#)[^\s<>`]*$|^[^\s<>`/#]+\.[A-Za-z][A-Za-z0-9]{0,7}$")
_LINK = re.compile(r"\]\([^)\s]+\)")
_URL = re.compile(r"https?://\S+", re.I)
_COMMIT = re.compile(r"(?<![0-9A-Za-z])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z])")
_RECEIPT = re.compile(r"(?<![0-9A-Za-z])[a-z]{1,4}-\d{8}T\d{6}Z-[0-9a-f]{8}(?![0-9A-Za-z])")
_SENTENCE = re.compile(r"[。！？；!?;|]|(?<![0-9])\.(?=\s|$)")  # `3. ` is a list number, not an end
_CLAUSE = re.compile(r"[，：,:]")
_COMMENT = re.compile(r"<!--.*?-->")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}")


def _has_source(sentence: str) -> bool:
    if any(_PATH.match(span.strip()) for span in _BACKTICK.findall(sentence)):
        return True
    return bool(_LINK.search(sentence) or _URL.search(sentence) or _COMMIT.search(sentence)
                or _RECEIPT.search(sentence))


def _sentences(line: str) -> List[str]:
    """Split outside backtick spans, so a path like `a.py` or a `|` in code never cuts a sentence."""
    parts, start, depth = [], 0, False
    index = 0
    while index < len(line):
        char = line[index]
        if char == "`":
            depth = not depth
        elif not depth and _SENTENCE.match(line, index):
            parts.append(line[start:index + 1])
            start = index + 1
        index += 1
    parts.append(line[start:])
    return [part for part in parts if part.strip()]


def _clauses(sentence: str) -> List[str]:
    parts, start, depth = [], 0, False
    for index, char in enumerate(sentence):
        if char == "`":
            depth = not depth
        elif not depth and _CLAUSE.match(char):
            parts.append(sentence[start:index + 1])
            start = index + 1
    parts.append(sentence[start:])
    return parts


def unsourced_claims(content: str) -> List[dict]:
    """[{line, text, words}] for the approved body of one alignment record; line numbers are 1-based."""
    lines = approved_part(content).splitlines()
    found: List[dict] = []
    for index, line, plain in plain_lines("\n".join(lines)):
        stripped = line.strip()
        if not plain or not stripped or _HEADING.match(line) or _TABLE_RULE.match(stripped) \
                or stripped.startswith(("主人批准", "补充批准")):
            continue
        text = _COMMENT.sub("", line)
        words: List[str] = []
        sentences: List[str] = []
        for sentence in _sentences(text):
            if _PENDING.search(sentence) or _has_source(sentence):
                continue
            hit = []
            covered = False
            for clause in _clauses(sentence):
                if _HEAD_HEDGE.match(clause):
                    covered = True  # `待证：…` / `预计：…` covers the rest of the sentence
                if covered or _HEDGE.search(_BACKTICK.sub("", clause)):
                    continue
                hit.extend(match.group(0) for match in _CONCLUSION.finditer(_BACKTICK.sub("", clause)))
            if hit:
                words.extend(hit)
                sentences.append(sentence.strip(" |\t"))
        if words:
            found.append({"line": index + 1, "text": " … ".join(sentences)[:240],
                          "words": list(dict.fromkeys(words))})
    return found
