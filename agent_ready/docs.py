"""Read alignment records and delivery notes (SPEC §4.2, appendices B and C).

Parsed strictly by the appendix B and C templates (r6 rulings 1-5); a line that does not match the
template is reported as a format problem (the caller makes it pending), never guessed at:

* the approval separator is a line of its own that starts with `─` and contains 批准线, outside code
  blocks and quotes; above it is the approved body, below it the delivery notes;
* `主人批准：<决定>（<时间>，<出处>）` and, per re-alignment, `补充批准：<决定>（<时间>，<出处>）` under it;
  the decision is one whole value: 同意 / 批准 / approved;
* the approval record line in the source section names the task, the approval time and `决定：<值>`;
* the acceptance table has the header `| # | 条目 | 组件 | 判法 |` (`| # | item | component | method |`);
  the judge cell starts with `机器：` + case name, `复审：` + review record, or `人：` + reason;
* delivery item 1 lines are `[组件id] 机器：…` / `[组件id] 复审：<出处>` / `[组件id] 人：<理由>`
  (also `机器判：` / `人判：`, `machine:` / `review:` / `human:`).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from .profile import normalize_relative, resolve, split_pointer
from .state import find_times, parse_time

_BACKTICK = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_DELIVERY = re.compile(r"^ {0,3}#{1,6}\s*交付")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")  # ATX: 0-3 leading spaces (CommonMark), r8 item 1
_ITEM = re.compile(r"^\s*(\d+)\s*[.、)）]")
_MARKER = re.compile(r"^\s*(?:\d+\s*[.、)）]|[-*+])\s*")
_LABEL = re.compile(r"^\[([A-Za-z0-9][A-Za-z0-9._-]*)\]")
_MARKDOWN = (".md", ".markdown")
APPROVE = ("同意", "批准", "approved")
REJECT = ("拒绝", "不同意", "不批准", "rejected")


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


_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_THEMATIC_BREAK = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
_LIST_MARKER = re.compile(r"^( {0,3})([-*+]|\d{1,9}[.)])([ \t]+|$)")
_HTML_TYPE1_START = re.compile(r"^ {0,3}<(?:pre|script|style|textarea)(?:[\s>]|$)", re.I)
_HTML_TYPE1_END = re.compile(r"</(?:pre|script|style|textarea)>", re.I)
_HTML_TYPE2_START = re.compile(r"^ {0,3}<!--")
_HTML_TYPE3_START = re.compile(r"^ {0,3}<\?")
_HTML_TYPE4_START = re.compile(r"^ {0,3}<![A-Za-z]")
_HTML_TYPE5_START = re.compile(r"^ {0,3}<!\[CDATA\[")
_HTML_TYPE6_START = re.compile(
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup"
    r"|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset"
    r"|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol"
    r"|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr"
    r"|track|ul)(?:[\s>]|/>|$)", re.I)
_HTML_TYPE7_START = re.compile(
    r"""^ {0,3}(?:<[A-Za-z][A-Za-z0-9-]*(?:\s+[A-Za-z_:][A-Za-z0-9_.:-]*(?:\s*=\s*(?:[^\s"'=<>`]+|'[^']*'|"[^"]*"))?)*\s*/?>|</[A-Za-z][A-Za-z0-9-]*\s*>)[ \t]*$""")


def _html_block_start(line: str, allow_type7: bool) -> Optional[str]:
    """CommonMark §4.6 HTML block opener; returns the end-condition token or None."""
    if _HTML_TYPE1_START.match(line):
        return "type1"
    if _HTML_TYPE2_START.match(line):
        return "-->"
    if _HTML_TYPE3_START.match(line):
        return "?>"
    if _HTML_TYPE4_START.match(line):
        return ">"
    if _HTML_TYPE5_START.match(line):
        return "]]>"
    if _HTML_TYPE6_START.match(line):
        return "blank"
    if allow_type7 and _HTML_TYPE7_START.match(line):
        return "blank"
    return None


def _html_block_ends(kind: str, line: str) -> bool:
    if kind == "type1":
        return bool(_HTML_TYPE1_END.search(line))
    if kind == "blank":
        return not line.strip()
    return kind in line


def _measure_indent(text: str, col: int = 0) -> Tuple[int, int]:
    """Return (indent_columns, index_of_first_non_ws) expanding tabs to 4-column stops (CommonMark §2.2)."""
    start_col = col
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch == " ":
            col += 1
            idx += 1
        elif ch == "\t":
            col += 4 - (col % 4)
            idx += 1
        else:
            break
    return col - start_col, idx


def _consume_cols(text: str, col: int, count: int) -> Tuple[str, int]:
    """Consume `count` leading whitespace columns, splitting a partial tab into spaces (CommonMark §2.2)."""
    idx = 0
    remaining = count
    while idx < len(text) and remaining > 0:
        ch = text[idx]
        if ch == " ":
            col += 1
            remaining -= 1
            idx += 1
        elif ch == "\t":
            tab_w = 4 - (col % 4)
            if tab_w <= remaining:
                col += tab_w
                remaining -= tab_w
                idx += 1
            else:
                col += remaining
                return " " * (tab_w - remaining) + text[idx + 1:], col
        else:
            break
    return text[idx:], col


def _match_quote_marker(text: str, col: int) -> Optional[Tuple[str, int]]:
    """Match CommonMark §5.1 blockquote marker `^ {0,3}> ?` with tab-stop awareness."""
    indent, idx = _measure_indent(text, col)
    if indent > 3 or idx >= len(text) or text[idx] != ">":
        return None
    col += indent + 1
    rest = text[idx + 1:]
    if rest.startswith(" "):
        return rest[1:], col + 1
    if rest.startswith("\t"):
        tab_w = 4 - (col % 4)
        return " " * (tab_w - 1) + rest[1:], col + 1
    return rest, col


def _match_list_marker(
    text: str, col: int, interrupting_para: bool
) -> Optional[Tuple[str, int, int, bool, Tuple[str, str]]]:
    """Match CommonMark §5.2 list item marker; returns (rest, new_col, content_indent, is_empty, kind)."""
    indent, idx = _measure_indent(text, col)
    if indent > 3 or idx >= len(text):
        return None
    if _THEMATIC_BREAK.match(" " * indent + text[idx:]):
        return None
    tail = text[idx:]
    match = _LIST_MARKER.match(tail)
    if not match or match.group(1):
        return None
    marker = match.group(2)
    is_ordered = marker[0].isdigit()
    delim = marker[-1]
    kind = ("ordered", delim) if is_ordered else ("bullet", marker)
    after_marker = tail[len(marker):]
    marker_col = col + indent + len(marker)
    if not after_marker.strip():
        if interrupting_para:
            return None  # empty list item cannot interrupt a paragraph in the same container (CommonMark §5.2)
        return "", marker_col + 1, indent + len(marker) + 1, True, kind
    if interrupting_para and is_ordered and marker[:-1] != "1":
        return None  # only ordered lists starting at 1 can interrupt a paragraph in the same container
    sp_cols, _ = _measure_indent(after_marker, marker_col)
    if sp_cols == 0:
        return None
    if sp_cols >= 5:
        # Indented code block starts inside the list item: only 1 column separates marker from content.
        rest, new_col = _consume_cols(after_marker, marker_col, 1)
        return rest, new_col, indent + len(marker) + 1, False, kind
    rest, new_col = _consume_cols(after_marker, marker_col, sp_cols)
    return rest, new_col, indent + len(marker) + sp_cols, False, kind


def _parse_one_link_ref_def(text: str, pos: int) -> Optional[int]:
    """Parse one CommonMark §4.7 link reference definition starting at `pos`; return end offset or None."""
    n = len(text)
    i = pos
    spaces = 0
    while i < n and text[i] == " " and spaces < 3:
        i += 1
        spaces += 1
    if i >= n or text[i] != "[":
        return None
    i += 1
    label_start = i
    label_chars = 0
    has_non_ws = False
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] != "\n":
            has_non_ws = True
            label_chars += 2
            i += 2
        elif ch == "]":
            break
        elif ch == "[":
            return None
        else:
            if ch not in " \t\n":
                has_non_ws = True
            label_chars += 1
            i += 1
        if label_chars > 999:
            return None
    if i >= n or text[i] != "]" or not has_non_ws or i == label_start:
        return None
    i += 1
    if i >= n or text[i] != ":":
        return None
    i += 1
    # Optional spaces/tabs and at most one newline before destination.
    while i < n and text[i] in " \t":
        i += 1
    if i < n and text[i] == "\n":
        i += 1
        while i < n and text[i] in " \t":
            i += 1
    if i >= n:
        return None
    # Link destination.
    if text[i] == "<":
        i += 1
        while i < n and text[i] != ">":
            ch = text[i]
            if ch in ("\n", "<"):
                return None
            if ch == "\\" and i + 1 < n and text[i + 1] != "\n":
                i += 2
            else:
                i += 1
        if i >= n or text[i] != ">":
            return None
        i += 1
    else:
        dest_start = i
        parens = 0
        while i < n:
            ch = text[i]
            if ord(ch) <= 0x20 or ord(ch) == 0x7F:
                break
            if ch == "\\" and i + 1 < n and ord(text[i + 1]) > 0x20 and ord(text[i + 1]) != 0x7F:
                i += 2
                continue
            if ch == "(":
                parens += 1
                if parens > 32:
                    return None
            elif ch == ")":
                if parens == 0:
                    return None
                parens -= 1
            i += 1
        if i == dest_start or parens != 0:
            return None
    dest_end = i
    # Check if destination ends its line cleanly (for rollback if a next-line title fails).
    j = dest_end
    while j < n and text[j] in " \t":
        j += 1
    dest_eol = (j + 1 if j < n and text[j] == "\n" else j) if (j == n or text[j] == "\n") else None
    # Optional title.
    ws_start = dest_end
    k = dest_end
    saw_nl = False
    while k < n and text[k] in " \t":
        k += 1
    if k < n and text[k] == "\n":
        saw_nl = True
        k += 1
        while k < n and text[k] in " \t":
            k += 1
    if k > ws_start and k < n and text[k] in ('"', "'", "("):
        opener = text[k]
        closer = ")" if opener == "(" else opener
        k += 1
        title_ok = False
        while k < n:
            ch = text[k]
            if ch == "\\" and k + 1 < n and text[k + 1] != "\n":
                k += 2
                continue
            if ch == closer:
                k += 1
                title_ok = True
                break
            if opener == "(" and ch == "(":
                break
            k += 1
        if title_ok:
            while k < n and text[k] in " \t":
                k += 1
            if k == n or text[k] == "\n":
                return k + 1 if k < n else k
        if saw_nl and dest_eol is not None:
            return dest_eol
        return None
    return dest_eol


def _strip_link_ref_defs(para_lines: List[str]) -> List[str]:
    """Strip any leading CommonMark §4.7 link reference definitions from accumulated paragraph lines."""
    if not para_lines:
        return []
    text = "\n".join(para_lines)
    pos = 0
    while pos < len(text):
        end = _parse_one_link_ref_def(text, pos)
        if end is None:
            break
        pos = end
    if pos == 0:
        return para_lines
    if pos >= len(text):
        return []
    return text[pos:].split("\n")


def _can_start_interrupting_block(rest: str, col: int) -> bool:
    """True when `rest` starts a CommonMark block at a parent container (where `last_matched_container`
    is not a paragraph, so any list item marker including empty or non-1 ordered markers interrupts and
    prevents lazy continuation)."""
    indent, idx = _measure_indent(rest, col)
    if indent > 3:
        return False
    norm = " " * indent + rest[idx:]
    if _HEADING.match(norm) or _THEMATIC_BREAK.match(norm):
        return True
    f_open = _FENCE_OPEN.match(norm)
    if f_open and not (f_open.group(1)[0] == "`" and "`" in f_open.group(2)):
        return True
    if _html_block_start(norm, allow_type7=False) is not None:
        return True
    if _match_quote_marker(rest, col) is not None:
        return True
    if _match_list_marker(rest, col, interrupting_para=False) is not None:
        return True
    return False


def _strip_prefix_containers(raw: str, prefix_stack: List[Tuple[str, dict]]) -> Tuple[str, int]:
    """Strip as many matching outer containers from `prefix_stack` as `raw` carries."""
    rest = raw
    col = 0
    for kind, st in prefix_stack:
        if kind == "quote":
            got = _match_quote_marker(rest, col)
            if got is None:
                break
            rest, col = got
        elif kind == "list":
            if not rest.strip():
                if st.get("empty_first"):
                    break
                continue
            indent, _ = _measure_indent(rest, col)
            if indent >= st["indent"]:
                rest, col = _consume_cols(rest, col, st["indent"])
            else:
                break
        else:
            break
    return rest, col


def _starts_lazy_ref_title(
    para_lines: List[str], lines: List[str], line_idx: int, prefix_stack: List[Tuple[str, dict]]
) -> bool:
    """True when `lines[line_idx]` begins a single- or multi-line link reference title that closes
    cleanly on some subsequent non-blank line before any interrupting block."""
    first_rest, _ = _strip_prefix_containers(lines[line_idx], prefix_stack)
    first = first_rest.lstrip(" \t")
    if not first or first[0] not in ('"', "'", "("):
        return False
    acc = list(para_lines)
    for j in range(line_idx, len(lines)):
        rest_j, col_j = _strip_prefix_containers(lines[j], prefix_stack)
        if not rest_j.strip():
            return False
        if j > line_idx and _can_start_interrupting_block(rest_j, col_j):
            return False
        acc.append(rest_j)
        if not _strip_link_ref_defs(acc):
            return True
    return False


def _parse_blocks(lines: List[str]) -> Tuple[List[bool], List[Tuple[int, int, int, str]]]:
    """CommonMark §3.1/§4/§5 container-stack block recognizer.

    Returns `(flags, headings)` where:
    * `flags[i]` is True for ordinary text and False for fenced code blocks, indented code blocks, and
      block quotes (including valid lazy continuation lines only when the open block inside the quote is
      a real paragraph);
    * `headings` lists `(start_idx, end_idx, level, text)` for every ATX and Setext heading outside code
      blocks and quotes.
    """
    flags: List[bool] = []
    headings: List[Tuple[int, int, int, str]] = []
    # Open block stack: each item is (kind, state_dict). stack[0] is always ("doc", {}).
    stack: List[Tuple[str, dict]] = [("doc", {})]

    def in_quote() -> bool:
        return any(kind == "quote" for kind, _ in stack)

    def in_code() -> bool:
        return stack[-1][0] in ("fence", "indented")

    for line_idx, line in enumerate(lines):
        # Phase 1, step 1: match existing open containers / leaf blocks from root downward.
        rest = line
        col = 0
        matched = 1  # stack[0] ("doc") always matches
        all_matched = True
        close_after = False
        while matched < len(stack):
            kind, st = stack[matched]
            if kind == "quote":
                got = _match_quote_marker(rest, col)
                if got is None:
                    all_matched = False
                    break
                rest, col = got
                matched += 1
            elif kind == "list":
                if not rest.strip():
                    if st["empty_first"]:
                        all_matched = False
                        break
                    matched += 1
                else:
                    indent, _ = _measure_indent(rest, col)
                    if indent >= st["indent"]:
                        rest, col = _consume_cols(rest, col, st["indent"])
                        st["empty_first"] = False
                        matched += 1
                    else:
                        all_matched = False
                        break
            elif kind == "fence":
                indent, idx = _measure_indent(rest, col)
                norm = " " * indent + rest[idx:]
                closing = indent <= 3 and _FENCE_CLOSE.match(norm)
                if closing and closing.group(1)[0] == st["char"] and len(closing.group(1)) >= st["len"]:
                    close_after = True
                matched += 1
                break
            elif kind == "html":
                if st["kind"] == "blank" and not rest.strip():
                    all_matched = False
                    break
                if st["kind"] != "blank" and _html_block_ends(st["kind"], rest):
                    close_after = True
                matched += 1
                break
            elif kind == "indented":
                if not rest.strip():
                    matched += 1
                    break
                indent, _ = _measure_indent(rest, col)
                if indent >= 4:
                    rest, col = _consume_cols(rest, col, 4)
                    matched += 1
                    break
                all_matched = False
                break
            elif kind == "para":
                if not rest.strip():
                    all_matched = False
                    break
                matched += 1
                break
            else:
                break

        # If a fence, html block, or indented code block matched all the way down, this line belongs to it.
        if all_matched and stack[-1][0] in ("fence", "html", "indented"):
            is_blank_top = not line.strip() and not in_quote() and stack[-1][0] == "indented"
            flags.append(True if is_blank_top else (not in_quote() and not in_code()))
            if close_after:
                stack.pop()
            continue

        # Check CommonMark §5.1 lazy continuation when an open paragraph sits at the tip of unmatched containers.
        if not all_matched and stack[-1][0] == "para" and rest.strip():
            para_lines = stack[-1][1]["lines"]
            rem_before = _strip_link_ref_defs(para_lines)
            # Either there is real open paragraph text, or this line begins/completes a link ref title.
            lazy_ref_title = (
                not rem_before
                and not _can_start_interrupting_block(rest, col)
                and (not _strip_link_ref_defs(para_lines + [rest])
                     or _starts_lazy_ref_title(para_lines, lines, line_idx, stack[1:matched]))
            )
            if (rem_before or lazy_ref_title) and not _can_start_interrupting_block(rest, col):
                para_lines.append(rest)
                stack[-1][1]["indices"].append(line_idx)
                flags.append(not in_quote())
                continue

        # Close all unmatched open blocks (and any open paragraph if a blank line arrived).
        if not all_matched:
            del stack[matched:]

        # Blank line after closing unmatched blocks: nothing new opens.
        if not rest.strip():
            if stack[-1][0] == "para":
                stack.pop()
            flags.append(not in_quote())
            continue

        # Check Setext heading underline on an existing open paragraph (only when real paragraph text exists).
        if stack[-1][0] == "para":
            para_lines = stack[-1][1]["lines"]
            para_indices = stack[-1][1]["indices"]
            rem_para = _strip_link_ref_defs(para_lines)
            indent, idx = _measure_indent(rest, col)
            norm_under = " " * indent + rest[idx:]
            if rem_para and indent <= 3 and _SETEXT_UNDERLINE.match(norm_under):
                if not in_quote():
                    consumed = len(para_lines) - len(rem_para)
                    start_idx = para_indices[consumed]
                    level = 1 if norm_under.lstrip(" ").startswith("=") else 2
                    text = " ".join(part.strip() for part in rem_para)
                    headings.append((start_idx, line_idx, level, text))
                flags.append(not in_quote())
                stack.pop()
                continue

        # Phase 1, step 2: open any new containers and leaf blocks on `rest`.
        while True:
            has_para = stack[-1][0] == "para"
            has_real_para = has_para and bool(_strip_link_ref_defs(stack[-1][1]["lines"]))
            indent, idx = _measure_indent(rest, col)
            norm = " " * indent + rest[idx:]
            # 1. Blockquote container
            q = _match_quote_marker(rest, col)
            if q is not None:
                if has_para:
                    stack.pop()
                stack.append(("quote", {}))
                rest, col = q
                if not rest.strip():
                    break
                continue
            # 2. Indented code block (cannot interrupt an open paragraph with real text)
            if indent >= 4 and not has_real_para:
                if has_para:
                    stack.pop()
                stack.append(("indented", {}))
                break
            # 3. Fenced code block
            f_open = indent <= 3 and _FENCE_OPEN.match(norm)
            if f_open and not (f_open.group(1)[0] == "`" and "`" in f_open.group(2)):
                if has_para:
                    stack.pop()
                stack.append(("fence", {"char": f_open.group(1)[0], "len": len(f_open.group(1)), "indent": indent}))
                break
            # 4. ATX heading (closes immediately)
            if indent <= 3 and _HEADING.match(norm):
                if has_para:
                    stack.pop()
                if not in_quote():
                    marks = norm.lstrip(" ")
                    level = len(marks) - len(marks.lstrip("#"))
                    headings.append((line_idx, line_idx, level, _heading_text(norm)))
                break
            # 5. Thematic break (closes immediately)
            if indent <= 3 and _THEMATIC_BREAK.match(norm):
                if has_para:
                    stack.pop()
                break
            # 6. HTML block (Types 1-6 interrupt paragraph; Type 7 only when no real paragraph is open)
            html_kind = _html_block_start(norm, allow_type7=not has_real_para) if indent <= 3 else None
            if html_kind is not None:
                if has_para:
                    stack.pop()
                if not _html_block_ends(html_kind, norm):
                    stack.append(("html", {"kind": html_kind}))
                break
            # 7. List item container
            lst = _match_list_marker(rest, col, interrupting_para=has_real_para)
            if lst is not None:
                if has_para:
                    stack.pop()
                rest, col, content_indent, is_empty, lkind = lst
                stack.append(("list", {"indent": content_indent, "empty_first": is_empty, "kind": lkind}))
                if not rest.strip():
                    break
                continue
            # 8. Paragraph (or continuation of existing paragraph / multi-line link ref def)
            if has_para:
                stack[-1][1]["lines"].append(rest)
                stack[-1][1]["indices"].append(line_idx)
            else:
                stack.append(("para", {"lines": [rest], "indices": [line_idx]}))
            break

        flags.append(not in_quote() and not in_code())

    return flags, headings


def block_flags(lines: List[str]) -> List[bool]:
    """One Markdown block recognizer (r7 ruling 4), following CommonMark §3.1/§4/§5 container structure:
    True for a line that is ordinary text, False for a line in a fenced code block (fences included), an
    indented code block, or a block quote (CommonMark lazy continuation lines included only when the open
    block inside the quote is a paragraph, not after a quoted heading, blank line, empty list item, thematic
    break, HTML block, link reference definition, or code block). List-item continuation lines indented by
    4 spaces are not code."""
    return _parse_blocks(lines)[0]


def heading_blocks(lines: List[str]) -> List[Tuple[int, int, int, str]]:
    """(start_idx, end_idx, level, text) of all ATX and Setext headings outside code blocks and quotes."""
    return _parse_blocks(lines)[1]


def plain_text(text: str) -> str:
    """`text` with code-block and quote lines blanked, so fields are read from real text only."""
    lines = text.splitlines()
    return "\n".join(line if plain else "" for line, plain in zip(lines, block_flags(lines)))


def _headings(lines: List[str]) -> List[Tuple[int, int, str]]:
    """(index, level, text) of ATX headings outside code blocks and quotes."""
    found = []
    for index, (line, plain) in enumerate(zip(lines, block_flags(lines))):
        if plain and _HEADING.match(line):
            marks = line.lstrip(" ")
            found.append((index, len(marks) - len(marks.lstrip("#")), _heading_text(line)))
    return found


def _section_body(lines: List[str], headings, index: int, level: int) -> str:
    end = next((i for i, lvl, _ in headings if i > index and lvl <= level), len(lines))
    return "\n".join(lines[index + 1:end])


def section_text(content: str, path_part: str, anchor: str) -> Optional[str]:
    """Body of the Markdown section whose heading equals `anchor` exactly (to the next heading of the same
    or a higher level; headings in code blocks and quotes do not count); for other files the lines
    containing it. None when the section is not there."""
    lines = content.splitlines()
    if not anchor:
        return content
    if path_part.lower().endswith(_MARKDOWN):
        headings = _headings(lines)
        for index, level, text in headings:
            if _same_anchor(text, anchor):
                return _section_body(lines, headings, index, level)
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


def plain_lines(content: str) -> Iterator[Tuple[int, str, bool]]:
    """(index, line, plain) with `plain` from the one block recognizer (`block_flags`)."""
    lines = content.splitlines()
    for index, (line, plain) in enumerate(zip(lines, block_flags(lines))):
        yield index, line, plain


def separator_index(content: str) -> Optional[int]:
    """Line index of the approval separator (r6 ruling 1), None when there is none."""
    for index, line, plain in plain_lines(content):
        stripped = line.strip()
        if plain and stripped.startswith("─") and "批准线" in stripped:
            return index
    return None


def approved_part(content: str) -> str:
    """The approved body: everything above the separator (without one, above the first delivery heading)."""
    lines = content.splitlines()
    cut = separator_index(content)
    if cut is None:
        cut = next((i for i, line, plain in plain_lines(content) if plain and _DELIVERY.match(line)), len(lines))
    return "\n".join(lines[:cut])


def decision_value(value: str) -> Optional[str]:
    """"approve" / "reject" for an exact decision value (r6 ruling 2), else None (not a decision)."""
    text = value.strip()
    if text in APPROVE[:2] or text.lower() == APPROVE[2]:
        return "approve"
    if text in REJECT[:3] or text.lower() == REJECT[3]:
        return "reject"
    return None


_APPROVAL_KIND = re.compile(r"^(主人批准|补充批准)[:：]")


def _outer_group(text: str) -> Optional[Tuple[str, str]]:
    """(before, inside) for `before（inside）` where the outermost parentheses close at the very end."""
    start = next((i for i, ch in enumerate(text) if ch in "（("), None)
    if start is None or not text.endswith(("）", ")")):
        return None
    depth = 0
    for index in range(start, len(text)):
        if text[index] in "（(":
            depth += 1
        elif text[index] in "）)":
            depth -= 1
            if depth == 0 and index != len(text) - 1:
                return None  # the outer group closed early: not one `（…）` at the end
            if depth < 0:
                return None
    return (text[:start], text[start + 1:-1]) if depth == 0 else None


def _last_top_level_comma(text: str) -> int:
    """Index of the last `，` or `,` outside any nested parentheses (r8 item 2); -1 when there is none."""
    depth, found = 0, -1
    for index, ch in enumerate(text):
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth -= 1
        elif ch in "，," and depth == 0:
            found = index
    return found


def _approval_entry(line: str) -> dict:
    """`主人批准：<决定>（<时间>，<出处>）`, split by structure (r7 ruling 6): the outermost parentheses, and
    the last `，` or `,` at nesting depth 0 between time and source, so the source may carry parentheses and
    commas inside them (r8 item 2)."""
    stripped = line.strip()
    kind = _APPROVAL_KIND.match(stripped)
    entry = {"line": stripped, "kind": stripped[:4], "decision": None, "time": None, "source": "", "problem": None}
    group = _outer_group(stripped[kind.end():]) if kind else None
    split = _last_top_level_comma(group[1]) if group else -1
    if group is None or split < 0:
        entry["problem"] = "格式不符（应为 `" + stripped[:4] + "：<决定>（<时间>，<出处>）`）"
        return entry
    decision, when, source = group[0].strip(), group[1][:split].strip(), group[1][split + 1:].strip()
    entry.update({"decision": decision_value(decision), "time": parse_time(when), "source": source.strip("`").strip()})
    if entry["decision"] is None:
        entry["problem"] = f"决定“{decision}”不是 同意、批准 或 approved"
    elif entry["decision"] == "reject":
        entry["problem"] = f"决定是“{decision}”（拒绝）"
    elif entry["time"] is None:
        entry["problem"] = f"批准时间“{when}”解析不了（ISO 8601，带时区）"
    elif not entry["source"]:
        entry["problem"] = "没写出处"
    return entry


def approvals(content: str) -> dict:
    """The approval lines above the separator: {first, supplements, problems} (r6 rulings 2-3)."""
    cut = separator_index(content)
    first = None
    supplements: List[dict] = []
    problems: List[str] = []
    if cut is None:
        problems.append("对齐单没有批准线（独占一行、以 ─ 开头、含“批准线”，不在代码块或引用里）")
    for index, line, plain in plain_lines(content):
        if cut is not None and index >= cut:
            break
        stripped = line.strip()
        if not plain or not stripped.startswith(("主人批准", "补充批准")):
            continue
        entry = _approval_entry(stripped)
        if entry["kind"] == "主人批准":
            if first is not None:
                problems.append("对齐单里有不止一行 `主人批准：`（第二次以后的批准，即补充批准请写 `补充批准：`）")
            first = first or entry
        elif first is None:
            problems.append("`补充批准：` 行写在 `主人批准：` 行之前")
            supplements.append(entry)
        else:
            supplements.append(entry)
    return {"first": first, "supplements": supplements, "problems": problems}


def line_sha256(line: str) -> str:
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()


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


def item_one(lines: List[str]) -> List[str]:
    """Lines of item 1 in a delivery note's own lines (code blocks and quotes skipped)."""
    item: List[str] = []
    inside = False
    for line, plain in zip(lines, block_flags(lines)):
        if not plain:
            continue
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


def delivery_section(root: Path, pointer: str, task_id: str) -> Tuple[Optional[List[str]], Optional[str]]:
    """(item-1 lines, problem) of the delivery note a deliver event points to (r7 ruling 10).

    The anchor must equal exactly one heading, and that heading must name the task (`# 交付：<任务号>`).
    The deliver event's bindings and `status` both read through here.
    """
    path_part, anchor = split_pointer((pointer or "").strip().strip("`"))
    content = read_pointer(root, pointer or "")
    if content is None:
        return None, f"交付指针回读不到：{pointer}"
    if not anchor:
        return None, f"交付指针没写小节：{pointer}（写成 `文件#交付：{task_id}`）"
    lines = content.splitlines()
    headings = _headings(lines)
    found = [(i, level, text) for i, level, text in headings if _same_anchor(text, anchor)]
    if len(found) != 1:
        return None, (f"交付指针 {pointer} 的小节{'找不到' if not found else '不止一个'}（锚点要和一个标题一字不差）")
    index, level, text = found[0]
    if not re.search(r"(?<![\w.-])" + re.escape(task_id) + r"(?![\w.-])", text):
        return None, f"交付指针 {pointer} 指向的小节标题里没有任务号 {task_id}"
    cut = separator_index(content)
    if cut is not None and index < cut:  # r8 item 4: delivery notes are appended below the approval line
        return None, f"交付指针 {pointer} 指向批准线以上的小节：交付说明要写在批准线以下"
    return item_one(_section_body(lines, headings, index, level).splitlines()), None


def item_is_empty(lines: List[str]) -> bool:
    """Item 1 with nothing after its marker and heading words."""
    text = " ".join(_MARKER.sub("", line).replace("每条验收", "").strip(" ：:") for line in lines)
    return not text.strip()


# ---------------------------------------------------------------- acceptance table (appendix B)

HEADER_CELLS = (("#",), ("条目", "item"), ("组件", "component"), ("判法", "method"))
_TABLE_PREFIX = re.compile(r"^\s*(?:[-*+]\s*)?(?:(?:验收表|acceptance(?: table)?)\s*[:：]\s*)?", re.I)
_DELIMITER = re.compile(r"^:?-{1,}:?$")
_JUDGE = (("machine", re.compile(r"^(?:机器判|机器|machine)[ \t]*[:：][ \t]*(.*)$", re.I)),
          ("review", re.compile(r"^(?:复审判|复审|review)[ \t]*[:：][ \t]*(.*)$", re.I)),
          ("human", re.compile(r"^(?:人判|人|human)[ \t]*[:：][ \t]*(.*)$", re.I)))


def _cells(text: str) -> List[str]:
    """Cells of a table row; `\\|` is not a separator and becomes `|` in the cell (r7 ruling 7)."""
    body = text.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", body)]


def _header_cell(cell: str, names: Tuple[str, ...]) -> bool:
    folded = cell.lower()
    return any(folded == name or folded.startswith(name + "（") or folded.startswith(name + "(") for name in names)


def is_header(cells: List[str]) -> bool:
    return len(cells) == 4 and all(_header_cell(cell, names) for cell, names in zip(cells, HEADER_CELLS))


def judge_cell(text: str) -> dict:
    """{kind (machine/review/human/None), names, source, reason} from the start of a judge text."""
    text = text.strip()
    for kind, pattern in _JUDGE:
        match = pattern.match(text)
        if match:
            rest = match.group(1).strip()
            return {"kind": kind, "names": [m.group(1).strip() for m in _BACKTICK.finditer(rest)],
                    "source": rest.strip("`").strip() if kind == "review" else "", "reason": rest}
    return {"kind": None, "names": [], "source": "", "reason": ""}


_TABLE_POINTER = re.compile(r"^\s*(?:[-*+]\s*)?(?:验收表|acceptance(?: table)?)\s*[:：]\s*(?:见|see)\s*`([^`]+)`\s*$",
                            re.I)


def acceptance_pointers(content: str) -> List[str]:
    """`- 验收表：见 `文件#小节`` lines above the separator: the table lives in a brief (appendix B)."""
    return [match.group(1).strip() for _, line, plain in plain_lines(approved_part(content))
            if plain and (match := _TABLE_POINTER.match(line))]


def _parse_tables(text: str, components: List[str], rows: List[dict], problems: List[str]) -> Tuple[int, int]:
    """Strict tables in `text` (r6 ruling 4): appends rows and problems, returns (tables, loose table lines)."""
    in_table = False
    tables = loose = 0
    for _, line, plain in plain_lines(text):
        if not plain:
            in_table = False
            continue
        prefix = _TABLE_PREFIX.match(line)
        rest = line[prefix.end():] if prefix else line
        if not rest.startswith("|"):
            in_table = False
            continue
        cells = _cells(rest)
        if is_header(cells):
            in_table, tables = True, tables + 1
            continue
        if not in_table:
            loose += 1
            continue
        if all(_DELIMITER.match(cell) for cell in cells if cell) and any(cells):
            continue
        if len(cells) != 4:
            problems.append(f"验收表有一行不是 4 列：{line.strip()}")
            continue
        cell = cells[3].strip()
        # A bare `复审` is the appendix B wording: the review has not happened yet at alignment time, its
        # record is named in delivery item 1 (root ruling on r6 §7.1).
        parsed = {"kind": "review", "names": [], "source": "", "reason": ""} if cell.lower() in ("复审", "review") \
            else judge_cell(cell)
        owner = cells[2] if cells[2] in components else None
        if parsed["kind"] is None or (parsed["kind"] == "human" and not parsed["reason"]):
            problems.append(f"验收表判法格式不符：{cell or '（空）'}（只认 `机器：用例名`、`复审`、`人：理由`）")
            continue
        rows.append(dict(parsed, component=owner, cell=cell))
    return tables, loose


def acceptance_table(content: str, components: List[str], root: Optional[Path] = None) -> dict:
    """The acceptance table above the separator, or in the section it points to (r6 ruling 4): {rows, problems}.

    Rows: {component (None = not a registered one), kind, names, source, reason, cell}. Only a header whose
    cells are #, 条目, 组件, 判法 (or #, item, component, method) starts a table; nothing else is a header. A
    `- 验收表：见 `文件#小节`` line makes that section part of the table text, parsed by the same rules.
    """
    rows: List[dict] = []
    problems: List[str] = []
    tables, loose = _parse_tables(approved_part(content), components, rows, problems)
    for pointer in acceptance_pointers(content):
        section = pointer_section(root, pointer) if root is not None else None
        if section is None:
            problems.append(f"验收表指针回读不到：{pointer}")
            continue
        found, stray = _parse_tables(section, components, rows, problems)
        tables, loose = tables + found, loose + stray
    if not tables:
        problems.append("验收表格式不符：没有 `| # | 条目 | 组件 | 判法 |` 表头" if loose else "对齐单没有验收表")
    return {"rows": rows, "problems": problems}


def approved_digest(root: Path, content: str) -> str:
    """sha256 of what the owner approved: the body above the separator plus every acceptance-table section it
    points to (root ruling on r6 §7.2); without pointers it is the body's hash alone."""
    material = approved_part(content)
    for pointer in acceptance_pointers(content):
        section = pointer_section(root, pointer)
        material += "\n\0" + pointer + "\n" + (section.strip() if section is not None else "\0missing")
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def judge_lines(lines: List[str], components: List[str]) -> List[dict]:
    """Delivery item-1 entries (r6 ruling 5): {component, label, kind, names, source, reason, line}.

    Single-component tasks may omit the label. The item heading words (`每条验收：`) are not entries.
    """
    entries = []
    for raw in lines:
        text = _MARKER.sub("", raw, count=1).strip()
        text = re.sub(r"^每条验收\s*[:：]\s*", "", text)
        if not text:
            continue
        label_match = _LABEL.match(text)
        label = label_match.group(1) if label_match else None
        rest = text[label_match.end():].strip() if label_match else text
        component = label if label else (components[0] if len(components) == 1 else None)
        entries.append(dict(judge_cell(rest), component=component, label=label, line=text))
    return entries


def source_readable(root: Path, source: str) -> bool:
    """A source is re-readable when it is a file pointer that exists (section too, if given)."""
    source = source.strip().strip("`")
    return bool(source) and pointer_exists(root, source)


def pointer_digest(root: Path, pointer: str) -> Optional[str]:
    """sha256 a `file#section` pointer is bound to (r6 ruling 6): the section's own text when an anchor is
    given (to the next heading of the same or a higher level), the whole file's bytes otherwise."""
    pointer = (pointer or "").strip().strip("`")
    path_part, anchor = split_pointer(pointer)
    if not path_part:
        return None
    path = resolve(root, path_part)
    if not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if not anchor:
        return hashlib.sha256(data).hexdigest()
    section = section_text(data.decode("utf-8", "replace"), path_part, anchor)
    # Blank lines at the edges are layout (appending the next section adds one), not content.
    return hashlib.sha256(section.strip().encode("utf-8")).hexdigest() if section is not None else None


_DECISION_FIELD = re.compile(r"(?:决定|decision)[ \t]*[:：][ \t]*([^，,；;。（）()\n]*)", re.I)


def approval_record(root: Path, source: str, task_id: str, when) -> Tuple[Optional[str], Optional[str]]:
    """(record line, problem): in the source section's real text (not code or quotes), exactly one line names
    the task and the approval time (to the minute), with exactly one `决定：<值>` field whose value approves
    (r6 ruling 2, r7 ruling 5). That line is what gets bound."""
    source = source.strip().strip("`")
    section = pointer_section(root, source) if source else None  # one read for "exists" and the text (r8 item 6)
    if section is None:
        return None, f"批准出处回读不到：{source or '（空）'}"
    if when is None:
        return None, f"批准出处 {source} 里没有任务号和批准时间"
    text = plain_text(section)
    token = re.compile(r"(?<![\w.-])" + re.escape(task_id) + r"(?![\w.-])")
    minute = when.replace(second=0, microsecond=0)
    lines = [line.strip() for line in text.splitlines() if token.search(line)
             and any(t.replace(second=0, microsecond=0) == minute for t in find_times(line))]
    if not lines:
        return None, f"批准出处 {source} 里没有一行同时写着任务号 {task_id} 和批准时间 {when:%Y-%m-%dT%H:%MZ}"
    if len(lines) > 1:
        return None, f"批准出处 {source} 里匹配到多行同一任务、同一时间的批准记录（要恰好一行），待核"
    line = lines[0]
    fields = list(_DECISION_FIELD.finditer(line))
    if not fields:
        return line, f"批准出处 {source} 那一行没写 `决定：<同意/批准/approved>`"
    if len(fields) > 1:
        return line, f"批准出处 {source} 那一行有多个决定字段（只能有一个 `决定：` 或 `decision:`），待核"
    verdict = decision_value(fields[0].group(1))
    if verdict != "approve":
        return line, f"批准出处 {source} 那一行的决定是“{fields[0].group(1).strip()}”，不是 同意、批准 或 approved"
    return line, None


def same_pointer(a: str, b: str) -> bool:
    path_a, anchor_a = split_pointer(a.strip().strip("`"))
    path_b, anchor_b = split_pointer(b.strip().strip("`"))
    return normalize_relative(path_a) == normalize_relative(path_b) and _same_anchor(anchor_a, anchor_b)

