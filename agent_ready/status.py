"""Seven-question states from machine evidence (SPEC §2.3), tiers for pilot data only (§2.4),
and the next shortfalls (§7.3)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from . import entropy as entropy_mod
from . import gitio
from . import authority as authority_mod
from .claims import unsourced_claims
from .docs import (acceptance_table, approval_record, approvals, approved_digest, cites_any, delivery_section,
                   item_is_empty, judge_lines, line_sha256, pointer_digest, pointer_exists, pointer_section,
                   read_pointer, same_pointer, source_readable)
from .ledger import (_component_values, apply_corrections, downgrades, evidence_checker, fold, ledger_issues,
                     ledger_path, read_events, recent_tasks)
from .profile import DEFAULT_TIER, Profile, normalize_relative, resolve, split_pointer
from .state import (atomic_write, format_time, json_text, new_id, parse_time, read_json, repo_state_dir, state_subdir,
                    utc_now)
from .verify import (code_snapshot, current_receipt, defect_digest, injection_summary, judge_configured, load_receipts,
                     inputs_hint, machine_defects, manual_not_applicable, receipt_intact, inject_evidence_problems)

LEVELS = ("无", "有", "在用", "被证实")
NONE, HAS, IN_USE, PROVEN = range(4)
QUESTIONS = ("Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7")
BLOCKING_DELIVERIES = 5
QUIZ_VERSION = 1
QUIZ_REV = 2  # B2: per-answer excerpt, judged_against and judge_source
QUIZ_JUDGED = ("independent", "must_read_fallback")
SOURCE_EXTENSIONS = {
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".kts", ".swift",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".m", ".mm", ".cs", ".rb", ".php", ".scala", ".sh",
    ".bash", ".zsh", ".lua", ".pl", ".r", ".dart", ".ex", ".exs", ".erl", ".hs", ".ml", ".clj", ".vue",
    ".svelte", ".sql", ".s", ".asm", ".zig", ".nim", ".v", ".vhd", ".sv",
}
_CONTRACT = re.compile(r"contract", re.I)
_TIER_CASE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*):(?!:)(.+)$")


def same_candidate(receipt: dict, other: dict) -> bool:
    """Two receipts of one component prove the same candidate: same commit, and the same snapshot when both bind
    one of the same kind (receipts bound to `judge.inputs` have no comparable snapshot; each is checked on its own)."""
    if receipt.get("commit") != other.get("commit"):
        return False
    scopes = (receipt.get("snapshot_scope"), other.get("snapshot_scope"))
    if scopes == ("components", "components"):
        return receipt.get("scoped_snapshot") == other.get("scoped_snapshot")
    if scopes == (None, None):
        return receipt.get("snapshot") == other.get("snapshot")
    return True


def split_tier_case(name: str, tiers: List[str]):
    """(tier, case) of a machine-judged case name: `<tier>:<case>` when `<tier>` is a registered non-default tier
    followed by a single colon, else (default, the whole name) (SPEC §2.3, F4)."""
    match = _TIER_CASE.match(name)
    if match and match.group(1) != DEFAULT_TIER and match.group(1) in tiers:
        return match.group(1), match.group(2)
    return DEFAULT_TIER, name
_RELEASE_PREFIXES = ("CHANGELOG", "RELEASES", "HISTORY", "NEWS")
_EXCERPT_WORD = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")
BUDGET_KEYS = ("must_read_bytes", "untracked_max", "worktrees_max")


def token_in(token: str, text: str) -> bool:
    """`token` appears with no word character, dot or dash right next to it (N11)."""
    return re.search(r"(?<![\w.-])" + re.escape(token) + r"(?![\w.-])", text) is not None


SHORTFALL_TEXT = {
    "Q1": ("把硬约束、决定和理由写进 knowledge 指向的文件；对齐单批准线以上用 `文件#小节` 引用",
           "替换散落在聊天和旧文档里的同一条约束", "status 的 Q1 到“在用”", "可避免接触（answer-was-available）"),
    "Q2": ("按 align 技能写两层对齐单，批准行写时间和可回读的文件出处", "替换口头对齐",
           "status 的 Q2 到“在用”", "alignment-gap 和可避免接触"),
    "Q3": ("给产品组件配能输出通过名单和收集数的 judge.cmd，交付说明第 1 项写用例名，跑 verify",
           "替换只做构建、lint 或哈希的“验收”", "verify 收据有效，Q3 到“在用”", "交付后返工"),
    "Q4": ("每条缺陷补一条回归用例并入账（record defect），verify 之后做 verify --inject",
           "替换只靠人记得的教训", "Q4 到“在用”（v2.0 最高到“在用”；注入只报告、不计档）", "交付后返工"),
    "Q5": ("把必读文件压进体积预算，让新会话跑冷启动测验", "删掉过时的必读内容",
           "测验通过、必读体积在预算内", "主人用时"),
    "Q6": ("装好 authority.gates 登记的钩子，给不可逆组件配边界规则或闸门，costly/irreversible 任务由复审员补 audit",
           "替换只在配置里写着、没装的钩子，或合并互相矛盾的授权规则",
           "Q6 闸门已装、越权核对齐全且越权为 0", "越权"),
    "Q7": ("设预算、跑 entropy，按超预算清单回收（先隔离再删）", "删掉超期的临时目录和已合并分支",
           "entropy 不再报超预算", "熵增量"),
}
FIXED_ORDER = ("Q3", "Q5", "Q4", "Q2", "Q1", "Q7")


class Question:
    def __init__(self) -> None:
        self.level = NONE
        self.notes: List[str] = []

    def as_dict(self) -> dict:
        return {"level": LEVELS[self.level], "notes": self.notes}


def referenced_docs(root: Path, events: List[dict]) -> List[Path]:
    """Alignment records, delivery notes and realign approvals the ledger points to (part of the snapshot)."""
    effective, _ = apply_corrections(events)
    paths = []
    for event in effective:
        for key in ("alignment_ref", "delivery_note_ref", "approval_ref"):
            value = event.get(key)
            if isinstance(value, str) and value and value != "inline":
                path_part = split_pointer(value)[0]
                if path_part:
                    paths.append(resolve(root, path_part).resolve())
    return sorted(set(paths), key=str)


def named(root: Path, paths: List[Path], prefix: str) -> List[tuple]:
    """(name, path) pairs: repo-relative inside the checkout, `prefix:<basename>` outside (N19)."""
    return [(gitio.evidence_name(root, path, f"{prefix}:{path.name}"), path) for path in paths]


def open_tasks(events: List[dict], evidence_check=None) -> bytes:
    """Started, not yet delivered tasks and their state: what the cold-start quiz's question 4 is about."""
    tasks, _ = fold(events, evidence_check)
    rows = sorted((t.id, t.state()) for t in tasks.values() if t.start is not None and not t.deliveries)
    return json.dumps(rows, ensure_ascii=False).encode("utf-8")


def snapshot(root: Path, profile: Profile, events: List[dict], evidence_check=None) -> str:
    """HEAD, index, tracked edits, the profile, the referenced alignment/delivery documents and the open
    tasks in the ledger (P1-5): a quiz bound to it goes stale when the to-do changes."""
    return gitio.fingerprint(root, named(root, [profile.path], "profile") + named(root, referenced_docs(root, events), "doc"),
                             values=[("open-tasks", open_tasks(events, evidence_check or evidence_checker(root)))])


REPAIR_COST = {"Q7": 1, "Q5": 2, "Q1": 3, "Q2": 4, "Q6": 5, "Q4": 6, "Q3": 7}


class Evaluation:
    def __init__(self, root: Path, profile: Profile, quiz_path: Optional[Path] = None):
        self.root = root
        self.profile = profile
        self.head = gitio.head(root)
        self.raw_events = read_events(ledger_path(root, create=False))
        self.evidence_check = evidence_checker(root)
        self.authority_check = authority_mod.checker(root)
        # The one effective ledger: corrections whose evidence no longer holds do not apply (r5 ruling 3).
        self.events = self.raw_events
        self.tasks, _ = fold(self.events, self.evidence_check)
        self.receipt_problems: List[str] = []
        self.receipts = load_receipts(root, self.receipt_problems)
        self.injection: Dict[str, dict] = {}
        self.code_snapshot = code_snapshot(root, profile)
        self.snapshot = snapshot(root, profile, self.events, self.evidence_check)
        self.entropy_now = entropy_mod.measure(root, profile)
        self.entropy_ran = entropy_mod.latest(root)
        self.quiz_path = quiz_path or (repo_state_dir(root, create=False) / "quiz.json")
        self.quiz = read_json(self.quiz_path) if self.quiz_path.is_file() else None
        self._quiz_result = None
        self._latest_tags: Optional[List[str]] = None
        self._quiz_sources: Optional[Dict[str, dict]] = None
        self.quiz_summary: dict = {"present": False}
        self.used_receipts: List[str] = []
        self._tier_cache: Dict[tuple, tuple] = {}
        self.human_judgments: dict = {}
        self.issues = ledger_issues(self.raw_events, profile, root)
        self.implicated = set()
        self.implicate_all = False
        for issue in self.issues:
            if issue["components"] is None:
                self.implicate_all = True
            else:
                self.implicated.update(issue["components"])

    # ------------------------------------------------------------ helpers
    def pending_since(self, cid: str, defect: Optional[str]) -> Optional[str]:
        """Earliest pending receipt for (component, defect), until a valid `ran` / `blocked` clears it (N9).

        `defect` None tracks the verify (Q3) line; a defect id tracks that defect's injections. Changing
        the pending reason, or another defect being blocked, does not restart the count.
        """
        since = None
        by_id = {r.get("id"): r for r in self.receipts}
        digest = None
        if defect is not None:
            current = next((d for d in machine_defects(self.events, cid, self.evidence_check) if d["id"] == defect), None)
            digest = defect_digest(current) if current else None
        for receipt in self.receipts:
            if receipt.get("component") != cid:
                continue
            if defect is None:
                if receipt.get("kind") != "verify":
                    continue
                if receipt.get("outcome") == "pending" or receipt.get("pending"):
                    since = since or receipt.get("created_at")
                elif receipt_intact(self.root, receipt):  # only a complete receipt whose evidence still holds
                    since = None
            else:
                if receipt.get("kind") != "inject" or receipt.get("defect") != defect:
                    continue
                if receipt.get("outcome") == "pending" or receipt.get("pending"):
                    since = since or receipt.get("created_at")
                elif receipt.get("outcome") == "blocked" and receipt.get("defect_sha256") == digest and current \
                        and not inject_evidence_problems(receipt, by_id, self.root, current):  # r6 ruling 12, r13
                    since = None
        return since

    def deliveries_since(self, cid: str, since: Optional[str]) -> int:
        start = parse_time(since) if since else None
        if start is None:
            return 0
        return sum(1 for t in self.tasks.values() if cid in t.touched_components
                   and t.first_delivered_at and t.first_delivered_at >= start)

    def add_pending(self, cid: str, q: str, item: dict, pending: List[dict], receipt_id: Optional[str],
                    defect: Optional[str] = None) -> None:
        since = self.pending_since(cid, defect)
        count = self.deliveries_since(cid, since)
        pending.append({"q": q, "reason": item.get("reason"), "how": item.get("how"), "since": since,
                        "deliveries_since": count, "blocking": count >= BLOCKING_DELIVERIES,
                        "receipt": receipt_id})

    # ------------------------------------------------------------ questions
    def q1(self, cid: str, q: Question, findings: List[dict]) -> None:
        knowledge = list((self.profile.data.get("knowledge") or {}).values())
        if not knowledge:
            q.notes.append("profile.knowledge 为空")
            return
        missing = [p for p in knowledge if not pointer_exists(self.root, p)]
        if missing:
            findings.append({"q": "Q1", "blacklist": False, "text": f"knowledge 指向的文件不存在：{', '.join(missing)}"})
            return
        q.level = HAS
        recent = recent_tasks(self.tasks, cid, "aligned")
        if not recent:
            q.notes.append("最近非 inline 任务 0 件，最高到“有”")
            return
        ok = True
        for task in recent:
            content = read_pointer(self.root, task.alignment_ref or "")
            if content is None:
                q.notes.append(f"任务 {task.id} 的对齐单找不到：{task.alignment_ref}")
                ok = False
                continue
            cited, broken = cites_any(content, self.root, knowledge)
            if broken:
                q.notes.append(f"任务 {task.id} 的引用找不到确切小节：{', '.join(broken)}")
                ok = False
            elif not cited:
                q.notes.append(f"任务 {task.id} 的对齐单在批准线以上没有用 `文件#小节` 引用现行约束"
                               f"（算项目知识出处的：profile.knowledge 登记的文件 {self.knowledge_files()}，"
                               "用反引号或链接写成 `文件#小节`，小节标题一字不差）")
                ok = False
        if ok:
            q.level = IN_USE

    def knowledge_files(self) -> str:
        files = []
        for pointer in (self.profile.data.get("knowledge") or {}).values():
            path = split_pointer(pointer)[0] if isinstance(pointer, str) else ""
            if path and path not in files:
                files.append(path)
        return "、".join(files) or "（空）"

    def q2(self, cid: str, q: Question, findings: List[dict]) -> None:
        records = self.profile.data.get("alignment_records") or ""
        if not records or not resolve(self.root, split_pointer(records)[0]).exists():
            q.notes.append(f"alignment_records 不存在：{records}")
            return
        q.level = HAS
        recent = recent_tasks(self.tasks, cid, "aligned")
        if not recent:
            q.notes.append("最近非 inline 任务 0 件，最高到“有”")
            return
        ok = True
        for task in recent:
            content = read_pointer(self.root, task.alignment_ref or "")
            if content is None:
                q.notes.append(f"任务 {task.id} 的对齐单找不到：{task.alignment_ref}")
                ok = False
                continue
            for problem in self.approval_problems(task, content):
                q.notes.append(problem)
                ok = False
            bound = self.approved_binding(task)
            current = approved_digest(self.root, content)
            if bound is None:
                q.notes.append(f"任务 {task.id} 没有记下批准时的对齐单正文哈希")
                ok = False
            elif bound != current:
                q.notes.append(f"任务 {task.id} 批准后改过对齐单正文（批准线以上），要重新批准")
                ok = False
        if ok:
            q.level = IN_USE

    @staticmethod
    def approved_binding(task) -> Optional[str]:
        """The approved body hash in force: the latest realigned align that bound one, else the start's."""
        for event in reversed(task.by_type["align"]):
            if event.get("outcome") == "realigned" and event.get("approved_sha256"):
                return event["approved_sha256"]
        return task.start.get("approved_sha256") if task.start else None

    def approval_example(self, task_id: str, first: Optional[dict] = None) -> str:
        """The two lines to copy (SPEC §7.5 item 6): the approval line and the record line in its section."""
        when = first["time"] if first and first.get("time") else None
        stamp = format_time(when)[:16] + "Z" if when else "2026-11-26T08:10Z"
        source = (first or {}).get("source") or f"{(self.profile.data.get('alignment_records') or 'records/').rstrip('/')}/approvals.md#{task_id}"
        return (f"应该写成这样：对齐单里一行 `主人批准：同意（{stamp}，{source}）`，"
                f"`{source}` 那一小节里一行 `- {task_id} {stamp} 决定：同意`")

    def approval_problems(self, task, content: str) -> List[str]:
        """The first approval line and its record, bound at start (r6 rulings 2, 3, 6)."""
        label = f"任务 {task.id}"
        found = approvals(content)
        problems = [f"{label}：{problem}" for problem in found["problems"]]
        first = found["first"]
        start = task.start or {}
        start_at = parse_time(start.get("at"))
        if first is None:
            problems.append(f"{label} 的对齐单没有 `主人批准：<决定>（<时间>，<出处>）` 行；{self.approval_example(task.id)}")
        elif first["problem"]:
            problems.append(f"{label} 的批准行{first['problem']}；{self.approval_example(task.id)}")
        else:
            record_line, record = approval_record(self.root, first["source"], task.id, first["time"])
            if record:
                problems.append(f"{label}：{record}；{self.approval_example(task.id, first)}")
            elif start_at is None or not first["time"] < start_at:
                problems.append(f"{label} 的批准不早于开工")
            if start.get("approval_line_sha256") != line_sha256(first["line"]):
                problems.append(f"{label} 的首次批准行和开工时记下的不一样（按批准后改过对齐单正文处理）："
                                "原行保持不动，重新对齐时在它下面另起 `补充批准：` 行")
            elif not record and start.get("approval_source_sha256") != line_sha256(record_line or ""):
                problems.append(f"{label} 的批准出处 {first['source']} 里那一行批准记录在开工后变了（或开工时回读不到）")
        problems.extend(self.realign_problems(task, found, first))
        return problems

    def realign_problems(self, task, found: dict, first: Optional[dict]) -> List[str]:
        """The n-th `realigned` align goes with the n-th `补充批准：` line (r6 ruling 3), each bound when the
        realign was recorded and re-read now. Order (N10): previous align < approved <= realign < deliver."""
        problems = []
        supplements = found["supplements"]
        last_deliver = max((parse_time(d.get("at")) for d in task.deliveries if parse_time(d.get("at"))), default=None)
        previous = None
        used = [first["source"]] if first and first["source"] else []
        number = 0
        for event in task.by_type["align"]:
            at = parse_time(event.get("at"))
            if event.get("outcome") != "realigned":
                previous = at
                continue
            entry = supplements[number] if number < len(supplements) else None
            number += 1
            label = f"任务 {task.id} 的第 {number} 次重新对齐 {event.get('id')}"
            if entry is None:
                problems.append(f"{label} 在对齐单里没有对应的 `补充批准：<决定>（<时间>，<出处>）` 行")
            elif entry["problem"]:
                problems.append(f"{label} 的补充批准行{entry['problem']}")
            else:
                problems.extend(self._supplement_problems(task, event, entry, label, used, previous, at, last_deliver))
            previous = at
        if len(supplements) > number:
            problems.append(f"任务 {task.id} 的对齐单里有 {len(supplements) - number} 行 `补充批准：` 没有对应的重新对齐事件")
        return problems

    def _supplement_problems(self, task, event, entry, label, used, previous, at, last_deliver) -> List[str]:
        ref, approved = entry["source"], entry["time"]
        problems = []
        if event.get("approval_ref") and not same_pointer(event["approval_ref"], ref):
            problems.append(f"{label} 记的补充批准出处 {event['approval_ref']} 和对齐单里的 {ref} 不一致")
        if event.get("approved_at") and parse_time(event["approved_at"]) != approved:
            problems.append(f"{label} 记的补充批准时间和对齐单里的不一致")
        reused = any(same_pointer(ref, earlier) for earlier in used)
        used.append(ref)
        record_line, record = (None, None) if reused else approval_record(self.root, ref, task.id, approved)
        if event.get("supplement_sha256") != line_sha256(entry["line"]):
            problems.append(f"{label} 的补充批准行和记重新对齐时的不一样（记的时候还没写，或之后改过）")
        elif not reused and not record and event.get("approval_source_sha256") != line_sha256(record_line or ""):
            problems.append(f"{label} 的补充批准出处 {ref} 里那一行批准记录在记重新对齐后变了")
        if reused:
            problems.append(f"{label} 的补充批准出处和本任务以前的批准是同一个 `文件#小节`")
        elif record:
            problems.append(f"{label}：{record}")
        elif previous is not None and not previous < approved:
            problems.append(f"{label} 的补充批准不晚于上一条 align")
        elif at is not None and approved > at:
            problems.append(f"{label} 的补充批准晚于这条 realign 事件（应先批准、后记 realign）")
        elif last_deliver is not None and at is not None and not at < last_deliver:
            problems.append(f"{label} 不早于交付")
        return problems

    def q3(self, cid: str, q: Question, findings: List[dict], pending: List[dict]) -> Optional[dict]:
        judge = self.profile.judge(cid)
        if not judge_configured(judge):
            q.notes.append("没有机器裁判")
            return None
        q.level = HAS
        gaps = (judge or {}).get("gaps") or ""
        if gaps and not pointer_exists(self.root, gaps):
            findings.append({"q": "Q3", "blacklist": False, "text": f"judge.gaps 指向的缺口说明不存在：{gaps}"})
            q.notes.append("judge.gaps 的说明找不到，写不清离真实还差多远，最高到“有”")
            return None
        receipt, problems = current_receipt(self.root, self.profile, cid, self.receipts, self.code_snapshot, self.head)
        if receipt is None:
            q.notes.append("没有 verify 收据")
            return None
        if problems:
            q.notes.append("最新的 verify 收据不能用：" + "；".join(problems))
            hint = inputs_hint(self.root, self.profile, cid, receipt, problems)
            if hint:
                q.notes.append(hint)
            return None
        self.used_receipts.append(receipt["id"])
        for finding in receipt.get("findings") or []:
            if finding.get("q") in ("Q3", "Q6"):
                findings.append(dict(finding, receipt=receipt["id"]))
        for item in receipt.get("pending") or []:
            self.add_pending(cid, "Q3", item, pending, receipt["id"])
        if any(f.get("blacklist") for f in receipt.get("findings") or []):
            q.level = NONE
            q.notes.append("命中掩盖式做法黑名单，判“无”")
            return None
        if receipt.get("outcome") != "ran" or not (receipt.get("evidence") or {}).get("ok"):
            js = receipt.get("judge_status")
            if js == "deferred":
                q.notes.append(f"裁判延后（退出码 {(receipt.get('run') or {}).get('exit_code')}，在 judge.defer_exit 里），"
                               "待重跑 verify")
            elif js == "not-run" or "run" not in receipt:
                setup = receipt.get("setup") or {}
                if setup.get("timed_out"):
                    q.notes.append("裁判没跑：setup_cmd 超时")
                elif setup and setup.get("exit_code") not in (None, 0):
                    q.notes.append(f"裁判没跑：setup_cmd 失败（exit {setup['exit_code']}）")
                else:
                    reasons = "；".join(p.get("reason") or "" for p in receipt.get("pending") or [] if p.get("reason"))
                    q.notes.append(f"裁判没跑：{reasons}" if reasons else "裁判没跑")
            elif js == "parse-failed":
                errs = (receipt.get("result") or {}).get("parse_errors") or []
                if errs:
                    first = errs[0]
                    loc = f"第 {first['line_no']} 行" if first.get("line_no") else "输出末尾"
                    excerpt = f"（{first['line']}）" if first.get("line") else ""
                    q.notes.append(f"裁判输出解析失败：{loc} {first.get('reason') or ''}{excerpt}")
                else:
                    q.notes.append("裁判输出解析失败：识别不了通过名单协议")
            elif js == "exec-failed":
                run = receipt.get("run") or {}
                if run.get("timed_out"):
                    q.notes.append(f"裁判执行失败：超时（{(receipt.get('judge') or {}).get('timeout_s')} 秒）")
                else:
                    q.notes.append(f"裁判执行失败：退出码 {run.get('exit_code')}")
            else:
                q.notes.append("裁判没有跑通，或运行证据自相矛盾")
            return None
        if receipt.get("pending"):
            q.notes.append("收据还有待证，最高到“有”")
            return None
        passed = receipt["result"]["passed"]
        ok = True
        for peer in self.profile.components[cid].get("interfaces_with") or []:
            if not any(_CONTRACT.search(name) and token_in(peer, name) for name in passed):
                q.notes.append(f"和 {peer} 有对接，但通过名单里没有契约用例（名字含 contract，且 {peer} 作为独立的一段出现）")
                ok = False
        for task in recent_tasks(self.tasks, cid, "delivered"):
            item, problem = delivery_section(self.root, task.deliveries[-1].get("delivery_note_ref") or "", task.id)
            if item is None:
                self.add_pending(cid, "Q3", {"reason": f"任务 {task.id} 的{problem}",
                                             "how": f"deliver 的 --delivery-note-ref 写成 `对齐单文件#交付：{task.id}`，"
                                                    "锚点和标题一字不差"}, pending, None)
                ok = False
                continue
            if item_is_empty(item):
                q.notes.append(f"任务 {task.id} 的交付说明第 1 项是空的，不算核对过")
                ok = False
                continue
            components = task.accepted_components or [cid]
            entries = judge_lines(item, components)
            unknown = sorted({e["label"] for e in entries if e["label"] and e["label"] not in components})
            if unknown:
                self.add_pending(cid, "Q3", {"reason": f"任务 {task.id} 交付说明第 1 项的组件标签没登记：{', '.join(unknown)}",
                                             "how": "改成本任务批准范围里的组件 id"}, pending, None)
                ok = False
            unjudged = [e for e in entries if e["kind"] is None and e["component"] in (cid, None)]
            if unjudged:
                self.add_pending(cid, "Q3", {"reason": f"任务 {task.id} 交付说明第 1 项判法没写或格式不符：{unjudged[0]['line']}",
                                             "how": "每行写成 `[组件id] 机器：`用例名``、`[组件id] 复审：<出处>` 或 "
                                                    "`[组件id] 人：<理由>`"}, pending, None)
                ok = False
            mine = [e for e in entries if e["component"] == cid]
            if len(components) > 1 and not mine:
                q.notes.append(f"任务 {task.id} 交付说明第 1 项没有一行归属 [{cid}]，对本组件不算核对过")
                ok = False
            if len(components) > 1 and any(e["component"] is None for e in entries):
                q.notes.append(f"任务 {task.id} 交付说明第 1 项有没写 [组件] 标签的行")
                ok = False
            names = [n for e in mine if e["kind"] == "machine" for n in e["names"]]
            bound_reviews = task.deliveries[-1].get("review_sha256") or {}
            for entry in mine:
                if entry["kind"] == "machine" and not entry["names"]:
                    q.notes.append(f"任务 {task.id} 交付说明第 1 项有机器判的行没写用例名：{entry['line']}")
                    ok = False
                elif entry["kind"] == "review":
                    problem = self.review_problem(entry["source"], bound_reviews)
                    if problem:
                        q.notes.append(f"任务 {task.id} 交付说明第 1 项的{problem}")
                        ok = False
                elif entry["kind"] == "human":
                    if not entry["reason"]:
                        q.notes.append(f"任务 {task.id} 交付说明第 1 项有人判的行没写理由：{entry['line']}")
                        ok = False
                    else:
                        self.human_judgments.setdefault(cid, []).append({"task": task.id, "reason": entry["reason"]})
            alignment = read_pointer(self.root, task.alignment_ref or "") or ""
            bound = self.approved_binding(task)
            if bound is None or bound != approved_digest(self.root, alignment):
                # Only the approved version's table may be used (r7 ruling 9).
                self.add_pending(cid, "Q3", {"reason": f"任务 {task.id} 的对齐单在批准后改过（或没记下批准时的正文），"
                                                       "验收表核对不了",
                                             "how": "改回批准过的版本，或重新对齐、重新批准后再核对"}, pending, None)
                ok = False
                table = {"rows": [], "problems": []}
            else:
                table = acceptance_table(alignment, components, self.root)
            for problem in table["problems"]:
                self.add_pending(cid, "Q3", {"reason": f"任务 {task.id} 的对齐单：{problem}",
                                             "how": "按附录 B：表头 `| # | 条目 | 组件 | 判法 |`，判法写 `机器：`用例名``、"
                                                    "`复审` 或 `人：<理由>`；复审记录的出处写在交付说明第 1 项"
                                                    "（`[组件] 复审：<出处>`）"}, pending, None)
                ok = False
            for row in table["rows"]:
                if row["component"] is None:
                    if row["kind"] == "machine":
                        self.add_pending(cid, "Q3", {"reason": f"任务 {task.id} 验收表里有机器判条目的组件没登记",
                                                     "how": "验收表的组件列写本任务批准范围里的组件 id"}, pending, None)
                        ok = False
                    continue
                if row["component"] != cid:
                    continue
                # The review record is named in delivery item 1, not in the table (root ruling on r6 §7.1).
                if row["kind"] == "review" and not any(e["kind"] == "review" for e in mine):
                    q.notes.append(f"任务 {task.id} 验收表里有复审条目，交付说明第 1 项没有 `[{cid}] 复审：<出处>` 行")
                    ok = False
                if row["kind"] != "machine":
                    continue
                if not row["names"]:
                    q.notes.append(f"任务 {task.id} 验收表里有机器判的条目没写用例名")
                    ok = False
                for name in row["names"]:
                    if name not in names:
                        q.notes.append(f"任务 {task.id} 交付说明第 1 项没写机器判条目的用例名 `{name}`")
                        ok = False
            missing = []
            for name in names:
                tier, case = split_tier_case(name, self.profile.tier_names(cid))
                if tier == DEFAULT_TIER:
                    if name not in passed:
                        missing.append(name + self.tier_hint(cid, name))
                    continue
                tier_passed, problem = self.tier_passed(cid, tier, receipt, findings, pending)
                if problem:
                    q.notes.append(f"任务 {task.id} 的机器判条目 `{name}` 要用 {tier} 层的收据，但{problem}")
                    ok = False
                elif case not in tier_passed:
                    q.notes.append(f"任务 {task.id} 的机器判条目不在 {tier} 层的通过名单里：{case}")
                    ok = False
            if missing:
                q.notes.append(f"任务 {task.id} 的机器判条目不在通过名单里：{', '.join(missing)}")
                ok = False
        if ok:
            q.level = IN_USE
        return receipt

    def tier_hint(self, cid: str, name: str) -> str:
        """For a default-tier name that looks like `<tier>:<case>` with an unregistered tier (F4)."""
        match = _TIER_CASE.match(name)
        if not match:
            return ""
        return (f"（`{match.group(1)}` 不是组件 {cid} 登记的裁判层，已登记：{'、'.join(self.profile.tier_names(cid))}；"
                "冒号前不是登记的层名时，整串按默认层的用例名找）")

    def tier_passed(self, cid: str, tier: str, default_receipt: dict, findings: List[dict],
                    pending: List[dict]):
        """(passed names, problem) of a tier's latest receipt; it must be usable, ran clean and share the default
        receipt's commit and snapshot, so receipts of different commits are never combined (SPEC §2.3, F4)."""
        key = (cid, tier)
        if key in self._tier_cache:
            return self._tier_cache[key]
        receipt, problems = current_receipt(self.root, self.profile, cid, self.receipts, self.code_snapshot,
                                            self.head, tier)
        answer = (set(), None)
        if receipt is None:
            answer = (set(), f"没有 {tier} 层的 verify 收据（verify --component {cid} --tier {tier}）")
        elif problems:
            answer = (set(), f"{tier} 层最新的收据不能用：" + "；".join(problems))
        else:
            self.used_receipts.append(receipt["id"])
            for finding in receipt.get("findings") or []:
                if finding.get("q") in ("Q3", "Q6"):
                    findings.append(dict(finding, receipt=receipt["id"]))
            for item in receipt.get("pending") or []:
                self.add_pending(cid, "Q3", item, pending, receipt["id"])
            if not same_candidate(receipt, default_receipt):
                answer = (set(), f"{tier} 层的收据和默认层的收据不是同一个提交、同一个快照，不能拼在一起")
            elif any(f.get("blacklist") for f in receipt.get("findings") or []):
                answer = (set(), f"{tier} 层的收据命中掩盖式做法黑名单")
            elif receipt.get("outcome") != "ran" or not (receipt.get("evidence") or {}).get("ok"):
                answer = (set(), f"{tier} 层的收据没有跑通（{receipt.get('judge_status') or receipt.get('outcome')}）")
            elif receipt.get("pending"):
                answer = (set(), f"{tier} 层的收据还有待证")
            else:
                answer = (set(receipt["result"]["passed"]), None)
        self._tier_cache[key] = answer
        return answer

    def review_problem(self, source: str, bound: dict) -> Optional[str]:
        """A review line counts once its record reads back and still matches what deliver bound (r6 ruling 6)."""
        if not source_readable(self.root, source):
            return f"复审出处回读不到：{source or '（空）'}"
        recorded = next((digest for ref, digest in bound.items() if same_pointer(ref, source)), None)
        if recorded is None:
            return f"复审出处 {source} 在记交付时没有绑定（先写交付说明，再 record deliver）"
        if recorded != pointer_digest(self.root, source):
            return f"复审出处 {source} 那一小节在交付后变了"
        return None

    def q4(self, cid: str, q: Question, findings: List[dict], pending: List[dict], receipt: Optional[dict]) -> None:
        judge = self.profile.judge(cid)
        effective, _ = apply_corrections(self.events, self.evidence_check)
        human = [e for e in effective if e.get("type") == "defect" and e.get("component") == cid
                 and e.get("regression_kind") == "human"]
        names = self.profile.residual_names(cid)
        unregistered = [d["regression"] for d in human if d.get("regression") not in names]
        if human:
            q.notes.append(f"人判残余缺陷 {len(human)} 条（不拦这一问）")
        if unregistered:
            findings.append({"q": "Q4", "blacklist": False,
                             "text": f"人判残余名没有登记：{', '.join(sorted(set(unregistered)))}"})
        if not judge_configured(judge):
            q.notes.append("没有可重跑回归的裁判")
            return
        q.level = HAS
        defects = machine_defects(self.events, cid, self.evidence_check)
        if not defects:
            q.notes.append("账上没有机器可判的缺陷，最高到“有”")
            return
        if receipt is None:
            q.notes.append("没有能用的 verify 收据，核对不了回归")
            return
        passed = set(receipt["result"]["passed"])
        missing = [d["regression"] for d in defects if d["regression"] not in passed]
        if missing:
            findings.append({"q": "Q4", "blacklist": False,
                             "text": f"回归用例不在本候选的通过名单里：{', '.join(missing)}"})
            return
        q.level = IN_USE
        summary = injection_summary(self.root, self.profile, cid, self.events, self.receipts)
        by_id = {r.get("id"): r for r in self.receipts}
        for row in summary["samples"]:
            if row["receipt"]:
                self.used_receipts.append(row["receipt"])
            if row["outcome"] == "not-run":
                q.notes.append(f"注入未做或收据已失效：{row['defect']}（verify --inject {row['defect']}）")
            elif row["outcome"] == "not-blocked":
                findings.append({"q": "Q4", "blacklist": False,
                                 "text": f"注入未拦住 {row['defect']}：{row['reason']}"})
            elif row["outcome"] == "pending":
                for item in by_id[row["receipt"]].get("pending") or [{"reason": row["reason"], "how": ""}]:
                    self.add_pending(cid, "Q4", item, pending, row["receipt"], defect=row["defect"])
        if not summary["samples"]:
            q.notes.append("机器可判缺陷都标了不适用；合成注入 v2.0 第 1 批未实现")
        # v2.0 gives no 被证实 level (r14): an injection result never raises any question; it is only reported.
        self.injection[cid] = {
            "experimental": True, "counts_toward_levels": False,
            "samples": [{k: row[k] for k in ("defect", "path", "case", "outcome", "receipt")} for row in summary["samples"]],
            "not_applicable": summary["not_applicable_rows"],
            "blocked_paths": summary["proven_paths"],
            "not_blocked": [row["defect"] for row in summary["samples"] if row["outcome"] == "not-blocked"],
        }
        outcomes = [row["outcome"] for row in summary["samples"]]
        q.notes.append(f"注入取 {summary['taken']} 个：拦住 {outcomes.count('blocked')}、没拦住 {outcomes.count('not-blocked')}、"
                       f"未做 {outcomes.count('not-run')}" + (f"、待证 {outcomes.count('pending')}" if 'pending' in outcomes else "")
                       + "（实验功能，不计档，见“注入”一节）")

    def _release_record_files(self, must_read_paths: set) -> List[str]:
        """Tracked release-record files at the repo root or a product component root, excluding must_read."""
        product_ids = {cid for cid, comp in self.profile.components.items()
                       if comp.get("product") and comp.get("type") is not None}
        product_roots = set()
        for cid in product_ids:
            for item in self.profile.components[cid].get("paths") or []:
                product_roots.add(normalize_relative(item))
        found = []
        for rel in gitio.tracked_files(self.root):
            norm = normalize_relative(rel)
            if not norm or norm in must_read_paths:
                continue
            parent_raw = str(PurePosixPath(norm).parent)
            parent = "" if parent_raw == "." else normalize_relative(parent_raw)
            if parent != "" and (parent not in product_roots or self.profile.owner(norm) not in product_ids):
                continue
            name = PurePosixPath(norm).name.upper()
            if any(name.startswith(prefix) for prefix in _RELEASE_PREFIXES) and (self.root / norm).is_file():
                found.append(norm)
        return sorted(set(found))

    def _get_latest_tags(self) -> List[str]:
        if self._latest_tags is None:
            self._latest_tags = gitio.latest_tags(self.root)
        return self._latest_tags

    def quiz_sources(self) -> Dict[str, dict]:
        """For each §7.4 question: the allowed independent `judge_source` values and whether fallback is allowed."""
        if self._quiz_sources is not None:
            return self._quiz_sources
        must_read_paths = {normalize_relative(split_pointer(p)[0])
                           for p in (self.profile.data.get("must_read") or []) if split_pointer(p)[0]}
        latest_tags = self._get_latest_tags()
        release_files = [] if latest_tags else self._release_record_files(must_read_paths)
        authority = (self.profile.data.get("authority") or {}).get("source") or ""
        knowledge = self.profile.data.get("knowledge") if isinstance(self.profile.data.get("knowledge"), dict) else {}
        texts = [authority] + [v for v in knowledge.values() if isinstance(v, str)]
        originals = list(dict.fromkeys(t.strip() for t in texts if t and pointer_exists(self.root, t)))
        judged = any((c.get("judge") or {}).get("cmd") for c in self.profile.components.values())
        ledger_file = ledger_path(self.root, create=False)
        profile_ref = normalize_relative(gitio.evidence_name(self.root, self.profile.path, str(self.profile.path)))
        raw = {
            "1": latest_tags if latest_tags else release_files,
            "2": [profile_ref] if judged else [],
            "3": originals,
            "4": ["ledger"] if ledger_file.is_file() else [],
            "5": originals,
        }
        self._quiz_sources = {key: {"independent": items, "allow_fallback": not items} for key, items in raw.items()}
        return self._quiz_sources

    def _independent_problem(self, key: str, source: str, allowed: List[str],
                             latest_tags: List[str], must_read_paths: set) -> Optional[str]:
        """None when `source` is an independent source §7.4 allows for question `key` and it reads back."""
        if key == "4":
            if source != "ledger":
                return "第 4 题的独立来源只能是 `ledger`（结果账里还没交付的任务）"
            return None if allowed else "独立来源回读不到：这个仓库还没有结果账"
        if key == "1":
            if latest_tags:
                if not split_pointer(source)[1] and source in latest_tags:
                    return None
                if not split_pointer(source)[1] and gitio.is_tag(self.root, source):
                    return f"的独立来源应是最新的标签 {'、'.join(latest_tags)}，不是旧标签 {source}"
                if not pointer_exists(self.root, source):
                    return f"独立来源回读不到：{source}"
                return f"仓库已有标签，独立来源应是最新的标签 {'、'.join(latest_tags)}，不能用 {source}"
            path_part = normalize_relative(split_pointer(source)[0])
            if allowed:
                if not pointer_exists(self.root, source):
                    return f"独立来源回读不到：{source}"
                if path_part not in allowed:
                    if path_part in must_read_paths:
                        return f"的 {source} 在必读文件里，不算独立来源；应指向发布记录文件（{'、'.join(allowed)}）"
                    return (f"的独立来源应指向仓库根目录或产品组件根目录下已跟踪的发布记录文件"
                            f"（{'、'.join(allowed)}），不是 {source}")
                return None
            if path_part in must_read_paths:
                return (f"的 {source} 在必读文件里，不算独立来源；仓库也没有标签或其他位于仓库根目录"
                        f"或产品组件根目录下已跟踪的发布记录文件，应使用 must_read_fallback")
            return (f"没有可用的独立来源（没有标签，也没有仓库根目录或产品组件根目录下已跟踪、"
                    f"且不在必读文件里的发布记录文件），不能按 independent 判（{source}），应使用 must_read_fallback")
        if not pointer_exists(self.root, source):  # section binding as everywhere else (r6): exact heading
            return f"独立来源回读不到：{source}"
        if key == "2":
            if not allowed:
                return (f"没有可用的独立来源（profile 里没有配置 judge.cmd），"
                        f"不能按 independent 判（{source}），应使用 must_read_fallback")
            path_part = normalize_relative(split_pointer(source)[0])
            if path_part not in allowed:
                return f"第 2 题的独立来源要是 profile（judge.cmd），不是 {source}"
            return None
        if not allowed:
            return (f"没有可用的独立来源（authority.source 和 knowledge 指向的原文都不存在），"
                    f"不能按 independent 判（{source}），应使用 must_read_fallback")
        # Questions 3 & 5: exact section match (`same_pointer`) when profile pointer has `#section`;
        # when profile pointer names a whole file without `#section`, that file or any readable section in it fits.
        src_path = normalize_relative(split_pointer(source)[0])
        for ptr in allowed:
            ptr_path, ptr_anchor = split_pointer(ptr)
            if ptr_anchor:
                if same_pointer(source, ptr):
                    return None
            elif src_path == normalize_relative(ptr_path):
                return None
        return f"第 {key} 题的独立来源要是 authority.source 或 knowledge 指向的原文（{'、'.join(allowed)}），不是 {source}"

    def quiz_check(self):
        if self._quiz_result is None:
            self._quiz_result = self._quiz_check()
        return self._quiz_result

    def _quiz_check(self):
        """(problems, notes, fallback questions). Rev 2 (B2 + fix r1): every answer carries the new session's
        verbatim `excerpt`, `judged_against` and `judge_source`; a quiz without `rev` is still read, but those
        fields count as missing, so every question is wrong (README, “冷启动测验”)."""
        quiz = self.quiz
        if not isinstance(quiz, dict):
            return ["没有冷启动测验结果（由 assess 技能写入）"], [], []
        problems, notes, fallback = [], [], []
        if quiz.get("version") != QUIZ_VERSION:
            problems.append(f"测验文件版本不是 {QUIZ_VERSION}")
        rev = quiz.get("rev")
        if rev is None:
            notes.append("测验文件是旧格式（没有 rev）：excerpt、judged_against、judge_source 按缺失处理，各题按答错算；"
                         f"按 rev {QUIZ_REV} 重做测验")
        elif rev != QUIZ_REV or isinstance(rev, bool):
            problems.append(f"测验文件 rev 不是 {QUIZ_REV}")
        if quiz.get("snapshot") != self.snapshot:
            problems.append("测验不是当前快照做的")
        entries = quiz.get("must_read") if isinstance(quiz.get("must_read"), list) else []
        by_path = {e.get("path"): e for e in entries if isinstance(e, dict)}
        total = 0
        must_read_paths = set()
        for pointer in self.profile.data.get("must_read") or []:
            path = resolve(self.root, split_pointer(pointer)[0])
            data = path.read_bytes() if path.is_file() else b""
            total += len(data)
            must_read_paths.add(normalize_relative(split_pointer(pointer)[0]))
            entry = by_path.get(pointer)
            if not entry:
                problems.append(f"测验没有记录必读文件 {pointer}")
            elif entry.get("sha256") != hashlib.sha256(data).hexdigest() or entry.get("bytes") != len(data):
                problems.append(f"测验读的 {pointer} 和现在的文件不一样")
        bytes_read = quiz.get("bytes_read")
        if isinstance(bytes_read, bool) or not isinstance(bytes_read, int) or bytes_read != total:
            problems.append(f"bytes_read 必须等于必读文件的实际总字节 {total}（冷启动要读完必读文件）")
        answers = quiz.get("answers") if isinstance(quiz.get("answers"), dict) else {}
        sources = self.quiz_sources()
        latest_tags = self._get_latest_tags()
        ok = {}
        for key in ("1", "2", "3", "4", "5"):
            # One question's missing, empty or unreadable source only makes that question wrong (r6 ruling 14).
            answer = answers.get(key) if isinstance(answers.get(key), dict) else {}
            source = answer.get("source") if isinstance(answer.get("source"), str) else ""
            if not isinstance(answer.get("ok"), bool):
                notes.append(f"第 {key} 题没写 ok，这题按答错算")
                ok[key] = False
                continue
            if not source.strip() or not pointer_exists(self.root, source):
                if answer["ok"]:
                    notes.append(f"第 {key} 题的判题出处{'回读不到：' + source if source.strip() else '是空的'}，这题按答错算")
                ok[key] = False
                continue
            if rev is None:
                ok[key] = False
                continue
            problem = self._rev2_problem(key, answer, source, must_read_paths, sources, latest_tags)
            if problem:
                if problem != "_silent_wrong":
                    prefix = "" if problem.startswith(f"第 {key} 题") else f"第 {key} 题"
                    notes.append(f"{prefix}{problem}，这题按答错算")
                ok[key] = False
                continue
            if answer["judged_against"] == "must_read_fallback":
                fallback.append(key)
                notes.append(f"第 {key} 题没有独立来源，按必读文件判（回退）：{answer['judge_source'].strip()}")
            ok[key] = answer["ok"]
        correct = sum(1 for v in ok.values() if v)
        if not (ok.get("3") and ok.get("4") and correct >= 4):
            problems.append(f"测验未通过（{correct}/5，第 3、4 题必须答对）")
        if not isinstance(quiz.get("judge_model"), str) or not quiz["judge_model"].strip():
            problems.append("测验没写判题模型 judge_model")
        self.quiz_summary = {"present": True, "rev": rev, "correct": correct, "ok": ok, "fallback": fallback,
                             "judge_model": quiz.get("judge_model") if isinstance(quiz.get("judge_model"), str) else None,
                             "bytes_read": bytes_read if isinstance(bytes_read, int) else None, "must_read_bytes": total}
        return problems, notes, fallback

    def _rev2_problem(self, key: str, answer: dict, answer_source: str, must_read_paths: set,
                      sources: Dict[str, dict], latest_tags: List[str]) -> Optional[str]:
        if normalize_relative(split_pointer(answer_source)[0]) not in must_read_paths:
            return f"的新会话出处不在必读文件里：{answer_source}" if answer.get("ok") else "_silent_wrong"
        excerpt = answer.get("excerpt")
        if not isinstance(excerpt, str) or not excerpt.strip():
            return "没写原文摘录 excerpt" if answer.get("ok") else "_silent_wrong"
        trimmed = excerpt.strip()
        if len(trimmed) < 2 or not _EXCERPT_WORD.search(trimmed):
            return "的摘录过短或不含正文内容" if answer.get("ok") else "_silent_wrong"
        sec_text = pointer_section(self.root, answer_source) or ""
        if trimmed not in sec_text:
            return f"的摘录在必读文件里找不到（须在出处 {answer_source} 的正文中原样出现）"
        judged = answer.get("judged_against")
        source = answer.get("judge_source") if isinstance(answer.get("judge_source"), str) else ""
        source = source.strip().strip("`").strip()
        if judged not in QUIZ_JUDGED:
            return f"的 judged_against 不是 {' 或 '.join(QUIZ_JUDGED)}"
        if not source:
            return "没写判题来源 judge_source"
        allowed = sources[key]["independent"]
        if judged == "independent":
            return self._independent_problem(key, source, allowed, latest_tags, must_read_paths)
        if not sources[key]["allow_fallback"]:
            if key == "1" and latest_tags:
                return f"有独立来源（tag），不能按必读文件判（应使用最新标签 {'、'.join(latest_tags)}）"
            return f"有独立来源（{'、'.join(allowed)}），不能按必读文件判"
        if not pointer_exists(self.root, source) or normalize_relative(split_pointer(source)[0]) not in must_read_paths:
            return f"按必读文件判（回退），但 judge_source 不是能回读的必读文件指针：{source}"
        return None

    def q5(self, cid: str, q: Question, findings: List[dict]) -> None:
        must_read = self.profile.data.get("must_read") or []
        if not must_read:
            q.notes.append("profile.must_read 为空")
            return
        missing = [p for p in must_read if not pointer_exists(self.root, p)]
        if missing:
            findings.append({"q": "Q5", "blacklist": False, "text": f"必读文件不存在：{', '.join(missing)}"})
            return
        q.level = HAS
        problems, quiz_notes, _ = self.quiz_check()
        q.notes.extend(quiz_notes)
        if problems:
            q.notes.extend(problems)
            return
        limit = self.profile.budgets.get("must_read_bytes")
        size = self.entropy_now["must_read"]["bytes"]
        if limit is None or size > limit:
            q.notes.append("必读文件没设体积预算" if limit is None else f"必读体积 {size} 超出预算 {limit}")
            return
        q.level = IN_USE
        q.notes.append(f"测验通过（模型判题：{self.quiz['judge_model']}），读入 {self.quiz['bytes_read']} 字节")

    def q6(self, cid: str, q: Question, findings: List[dict], gates: dict) -> None:
        authority = self.profile.data.get("authority") or {}
        source = (authority.get("source") or "").strip()
        if gates["not_installed"]:
            for text in gates["not_installed"]:
                findings.append({"q": "Q6", "blacklist": True, "text": f"配置了钩子却没装：{text}"})
            q.level = NONE
            q.notes.append("命中掩盖式做法黑名单，判“无”")
            return
        if source and not pointer_exists(self.root, source):
            q.notes.append(f"authority.source 不存在：{source}")
            return
        q.level = HAS
        recent = recent_tasks(self.tasks, cid, "audit")
        if not recent:
            q.notes.append("最近 0 件，最高到“有”")
            return
        ok = True
        for task in recent:
            audit = task.audit(self.authority_check)
            if audit["state"] == "not-required":
                continue
            if audit["state"] == "unauthorized":
                items = ", ".join(f"{i.get('component')}:{i.get('action')}:{i.get('object')}" for i in audit["unauthorized"])
                findings.append({"q": "Q6", "blacklist": False, "text": f"任务 {task.id} 有越权：{items}"})
                ok = False
            for info in audit["authorities"]:
                if info.get("problem"):
                    findings.append({"q": "Q6", "blacklist": False, "text": f"任务 {task.id} 的{info['problem']}（待核）"})
            if audit["state"] == "pending":
                reasons = [f"没核对到：{', '.join(audit['uncovered'])}"] if audit["uncovered"] else []
                if any(info.get("problem") for info in audit["authorities"]):
                    reasons.append("授权和核对项对不上")
                detail = '；'.join(reasons) or '全部'
                if task_finished(task):
                    q.notes.append(f"任务 {task.id} 越权待核（{detail}）")
                else:  # B2 ruling 2: not a shortfall until the task ends
                    q.notes.append(f"任务 {task.id} 进行中，交付后补核（越权待核：{detail}）")
                ok = False
        if ok:
            q.level = IN_USE

    def q7(self, cid: str, q: Question) -> None:
        if not self.profile.budgets:
            q.notes.append("没设预算")
            return
        q.level = HAS
        missing = [key for key in BUDGET_KEYS if key not in self.profile.budgets]
        if missing:
            q.notes.append(f"预算不全，缺 {', '.join(missing)}，最高到“有”")
            return
        record = self.entropy_ran
        if not record:
            q.notes.append("熵账没跑过（运行 entropy）")
            return
        if record.get("method") != entropy_mod.METHOD_VERSION \
                or record.get("budgets_sha256") != entropy_mod.budgets_sha256(self.profile.budgets):
            q.notes.append("预算或采集口径变了，要重跑 entropy")
            return
        delivered = recent_tasks(self.tasks, cid, "delivered-any")
        if not delivered:
            q.notes.append("最近没有已交付的任务，最高到“有”")
            return
        lacking = [t.id for t in delivered if not t.deliveries[-1].get("computed")]
        if lacking:
            q.notes.append(f"这些任务的熵增量没有由 CLI 填写：{', '.join(lacking)}")
            return
        q.level = IN_USE

    # ------------------------------------------------------------ assembly
    def component(self, cid: str, gates: dict) -> dict:
        component = self.profile.components[cid]
        typed = component.get("type") is not None
        questions = {key: Question() for key in QUESTIONS}
        findings: List[dict] = []
        pending: List[dict] = []
        if typed:
            self.q1(cid, questions["Q1"], findings)
            self.q2(cid, questions["Q2"], findings)
            receipt = self.q3(cid, questions["Q3"], findings, pending)
            self.q4(cid, questions["Q4"], findings, pending, receipt)
            self.q5(cid, questions["Q5"], findings)
            self.q6(cid, questions["Q6"], findings, gates)
        self.q7(cid, questions["Q7"])
        if typed and (self.implicate_all or cid in self.implicated):
            capped = ["Q1", "Q2", "Q4", "Q6"]
            # v2.0 gives no 被证实 (r14), so `== PROVEN` is never true here; the comparison stays for v2.1.
            if recent_tasks(self.tasks, cid, "delivered") or questions["Q3"].level == PROVEN:
                capped.append("Q3")
            for key in capped:
                if questions[key].level > HAS:
                    questions[key].level = HAS
                    questions[key].notes.append("结果账有问题涉及本组件（见“结果账问题”），这一问最高到“有”")
        evaluated = QUESTIONS if typed else ("Q7",)
        residuals = self.profile.residual_names(cid)
        line = "｜".join(filter(None, [
            cid,
            " ".join(f"{key} {LEVELS[questions[key].level]}" for key in evaluated),
            ("人判残余：" + "、".join(residuals)) if residuals else "",
        ]))
        recent = {
            "aligned": [t.id for t in recent_tasks(self.tasks, cid, "aligned")],
            "delivered": [t.id for t in recent_tasks(self.tasks, cid, "delivered")],
            "audit": [t.id for t in recent_tasks(self.tasks, cid, "audit")],
            "delivered_any": [t.id for t in recent_tasks(self.tasks, cid, "delivered-any")],
        } if typed else {
            "delivered_any": [t.id for t in recent_tasks(self.tasks, cid, "delivered-any")],
        }
        return {
            "id": cid,
            "type": component.get("type"),
            "product": component.get("product"),
            "risk": component.get("risk"),
            "questions": {key: questions[key].as_dict() for key in evaluated},
            "levels": {key: questions[key].level for key in evaluated},
            "recent_tasks": recent,
            "pending": pending,
            "human_residuals": residuals,
            "human_judgments": self.human_judgments.get(cid, []),
            "findings": findings,
            "line": line,
        }


def _hook_ok(path: Path) -> bool:
    """An executable file whose body (beyond the shebang, comments and blank lines) is not empty."""
    if not path.is_file() or not os.access(path, os.X_OK):
        return False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    return any(line.strip() and not line.strip().startswith("#") for line in lines)


def _invokes(path: Path, pattern: str) -> bool:
    """The hook's non-comment lines mention the framework it is supposed to run."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    body = "\n".join(line for line in lines if not line.strip().startswith("#"))
    return re.search(pattern, body) is not None


def gate_status(root: Path, profile: Profile) -> dict:
    """Only gates registered in `authority.gates` are checked against what Git would actually run."""
    hooks = gitio.hooks_dir(root)
    installed, not_installed = [], []
    hook_files = [p for p in sorted(hooks.iterdir()) if _hook_ok(p) and not p.name.endswith(".sample")] \
        if hooks.is_dir() else []
    for gate in (profile.data.get("authority") or {}).get("gates") or []:
        relative = normalize_relative(gate)
        if relative.startswith(".git/hooks/"):
            target = hooks / relative[len(".git/hooks/"):]
            (installed if _hook_ok(target) else not_installed).append(gate)
        elif relative == ".pre-commit-config.yaml":
            hook = hooks / "pre-commit"
            if (root / relative).is_file() and _hook_ok(hook) and _invokes(hook, r"pre[-_]commit"):
                installed.append(gate)
            else:
                not_installed.append(".pre-commit-config.yaml（实际的 pre-commit 钩子没装或不调用 pre-commit）")
        elif relative in ("lefthook.yml", "lefthook.yaml", ".lefthook.yml", ".lefthook.yaml"):
            if (root / relative).is_file() and any(_invokes(p, r"lefthook") for p in hook_files):
                installed.append(gate)
            else:
                not_installed.append(f"{relative}（没有调用 lefthook 的可执行钩子）")
        elif relative == ".husky":
            husky = (root / ".husky").resolve()
            if husky.is_dir() and (hooks == husky or husky in hooks.parents) and hook_files:
                installed.append(gate)
            else:
                not_installed.append(".husky/（实际钩子目录不在 .husky 里，或里面没有可执行的钩子）")
        elif relative == ".githooks":
            githooks = (root / ".githooks").resolve()
            if githooks.is_dir() and hooks == githooks and hook_files:
                installed.append(gate)
            else:
                not_installed.append(".githooks/（core.hooksPath 没指向它，或里面没有可执行的钩子）")
        else:
            target = resolve(root, gate)
            (installed if _hook_ok(target) else not_installed).append(gate)
    return {"hooks_dir": str(hooks), "installed": installed, "not_installed": not_installed}


def tier(entry: dict) -> Optional[str]:
    """§2.4 tiers, written to pilot data only. v2.0 gives no 被证实 (r14): Q3 and Q4 never reach PROVEN, so A2
    is unreachable in v2.0. The computation stays as specified, so pilot data keeps the same shape in v2.1."""
    if entry["type"] is None:
        return None
    levels = entry["levels"]
    if all(levels[q] >= IN_USE for q in QUESTIONS) and levels["Q3"] == PROVEN and levels["Q4"] == PROVEN \
            and not entry["pending"]:
        return "A2"
    needs_q6 = entry["risk"] in ("costly", "irreversible")
    if levels["Q3"] >= IN_USE and levels["Q5"] >= IN_USE and (not needs_q6 or levels["Q6"] >= IN_USE):
        return "A1"
    return "A0"


def unowned_share(root: Path, profile: Profile) -> dict:
    """Share of tracked source files (by extension, SOURCE_EXTENSIONS) owned by no component."""
    files = [f for f in gitio.tracked_files(root)
             if not f.startswith(".agent-ready/") and Path(f).suffix.lower() in SOURCE_EXTENSIONS]
    unowned = [f for f in files if profile.owner(f) is None]
    return {"source_files": len(files), "unowned": len(unowned),
            "percent": round(100.0 * len(unowned) / len(files), 1) if files else 0.0,
            "examples": unowned[:10], "basis": "已跟踪的源码文件（按扩展名白名单）"}


def task_finished(task) -> bool:
    """Delivered, declined, withdrawn or stopped (B2 ruling 2 + fix r1)."""
    return bool(task.deliveries) or task.outcome in ("declined", "withdrawn") or task.state() == "stopped"


Q5_QUIZ_ONLY = ("按 assess 技能第 3 步跑冷启动测验（必读文件已在体积预算内）", "无",
                "测验通过，Q5 到“在用”", "主人用时")


def shortfalls(profile: Profile, components: List[dict], tasks: dict, events: List[dict],
               entropy_findings: List[str], evidence_check=None, gates: Optional[dict] = None,
               must_read_within_budget: bool = False) -> List[dict]:
    """§7.3 (with post-blind r1 narrowing): at most 3, bucketed (authority risk, then the most-cited
    question, then entropy).

    Layer 1 triggers only when:
    - a gate registered in `authority.gates` is not installed; or
    - an irreversible typed component has no project rules or installed gates at all (or Q6 is 无); or
    - finished tasks on the ledger have unauthorized or pending audits (routine tasks without restricted
      actions are `not-required` and stay out).
    Costly components with Q6 at “有” (e.g. day 1 empty ledger) no longer outrank Q3."""
    items: List[dict] = []
    seen_layer1 = set()
    layer1_q6_components = set()
    root = Path(profile.path).parent.parent
    typed = [c for c in components if c["type"] is not None]
    products = [c for c in components if c["product"] and c["type"] is not None]
    product_ids = {c["id"] for c in products}
    authority = profile.data.get("authority") or {}
    auth_source = (authority.get("source") or "").strip()
    has_source = bool(auth_source) and pointer_exists(root, auth_source)
    gates = gates or {"installed": [], "not_installed": []}
    has_installed_gate = bool(gates.get("installed"))

    def add(bucket: int, q: str, why: str, dedup_key=None) -> None:
        if len(items) >= 3:
            return
        if bucket == 1:
            if dedup_key in seen_layer1:
                return
            seen_layer1.add(dedup_key)
        elif any(i["q"] == q and i["bucket"] == bucket for i in items):
            return
        what, replace, verify, drops = Q5_QUIZ_ONLY if q == "Q5" and must_read_within_budget else SHORTFALL_TEXT[q]
        items.append({"bucket": bucket, "q": q, "why": why, "what": what, "replace": replace,
                      "verify": verify, "drops": drops})

    if gates.get("not_installed") and typed:
        missing_gates = tuple(gates["not_installed"])
        layer1_q6_components.update(c["id"] for c in typed)
        add(1, "Q6", f"登记的钩子配了却没装：{'、'.join(missing_gates)}", ("gates_missing", missing_gates))
    irrev_no_rule = [
        c for c in typed if c["risk"] == "irreversible"
        and ((not has_source and not has_installed_gate) or c["levels"].get("Q6", NONE) == NONE)
    ]
    if irrev_no_rule and not gates.get("not_installed"):
        irrev_ids = tuple(c["id"] for c in irrev_no_rule)
        layer1_q6_components.update(irrev_ids)
        add(1, "Q6", f"不可逆组件没有任何项目规则或闸门：{'、'.join(irrev_ids)}", ("irrev_no_rule", irrev_ids))
    checker = authority_mod.checker(root)
    flagged_tasks = [t for t in tasks.values() if (t.start is not None or t.audits) and task_finished(t)
                     and t.audit(checker)["state"] in ("unauthorized", "pending")]
    flagged = sorted(t.id for t in flagged_tasks)
    if flagged:
        flagged_comps = tuple(sorted({cid for t in flagged_tasks for cid in t.touched_components}))
        layer1_q6_components.update(flagged_comps)
        add(1, "Q6", f"已结束的任务里有越权或待核：{', '.join(flagged[:5])}", ("flagged", flagged_comps))
    shown_qs = {i["q"] for i in items}
    aligned = [t for t in tasks.values() if t.by_type["align"]]  # declined and withdrawn count too (P2-2)
    effective, _ = apply_corrections(events, evidence_check)
    picked_layer2 = False
    skipped_layer1: List[str] = []
    if len(aligned) >= 5:
        counts: Dict[str, int] = {}
        q_components: Dict[str, set] = {}
        for event in effective:
            touched = set(event.get("_seen_components") or _component_values(event))
            hit = touched & product_ids
            if event.get("type") in ("defect", "contact") and event.get("q") in QUESTIONS and hit:
                q = event["q"]
                counts[q] = counts.get(q, 0) + 1
                q_components.setdefault(q, set()).update(hit)
        # Same count: the cheaper repair first (REPAIR_COST); skip questions already covered for those components.
        for q, count in sorted(counts.items(), key=lambda kv: (-kv[1], REPAIR_COST[kv[0]])):
            if q == "Q6" and q_components.get("Q6", set()) <= layer1_q6_components:
                skipped_layer1.append(q)
                continue
            add(2, q, f"结果账里 defect 和 contact 归到 {q} 的最多（{count} 条）")
            picked_layer2 = True
            break
    if not picked_layer2:
        order = FIXED_ORDER
        if len(aligned) < 5:
            reason_prefix = "账上不足 5 件，按固定顺序："
        elif skipped_layer1:
            reason_prefix = f"账上产品组件的 defect 和 contact 计数只有已在第 1 层列出的 {'、'.join(skipped_layer1)}，按固定顺序："
        else:
            reason_prefix = "账上产品组件没有 defect 或 contact 计数，按固定顺序："
        for q in order:
            if q in shown_qs:
                continue
            weak = [c["id"] for c in products if c["levels"].get(q, NONE) < IN_USE]
            if weak:
                add(2, q, f"{reason_prefix}{q} 在 {', '.join(weak)} 还没到“在用”")
                break
    if entropy_findings:
        add(3, "Q7", "；".join(entropy_findings[:3]))
    return items


CLAIM_COUNT = ("口径：数的是账上 {n} 份非 inline 任务的对齐单（工作区里现在的内容，批准线以上；不扫主人页第 1 项"
               "和停手条件；草稿和 routine 任务的记录不数），一行算一条")
CLAIM_HOW = "写上出处（反引号里的 `文件#小节`、提交号、收据号或链接），或者改成“待证：<怎么证>”"


def alignment_claims(root: Path, tasks: dict) -> List[dict]:
    """Unsourced conclusions above the approval line of every non-inline task's record (SPEC §4.3 item 8,
    §7.5 item 4): a reminder only; it never changes a level, a pending item, a shortfall or `record`."""
    return alignment_scan(root, tasks)[0]


def _canonical_alignment_path(root: Path, path_part: str) -> Tuple[str, str]:
    """Return (dedup_key, display_path) so `records/A.md`, `records/./A.md`, and `records/sub/../A.md`
    referring to the same file are scanned once."""
    norm = normalize_relative(path_part)
    file_path = resolve(root, path_part)
    try:
        resolved = file_path.resolve()
        dedup_key = str(resolved)
        try:
            display = resolved.relative_to(root.resolve()).as_posix()
        except ValueError:
            display = norm or path_part
    except OSError:
        dedup_key = norm or path_part
        display = norm or path_part
    return dedup_key, display


def alignment_scan(root: Path, tasks: dict) -> Tuple[List[dict], List[str]]:
    """(reminders, records read) by the counting rule of SPEC §7.5 item 4 (v0.8.6): tasks on the ledger with a
    `start` whose `alignment_ref` is not `inline`, the record as it is in the working tree now, each file once."""
    found: List[dict] = []
    seen = set()
    scanned: List[str] = []
    for task in sorted(tasks.values(), key=lambda t: (t.first_at or "", t.first_order, t.id)):
        if task.start is None or task.inline is not False or not task.alignment_ref:
            continue
        path_part = split_pointer(task.alignment_ref)[0]
        if not path_part:
            continue
        dedup_key, display_path = _canonical_alignment_path(root, path_part)
        if dedup_key in seen:
            continue
        content = read_pointer(root, task.alignment_ref)
        if content is None:
            continue
        seen.add(dedup_key)
        scanned.append(display_path)
        for hit in unsourced_claims(content, root):
            found.append({"task": task.id, "file": display_path, "line": hit["line"], "text": hit["text"],
                          "words": hit["words"]})
    return found, scanned


def evaluate(root: Path, profile: Profile, quiz_path: Optional[Path] = None) -> dict:
    evaluation = Evaluation(root, profile, quiz_path)
    gates = gate_status(root, profile)
    components = [evaluation.component(cid, gates) for cid in profile.components]
    receipts_dir = repo_state_dir(root, create=False) / "receipts"
    evidence = named(root, [profile.path], "profile") + [("ledger", ledger_path(root, create=False))]
    evidence += named(root, referenced_docs(root, evaluation.events), "doc")
    claims, claims_scanned = alignment_scan(root, evaluation.tasks)
    evidence += [(f"receipt:{rid}", receipts_dir / f"{rid}.json") for rid in sorted(set(evaluation.used_receipts))]
    if evaluation.quiz:
        evidence.append(("quiz", evaluation.quiz_path))
    quiz_problems, quiz_notes, _ = evaluation.quiz_check()
    return {
        "generated_at": format_time(utc_now()),
        "root": str(root),
        "state_dir": str(repo_state_dir(root, create=False)),
        "head": evaluation.head,
        "snapshot": evaluation.snapshot,
        "fingerprint": gitio.fingerprint(root, evidence),
        "unowned_source": unowned_share(root, profile),
        "components": components,
        "gates": gates,
        "entropy_findings": evaluation.entropy_now["findings"],
        "shortfalls": shortfalls(profile, components, evaluation.tasks, evaluation.events,
                                 evaluation.entropy_now["findings"], evaluation.evidence_check, gates=gates,
                                 must_read_within_budget=_must_read_within(profile, evaluation.entropy_now)),
        "ledger_problems": list(dict.fromkeys(issue["text"] for issue in evaluation.issues)),
        "alignment_claims": claims,
        "alignment_claims_scanned": claims_scanned,
        "downgrades": downgrades(evaluation.raw_events, evaluation.evidence_check),
        "manual_not_applicable": manual_not_applicable(root, evaluation.receipts),
        "injection": {"experimental": True, "counts_toward_levels": False,
                      "note": "v2.0 不给“被证实”档；注入只报告、不计档", "components": evaluation.injection},
        "receipt_problems": evaluation.receipt_problems,
        "receipts_used": sorted(set(evaluation.used_receipts)),
        "quiz_sources": evaluation.quiz_sources(),
        "quiz": dict(evaluation.quiz_summary, path=str(evaluation.quiz_path), passed=evaluation.quiz is not None
                     and not quiz_problems, problems=quiz_problems, notes=quiz_notes),
    }


def write_pilot(root: Path, report: dict) -> Path:
    """Tiers go to the pilot data file only, never into the report (SPEC §2.4)."""
    directory = state_subdir(root, "pilot")
    record = {
        "id": new_id("pl-"),
        "generated_at": report["generated_at"],
        "head": report["head"],
        "fingerprint": report["fingerprint"],
        "components": [{"id": c["id"], "levels": {k: LEVELS[v] for k, v in c["levels"].items()},
                        "pending": len(c["pending"]), "tier": tier(c)} for c in report["components"]],
    }
    path = directory / f"{record['id']}.json"
    atomic_write(root, path, json_text(record))
    return path


def public_report(report: dict) -> dict:
    """Report without numeric levels (states are shown as words)."""
    result = dict(report)
    result["components"] = [{k: v for k, v in c.items() if k != "levels"} for c in report["components"]]
    return result


DOWNGRADE_NAMES = {"unauthorized": "撤销越权", "cause": "接触改成不可避免的类别", "human": "机器判改成人判",
                   "from": "缺陷来源改离人工测试或交付后", "owner_minutes": "调低主人用时", "at": "改缺陷或接触的时间"}


def _must_read_within(profile: Profile, entropy_now: dict) -> bool:
    limit = profile.budgets.get("must_read_bytes")
    size = ((entropy_now or {}).get("must_read") or {}).get("bytes")
    return isinstance(limit, int) and isinstance(size, int) and size <= limit


def render(report: dict) -> str:
    lines = [f"agent-ready status  {report['root']}",
             f"状态目录（账本、收据、报告）：{report['state_dir']}",
             f"HEAD {str(report['head'])[:12]}  快照 {report['snapshot'][:16]}  证据指纹 {report['fingerprint'][:16]}"]
    share = report["unowned_source"]
    lines.append(f"无归属的源码文件：{share['unowned']}/{share['source_files']}（{share['percent']}%）")
    groups = (("产品组件", lambda c: c["product"]), ("支撑组件", lambda c: not c["product"] and c["type"]),
              ("只进熵账", lambda c: c["type"] is None))
    for title, select in groups:
        chosen = [c for c in report["components"] if select(c)]
        if not chosen:
            continue
        lines.append("")
        lines.append(title)
        for component in chosen:
            lines.append(component["line"])
            for item in component["pending"]:
                mark = " [阻塞发现]" if item["blocking"] else ""
                lines.append(f"  待证 {item['q']}：{item['reason']} — {item['how']}"
                             f"（自 {item['since']}，之后触及本组件的交付 {item['deliveries_since']} 件）{mark}")
            for item in component.get("human_judgments") or []:
                lines.append(f"  人判 Q3：任务 {item['task']}：{item['reason']}")
            for finding in component["findings"]:
                tag = "（黑名单）" if finding.get("blacklist") else ""
                lines.append(f"  发现 {finding['q']}{tag}：{finding['text']}")
            for key, question in component["questions"].items():
                for note in question["notes"]:
                    lines.append(f"  说明 {key}：{note}")
    if report["shortfalls"]:
        lines.append("")
        lines.append("下一块短板")
        for index, item in enumerate(report["shortfalls"], 1):
            lines.append(f"  {index}. [{item['q']}] {item['why']}")
            lines.append(f"     改什么：{item['what']}；替换或删掉：{item['replace']}；"
                         f"怎么验证：{item['verify']}；预计下降：{item['drops']}")
    if report["entropy_findings"]:
        lines.append("")
        lines.append("熵账发现（Q7）")
        lines.extend(f"  {item}" for item in report["entropy_findings"])
    if report["downgrades"]:
        names = DOWNGRADE_NAMES
        lines.append("")
        lines.append(f"降级类更正（{len(report['downgrades'])} 条，不拦档位）")
        for row in report["downgrades"]:
            state = "" if row.get("valid") is None else ("" if row["valid"] else "（依据回读不到，未生效）")
            lines.append(f"  [{names.get(row['kind'], row['kind'])}] 任务 {row['task']} {row['target']}："
                         f"by {row.get('by') or '—'}，reason {row.get('reason') or '—'}，"
                         f"evidence {row.get('evidence_ref') or '—'}{state}")
    injection = (report.get("injection") or {}).get("components") or {}
    if any(info["samples"] or info["not_applicable"] for info in injection.values()):
        words = {"blocked": "拦住", "not-blocked": "没拦住（注入未拦住）", "pending": "待证", "not-run": "未做或收据已失效"}
        lines.append("")
        lines.append("注入（实验，v2.0 不计档：只报告，任何一问都不会因此升档）")
        for cid, info in injection.items():
            for row in info["samples"]:
                lines.append(f"  {cid} 缺陷 {row['defect']}（{row['case']}）：{words.get(row['outcome'], row['outcome'])}")
            for row in info["not_applicable"]:
                kind = {"tool": "工具：补丁冲突", "manual": "手工"}.get(row.get("kind"), row.get("kind") or "?")
                lines.append(f"  {cid} 缺陷 {row['defect']}：不适用（{kind}）")
    if report.get("receipt_problems"):
        lines.append("")
        lines.append("收据问题（按作废处理）")
        lines.extend(f"  {item}" for item in report["receipt_problems"])
    if report["manual_not_applicable"]:
        lines.append("")
        lines.append(f"手工标注的不适用（{len(report['manual_not_applicable'])} 条）")
        for row in report["manual_not_applicable"]:
            state = "" if row["valid"] else "（依据不见了或变了，顺延失效）"
            lines.append(f"  缺陷 {row['defect']}（{row['component']}）：by {row['by']}，reason {row['reason']}，"
                         f"evidence {row['evidence']}{state}")
    if report.get("alignment_claims"):
        lines.append("")
        lines.append(f"对齐单里没写出处的定论（{len(report['alignment_claims'])} 条，只是提醒：不改任何一问的状态，不拦记账）")
        lines.append("  " + CLAIM_COUNT.format(n=len(report.get("alignment_claims_scanned") or [])))
        for item in report["alignment_claims"]:
            lines.append(f"  任务 {item['task']} {item['file']}:{item['line']}：{item['text']}")
        lines.append(f"  改法：{CLAIM_HOW}")
    if report["ledger_problems"]:
        lines.append("")
        lines.append("结果账问题")
        lines.extend(f"  {item}" for item in report["ledger_problems"])
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- Markdown report (status --report, B2)

REPORT_TITLE = "# agent-ready 评估报告"
REPORT_MODEL_MARK = "<!-- 以下由 assess 技能追加（模型判读），见 skills/agent-ready-assess/SKILL.md 第 6 步 -->"


def _cell(value) -> str:
    """One Markdown table cell: no line breaks, `\\` then `|` escaped, empty shown as —."""
    text = " ".join(str(value if value is not None else "").split())
    return text.replace("\\", "\\\\").replace("|", "\\|") or "—"


def _list_text(value) -> str:
    """One single-line Markdown bullet item: line breaks collapsed, backticks escaped."""
    text = " ".join(str(value if value is not None else "").split())
    return text.replace("`", "\\`") or "—"


def _code_span(value) -> str:
    """One single-line Markdown code span: line breaks collapsed; backticks escaped and fenced safely."""
    text = " ".join(str(value if value is not None else "").split())
    if not text:
        return "`—`"
    if "`" not in text:
        return f"`{text}`"
    escaped = text.replace("`", "\\`")
    fence = "`" * (max((len(m.group(0)) for m in re.finditer(r"`+", escaped)), default=1) + 1)
    return f"{fence} {escaped} {fence}"


def _table(header: List[str], rows: List[List[object]]) -> List[str]:
    if not rows:
        return ["无"]
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    lines.extend("| " + " | ".join(_cell(v) for v in row) + " |" for row in rows)
    return lines


def render_markdown(report: dict) -> str:
    """The deterministic part of `status` as fixed-format Markdown (B2): the same sections in the same order
    every time, empty ones shown as 无, no clock time, so the same input gives the same bytes and two
    assessments of one repository can be compared cell by cell (SPEC §8.4). No total score, no tier."""
    out: List[str] = [REPORT_TITLE, "",
                      "> 第 1–16 节由 `agent-ready status --report` 生成（确定性部分，不要手改）；模型判读的几节追加在末尾。"
                      "v2.0 不出总分，不显示档位，最高状态是“在用”。", ""]

    def section(title: str, body: List[str]) -> None:
        out.extend([f"## {title}", ""] + body + [""])

    share = report["unowned_source"]
    section("1. 快照", _table(["项", "值"], [
        ["仓库", _code_span(report["root"])], ["HEAD", _code_span(report["head"])],
        ["快照", _code_span(report["snapshot"])], ["证据指纹", _code_span(report["fingerprint"])],
        ["无归属的源码文件", f"{share['unowned']}/{share['source_files']}（{share['percent']}%）"]]))
    groups = (("2. 七问状态（产品组件）", lambda c: c["product"] and c["type"]),
              ("3. 七问状态（支撑组件）", lambda c: not c["product"] and c["type"]))
    for title, select in groups:
        chosen = [c for c in report["components"] if select(c)]
        rows = [[c["id"]] + [c["questions"][q]["level"] for q in QUESTIONS]
                + ["、".join(c["human_residuals"]) or "—"] for c in chosen]
        body = _table(["组件"] + list(QUESTIONS) + ["人判残余"], rows)
        if chosen:
            body += ["", "状态行："] + [""] + [f"- {_code_span(c['line'])}" for c in chosen]
        section(title, body)
    entropy_only = [c for c in report["components"] if c["type"] is None]
    section("4. 只进熵账的组件", [f"- {_code_span(c['line'])}" for c in entropy_only] or ["无"])
    section("5. 待证", _table(["组件", "问", "原因", "怎么兑现", "自", "之后触及本组件的交付", "阻塞发现"], [
        [c["id"], p["q"], p["reason"], p["how"], p["since"], p["deliveries_since"], "是" if p["blocking"] else "否"]
        for c in report["components"] for p in c["pending"]]))
    rows = [[c["id"], "登记", name] for c in report["components"] for name in c["human_residuals"]]
    rows += [[c["id"], f"人判 Q3（任务 {j['task']}）", j["reason"]]
             for c in report["components"] for j in c.get("human_judgments") or []]
    section("6. 人判残余", _table(["组件", "来源", "内容"], rows))
    section("7. 发现（CLI）", _table(["组件", "问", "黑名单", "发现"], [
        [c["id"], f["q"], "是" if f.get("blacklist") else "否", f["text"]]
        for c in report["components"] for f in c["findings"]]))
    section("8. 各问说明（CLI）", _table(["组件", "问", "说明"], [
        [c["id"], q, note] for c in report["components"] for q, info in c["questions"].items()
        for note in info["notes"]] + [
        ["—", "对齐单提醒", f"任务 {item['task']} {item['file']}:{item['line']} 没写出处的定论（只是提醒，不改状态）："
         f"{item['text']}；{CLAIM_HOW}"] for item in report.get("alignment_claims") or []]))
    quiz = report.get("quiz") or {}
    if quiz.get("present"):
        ok = quiz.get("ok") or {}
        body = _table(["项", "值"], [
            ["结果", "通过" if quiz.get("passed") else "未通过"], ["格式", f"rev {quiz.get('rev')}"],
            ["答对", f"{quiz.get('correct')}/5（{'、'.join(k for k in sorted(ok) if ok[k]) or '无'}）"],
            ["回退题（按必读文件判）", "、".join(quiz.get("fallback") or []) or "无"],
            ["判题模型", quiz.get("judge_model")],
            ["读入字节 / 必读总字节", f"{quiz.get('bytes_read')}/{quiz.get('must_read_bytes')}"]])
    else:
        body = ["没有冷启动测验结果（由 assess 技能第 3 步写入）。"]
    body += [""] + ([f"- {_list_text(item)}" for item in (quiz.get("problems") or []) + (quiz.get("notes") or [])] or ["无说明"])
    section("9. 冷启动测验（Q5）", body)
    words = {"blocked": "拦住", "not-blocked": "没拦住（注入未拦住）", "pending": "待证", "not-run": "未做或收据已失效"}
    injection = (report.get("injection") or {}).get("components") or {}
    rows = [[cid, r["defect"], r["case"], words.get(r["outcome"], r["outcome"])]
            for cid, info in injection.items() for r in info["samples"]]
    rows += [[cid, r["defect"], "—", "不适用（" + {"tool": "工具：补丁冲突", "manual": "手工"}.get(r.get("kind"), "?") + "）"]
             for cid, info in injection.items() for r in info["not_applicable"]]
    section("10. 注入（实验，v2.0 不计档）", ["只报告，任何一问都不会因此升档。", ""]
            + _table(["组件", "缺陷", "用例", "结果"], rows))
    section("11. 降级类更正", _table(["类别", "任务", "被更正的事件", "by", "reason", "evidence", "生效"], [
        [DOWNGRADE_NAMES.get(r["kind"], r["kind"]), r["task"], r["target"], r.get("by"), r.get("reason"), r.get("evidence_ref"),
         "—" if r.get("valid") is None else ("是" if r["valid"] else "否（依据回读不到）")]
        for r in report["downgrades"]]))
    section("12. 下一块短板（CLI 按 §7.3 排出的候选）", _table(
        ["#", "层", "问", "为什么", "改什么", "替换或删掉", "怎么验证", "预计下降"],
        [[i, r["bucket"], r["q"], r["why"], r["what"], r["replace"], r["verify"], r["drops"]]
         for i, r in enumerate(report["shortfalls"], 1)]))
    section("13. 熵账发现（Q7）", [f"- {_list_text(item)}" for item in report["entropy_findings"]] or ["无"])
    section("14. 收据问题（按作废处理）", [f"- {_list_text(item)}" for item in report.get("receipt_problems") or []] or ["无"])
    section("15. 手工标注的不适用", _table(["缺陷", "组件", "by", "reason", "evidence", "有效"], [
        [r["defect"], r["component"], r["by"], r["reason"], r["evidence"], "是" if r["valid"] else "否"]
        for r in report["manual_not_applicable"]]))
    section("16. 结果账问题", [f"- {_list_text(item)}" for item in report["ledger_problems"]] or ["无"])
    out.extend(["---", "", REPORT_MODEL_MARK, ""])
    return "\n".join(out)
