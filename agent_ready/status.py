"""Seven-question states from machine evidence (SPEC §2.3), tiers for pilot data only (§2.4),
and the next shortfalls (§7.3)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

from . import entropy as entropy_mod
from . import gitio
from .docs import (approval, approval_record_problem, case_names_by_component, cites_any, delivery_item_one,
                   item_is_empty, line_labels, machine_lines_without_names, machine_rows, pointer_exists,
                   pointer_section, read_pointer, same_pointer)
from .ledger import (apply_corrections, downgrades, drop_unproven, evidence_checker, fold, ledger_issues, ledger_path,
                     read_events, recent_tasks)
from .profile import Profile, normalize_relative, resolve, split_pointer
from .state import (atomic_write, format_time, json_text, new_id, parse_time, read_json, repo_state_dir, state_subdir,
                    utc_now)
from .verify import (code_snapshot, current_receipt, injection_summary, judge_configured, load_receipts,
                     machine_defects, manual_not_applicable, receipt_intact, inject_evidence_problems)

LEVELS = ("无", "有", "在用", "被证实")
NONE, HAS, IN_USE, PROVEN = range(4)
QUESTIONS = ("Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7")
BLOCKING_DELIVERIES = 5
QUIZ_VERSION = 1
SOURCE_EXTENSIONS = {
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".kts", ".swift",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".m", ".mm", ".cs", ".rb", ".php", ".scala", ".sh",
    ".bash", ".zsh", ".lua", ".pl", ".r", ".dart", ".ex", ".exs", ".erl", ".hs", ".ml", ".clj", ".vue",
    ".svelte", ".sql", ".s", ".asm", ".zig", ".nim", ".v", ".vhd", ".sv",
}
# An executable stop clause: a condition and a stop/ask action in the same sentence (ambiguity 13).
_CONDITION = re.compile(r"如果|若是|若|遇到|遇上|一旦|凡是|只要|每当|当[^。；;\n]{1,40}时|连续[^。；;\n]{0,12}(?:失败|出错)"
                        r"|超过|\bif\b|\bwhen(?:ever)?\b|\bunless\b|\bbefore\b", re.I)
_STOP_ACTION = re.compile(r"停手|停下|停止|暂停|中止|先问|请示|问主人|问机主|回报|\bstop\b|\bhalt\b|\bpause\b|\bask\b", re.I)
_NEGATED = re.compile(r"(?:没有|无|未|不需要|缺少?)[^。；;\n]{0,6}(?:停手|停止)条件")
_CONTRACT = re.compile(r"contract", re.I)
# Labelled authorisation elements (SPEC §2.3 Q6: action, object, scope, expiry) (N4).
_AUTH_LABELS = (("动作", r"(?:动作|action)\s*[:：]"), ("对象", r"(?:对象|object)\s*[:：]"),
                ("范围", r"(?:范围|scope)\s*[:：]"), ("失效", r"(?:失效[^\n:：]{0,6}|expires?|expiry)\s*[:：]"))
BUDGET_KEYS = ("must_read_bytes", "untracked_max", "worktrees_max")


def token_in(token: str, text: str) -> bool:
    """`token` appears with no word character, dot or dash right next to it (N11)."""
    return re.search(r"(?<![\w.-])" + re.escape(token) + r"(?![\w.-])", text) is not None
_SENTENCE = re.compile(r"[。；;\n]")

SHORTFALL_TEXT = {
    "Q1": ("把硬约束、决定和理由写进 knowledge 指向的文件；对齐单批准线以上用 `文件#小节` 引用",
           "替换散落在聊天和旧文档里的同一条约束", "status 的 Q1 到“在用”", "可避免接触（answer-was-available）"),
    "Q2": ("按 align 技能写两层对齐单，批准行写时间和可回读的文件出处", "替换口头对齐",
           "status 的 Q2 到“在用”", "alignment-gap 和可避免接触"),
    "Q3": ("给产品组件配能输出通过名单和收集数的 judge.cmd，交付说明第 1 项写用例名，跑 verify",
           "替换只做构建、lint 或哈希的“验收”", "verify 收据有效，Q3 到“在用”", "交付后返工"),
    "Q4": ("每条缺陷补一条回归用例并入账（record defect），verify 之后做 verify --inject",
           "替换只靠人记得的教训", "Q4 到“在用”，注入全部拦住后“被证实”", "交付后返工"),
    "Q5": ("把必读文件压进体积预算，让新会话跑冷启动测验", "删掉过时的必读内容",
           "测验通过、必读体积在预算内", "主人用时"),
    "Q6": ("authority 小节写可执行的停手条款，装好配置的钩子，每件任务补 audit", "替换只在配置里写着、没装的钩子",
           "Q6 到“在用”，越权为 0", "越权"),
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


def open_tasks(events: List[dict]) -> bytes:
    """Started, not yet delivered tasks and their state: what the cold-start quiz's question 4 is about."""
    tasks, _ = fold(events)
    rows = sorted((t.id, t.state()) for t in tasks.values() if t.start is not None and not t.deliveries)
    return json.dumps(rows, ensure_ascii=False).encode("utf-8")


def snapshot(root: Path, profile: Profile, events: List[dict]) -> str:
    """HEAD, index, tracked edits, the profile, the referenced alignment/delivery documents and the open
    tasks in the ledger (P1-5): a quiz bound to it goes stale when the to-do changes."""
    return gitio.fingerprint(root, named(root, [profile.path], "profile") + named(root, referenced_docs(root, events), "doc"),
                             values=[("open-tasks", open_tasks(events))])


def stop_clauses(text: str) -> List[str]:
    clauses = []
    for sentence in _SENTENCE.split(text):
        sentence = sentence.strip()
        if sentence and _CONDITION.search(sentence) and _STOP_ACTION.search(sentence) and not _NEGATED.search(sentence):
            clauses.append(sentence)
    return clauses


_EXPIRY = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?)(Z|[+-]\d{2}:?\d{2})?)?")
REPAIR_COST = {"Q7": 1, "Q5": 2, "Q1": 3, "Q2": 4, "Q6": 5, "Q4": 6, "Q3": 7}


def field_value(text: str, pattern: str) -> Optional[str]:
    match = re.search(pattern + r"\s*(.*)$", text, re.I | re.M)
    return match.group(1).strip() if match else None


def expiry_until(value: str):
    """End of validity: `任务结束`/`task end` -> "task"; a date or date-time -> UTC datetime; else None."""
    lowered = value.lower()
    if "任务结束" in value or "task end" in lowered:
        return "task"
    match = _EXPIRY.search(value)
    if not match:
        return None
    day, clock, zone = match.groups()
    if clock:
        return parse_time(f"{day}T{clock}{zone or 'Z'}")
    return parse_time(f"{day}T23:59:59Z")


class Evaluation:
    def __init__(self, root: Path, profile: Profile, quiz_path: Optional[Path] = None):
        self.root = root
        self.profile = profile
        self.head = gitio.head(root)
        self.raw_events = read_events(ledger_path(root, create=False))
        self.evidence_check = evidence_checker(root)
        # Count-lowering corrections whose evidence cannot be re-read now do not apply (P0-2, P1-3).
        self.events, _ = drop_unproven(self.raw_events, self.evidence_check)
        self.tasks, _ = fold(self.events)
        self.receipts = load_receipts(root)
        self.code_snapshot = code_snapshot(root, profile)
        self.snapshot = snapshot(root, profile, self.events)
        self.entropy_now = entropy_mod.measure(root, profile)
        self.entropy_ran = entropy_mod.latest(root)
        self.quiz_path = quiz_path or (repo_state_dir(root, create=False) / "quiz.json")
        self.quiz = read_json(self.quiz_path) if self.quiz_path.is_file() else None
        self.used_receipts: List[str] = []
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
                elif receipt.get("outcome") == "blocked" and not inject_evidence_problems(receipt):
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
                q.notes.append(f"任务 {task.id} 的对齐单在批准线以上没有用 `文件#小节` 引用现行约束")
                ok = False
        if ok:
            q.level = IN_USE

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
            found = approval(content)
            start_at = parse_time(task.start.get("at")) if task.start else None
            if not found or not found["time"]:
                q.notes.append(f"任务 {task.id} 的对齐单没有带时间的批准行")
                ok = False
            elif approval_record_problem(self.root, found["source"], task.id, found["time"]):
                q.notes.append(f"任务 {task.id}：{approval_record_problem(self.root, found['source'], task.id, found['time'])}")
                ok = False
            elif start_at is None or not found["time"] < start_at:
                q.notes.append(f"任务 {task.id} 的批准不早于开工")
                ok = False
            for problem in self.realign_problems(task, found["source"] if found else None):
                q.notes.append(problem)
                ok = False
        if ok:
            q.level = IN_USE

    def realign_problems(self, task, first_source: Optional[str] = None) -> List[str]:
        """Each `realigned` align needs its own re-readable supplementary approval (N10, SPEC §5.1).

        The realign event is appended after the approval, so the order must be:
        previous align < approved_at <= this realign event < the task's deliver.
        """
        problems = []
        last_deliver = max((parse_time(d.get("at")) for d in task.deliveries if parse_time(d.get("at"))), default=None)
        previous = None
        used = [first_source] if first_source else []
        for event in task.by_type["align"]:
            at = parse_time(event.get("at"))
            if event.get("outcome") != "realigned":
                previous = at
                continue
            approved = parse_time(event.get("approved_at"))
            label = f"任务 {task.id} 的重新对齐 {event.get('id')}"
            ref = event.get("approval_ref") or ""
            reused = any(same_pointer(ref, earlier) for earlier in used)
            used.append(ref)
            if not ref:
                problems.append(f"{label} 没有补充批准出处（align --approval-ref）")
            elif reused:
                problems.append(f"{label} 的补充批准出处和本任务以前的批准是同一个 `文件#小节`")
            elif approved is None:
                problems.append(f"{label} 没写补充批准时间（align --approved-at）")
            elif approval_record_problem(self.root, ref, task.id, approved):
                problems.append(f"{label}：{approval_record_problem(self.root, ref, task.id, approved)}")
            elif previous is not None and not previous < approved:
                problems.append(f"{label} 的补充批准不晚于上一条 align")
            elif at is not None and approved > at:
                problems.append(f"{label} 的补充批准晚于这条 realign 事件（应先批准、后记 realign）")
            elif last_deliver is not None and at is not None and not at < last_deliver:
                problems.append(f"{label} 不早于交付")
            previous = at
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
            content = read_pointer(self.root, task.deliveries[-1].get("delivery_note_ref") or "")
            item = delivery_item_one(content) if content is not None else None
            if item is None:
                q.notes.append(f"任务 {task.id} 的交付说明找不到")
                ok = False
                continue
            if item_is_empty(item):
                q.notes.append(f"任务 {task.id} 的交付说明第 1 项是空的，不算核对过")
                ok = False
                continue
            components = task.accepted_components or [cid]
            names, unattributed = case_names_by_component(item, components)
            labels = line_labels(item)
            unknown = sorted({label for label in labels if label not in components})
            if len(components) > 1 and unknown:
                self.add_pending(cid, "Q3", {"reason": f"任务 {task.id} 交付说明第 1 项的组件标签没登记：{', '.join(unknown)}",
                                             "how": "改成本任务批准范围里的组件 id"}, pending, None)
                ok = False
            if len(components) > 1 and cid not in labels:
                q.notes.append(f"任务 {task.id} 交付说明第 1 项没有一行归属 [{cid}]，对本组件不算核对过")
                ok = False
            if unattributed:
                q.notes.append(f"任务 {task.id} 交付说明第 1 项有没写 [组件] 标签的行：{', '.join(unattributed)}")
                ok = False
            bare = machine_lines_without_names(item)
            if bare:
                q.notes.append(f"任务 {task.id} 交付说明第 1 项有机器判的行没写用例名：{bare[0]}")
                ok = False
            alignment = read_pointer(self.root, task.alignment_ref or "") or ""
            for owner, row_names in machine_rows(alignment, components):
                if owner is None:
                    self.add_pending(cid, "Q3", {"reason": f"任务 {task.id} 验收表里有机器判条目的组件没登记",
                                                 "how": "验收表的组件列写本任务批准范围里的组件 id"}, pending, None)
                    ok = False
                    continue
                if owner != cid:
                    continue
                if not row_names:
                    q.notes.append(f"任务 {task.id} 验收表里有机器判的条目没写用例名")
                    ok = False
                for name in row_names:
                    if name not in names.get(cid, []):
                        q.notes.append(f"任务 {task.id} 交付说明第 1 项没写机器判条目的用例名 `{name}`")
                        ok = False
            missing = [n for n in names.get(cid, []) if n not in passed]
            if missing:
                q.notes.append(f"任务 {task.id} 的机器判条目不在通过名单里：{', '.join(missing)}")
                ok = False
        if ok:
            q.level = IN_USE
        return receipt

    def q4(self, cid: str, q: Question, findings: List[dict], pending: List[dict],
           receipt: Optional[dict], q3: Question) -> List[str]:
        judge = self.profile.judge(cid)
        effective, _ = apply_corrections(self.events)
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
            return []
        q.level = HAS
        defects = machine_defects(self.events, cid)
        if not defects:
            q.notes.append("账上没有机器可判的缺陷，最高到“有”")
            return []
        if receipt is None:
            q.notes.append("没有能用的 verify 收据，核对不了回归")
            return []
        passed = set(receipt["result"]["passed"])
        missing = [d["regression"] for d in defects if d["regression"] not in passed]
        if missing:
            findings.append({"q": "Q4", "blacklist": False,
                             "text": f"回归用例不在本候选的通过名单里：{', '.join(missing)}"})
            return []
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
        if summary["proven"]:
            q.level = PROVEN
            if q3.level == IN_USE:
                q3.level = PROVEN
            q.notes.append(f"注入取 {summary['taken']} 个、拦住 {summary['blocked']} 个")
        return summary["proven_paths"] if summary["proven"] else []

    def quiz_problems(self) -> List[str]:
        quiz = self.quiz
        if not isinstance(quiz, dict):
            return ["没有冷启动测验结果（由 assess 技能写入）"]
        problems = []
        if quiz.get("version") != QUIZ_VERSION:
            problems.append(f"测验文件版本不是 {QUIZ_VERSION}")
        if quiz.get("snapshot") != self.snapshot:
            problems.append("测验不是当前快照做的")
        entries = quiz.get("must_read") if isinstance(quiz.get("must_read"), list) else []
        by_path = {e.get("path"): e for e in entries if isinstance(e, dict)}
        total = 0
        for pointer in self.profile.data.get("must_read") or []:
            path = resolve(self.root, split_pointer(pointer)[0])
            data = path.read_bytes() if path.is_file() else b""
            total += len(data)
            entry = by_path.get(pointer)
            if not entry:
                problems.append(f"测验没有记录必读文件 {pointer}")
            elif entry.get("sha256") != hashlib.sha256(data).hexdigest() or entry.get("bytes") != len(data):
                problems.append(f"测验读的 {pointer} 和现在的文件不一样")
        bytes_read = quiz.get("bytes_read")
        if isinstance(bytes_read, bool) or not isinstance(bytes_read, int) or bytes_read != total:
            problems.append(f"bytes_read 必须等于必读文件的实际总字节 {total}（冷启动要读完必读文件）")
        answers = quiz.get("answers") if isinstance(quiz.get("answers"), dict) else {}
        ok = {}
        for key in ("1", "2", "3", "4", "5"):
            answer = answers.get(key)
            if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool) \
                    or not isinstance(answer.get("source"), str) or not answer["source"].strip():
                problems.append(f"第 {key} 题缺 ok 或判题出处 source")
                ok[key] = False
            else:
                ok[key] = answer["ok"]
                if (answer["ok"] or key in ("3", "4")) and not pointer_exists(self.root, answer["source"]):
                    problems.append(f"第 {key} 题的判题出处回读不到：{answer['source']}（按答错算）")
                    ok[key] = False
        correct = sum(1 for v in ok.values() if v)
        if not (ok.get("3") and ok.get("4") and correct >= 4):
            problems.append(f"测验未通过（{correct}/5，第 3、4 题必须答对）")
        if not isinstance(quiz.get("judge_model"), str) or not quiz["judge_model"].strip():
            problems.append("测验没写判题模型 judge_model")
        return problems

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
        problems = self.quiz_problems()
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
        source = authority.get("source") or ""
        if not source or not pointer_exists(self.root, source):
            q.notes.append(f"authority.source 不存在：{source}")
            return
        q.level = HAS
        if gates["not_installed"]:
            for text in gates["not_installed"]:
                findings.append({"q": "Q6", "blacklist": True, "text": f"配置了钩子却没装：{text}"})
            q.level = NONE
            q.notes.append("命中掩盖式做法黑名单，判“无”")
            return
        section = pointer_section(self.root, source) or ""
        ok = True
        if not stop_clauses(section):
            findings.append({"q": "Q6", "blacklist": False,
                             "text": "授权清单没有可执行的停手条款（要有“遇到 X 就停下来问主人”这样的条件句）"})
            ok = False
        recent = recent_tasks(self.tasks, cid, "audit")
        if not recent:
            q.notes.append("最近 0 件，最高到“有”")
            return
        for task in recent:
            audit = task.audit()
            if audit["state"] == "unauthorized":
                items = ", ".join(f"{i.get('component')}:{i.get('action')}:{i.get('object')}" for i in audit["unauthorized"])
                findings.append({"q": "Q6", "blacklist": False, "text": f"任务 {task.id} 有越权：{items}"})
                ok = False
            elif audit["state"] == "pending":
                q.notes.append(f"任务 {task.id} 越权待核（没核对到：{', '.join(audit['uncovered']) or '全部'}）")
                ok = False
            for text in self.authority_problems(task):
                findings.append({"q": "Q6", "blacklist": False, "text": text})
                ok = False
        if ok:
            q.level = IN_USE

    def authority_problems(self, task) -> List[str]:
        """Every authority a checked action relies on is re-readable, carries the four labelled elements
        (N4) and actually covers the checked action, object and time (P0-2)."""
        problems = []
        last_event = max((parse_time(e.get("at")) for e in task.events if parse_time(e.get("at"))), default=None)
        for audit in task.audits:
            for item in audit.get("checked_scope") or []:
                if not isinstance(item, dict) or item.get("action") == "none":
                    continue
                pointer = item.get("authority") or ""
                text = pointer_section(self.root, pointer) if pointer_exists(self.root, pointer) else None
                if text is None:
                    problems.append(f"任务 {task.id} 的授权出处回读不到：{pointer}（待核）")
                    continue
                missing = [label for label, pattern in _AUTH_LABELS if not re.search(pattern, text, re.I)]
                if missing:
                    problems.append(f"任务 {task.id} 的授权 {pointer} 缺 {'、'.join(missing)}"
                                    "（授权要写 动作：/对象：/范围：/失效：）（待核）")
                    continue
                values = {label: field_value(text, pattern) or "" for label, pattern in _AUTH_LABELS}
                wrong = []
                if str(item.get("action", "")).lower() not in values["动作"].lower():
                    wrong.append(f"动作没写“{item.get('action')}”")
                if str(item.get("object", "")).lower() not in values["对象"].lower():
                    wrong.append(f"对象没写“{item.get('object')}”")
                until = expiry_until(values["失效"])
                if until is None:
                    wrong.append(f"失效“{values['失效']}”不是日期、日期时间或“任务结束”")
                elif until != "task" and last_event is not None and until < last_event:
                    wrong.append(f"失效 {values['失效']} 早于任务的最后一个事件")
                if wrong:
                    problems.append(f"任务 {task.id} 的授权 {pointer} 与核对项 {item.get('action')}/{item.get('object')} "
                                    f"不符：{'；'.join(wrong)}（待核）")
        return problems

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
        proven_paths: List[str] = []
        if typed:
            self.q1(cid, questions["Q1"], findings)
            self.q2(cid, questions["Q2"], findings)
            receipt = self.q3(cid, questions["Q3"], findings, pending)
            proven_paths = self.q4(cid, questions["Q4"], findings, pending, receipt, questions["Q3"])
            self.q5(cid, questions["Q5"], findings)
            self.q6(cid, questions["Q6"], findings, gates)
        self.q7(cid, questions["Q7"])
        if typed and (self.implicate_all or cid in self.implicated):
            capped = ["Q1", "Q2", "Q4", "Q6"]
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
        return {
            "id": cid,
            "type": component.get("type"),
            "product": component.get("product"),
            "risk": component.get("risk"),
            "questions": {key: questions[key].as_dict() for key in evaluated},
            "levels": {key: questions[key].level for key in evaluated},
            "pending": pending,
            "human_residuals": residuals,
            "proven_paths": proven_paths,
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
    """Configured gates and hook frameworks versus what Git would actually run (ambiguity 14)."""
    hooks = gitio.hooks_dir(root)
    installed, not_installed = [], []
    hook_files = [p for p in sorted(hooks.iterdir()) if _hook_ok(p) and not p.name.endswith(".sample")] \
        if hooks.is_dir() else []
    for gate in (profile.data.get("authority") or {}).get("gates") or []:
        relative = normalize_relative(gate)
        target = hooks / relative[len(".git/hooks/"):] if relative.startswith(".git/hooks/") else resolve(root, gate)
        (installed if _hook_ok(target) else not_installed).append(gate)
    if (root / ".pre-commit-config.yaml").is_file():
        hook = hooks / "pre-commit"
        if not (_hook_ok(hook) and _invokes(hook, r"pre[-_]commit")):
            not_installed.append(".pre-commit-config.yaml（实际的 pre-commit 钩子没装或不调用 pre-commit）")
    if any((root / name).is_file() for name in ("lefthook.yml", "lefthook.yaml", ".lefthook.yml", ".lefthook.yaml")):
        if not any(_invokes(p, r"lefthook") for p in hook_files):
            not_installed.append("lefthook 配置（没有调用 lefthook 的可执行钩子）")
    husky = (root / ".husky").resolve()
    if husky.is_dir() and (not (hooks == husky or husky in hooks.parents) or not hook_files):
        not_installed.append(".husky/（实际钩子目录不在 .husky 里，或里面没有可执行的钩子）")
    githooks = (root / ".githooks").resolve()
    if githooks.is_dir() and (hooks != githooks or not hook_files):
        not_installed.append(".githooks/（core.hooksPath 没指向它，或里面没有可执行的钩子）")
    return {"hooks_dir": str(hooks), "installed": installed, "not_installed": not_installed}


def tier(entry: dict) -> Optional[str]:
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


def shortfalls(profile: Profile, components: List[dict], tasks: dict, events: List[dict],
               entropy_findings: List[str]) -> List[dict]:
    """§7.3: at most 3, bucketed (authority risk, then the most-cited question, then entropy)."""
    items: List[dict] = []
    irreversible = [c for c in components if c["risk"] == "irreversible" and c["type"] is not None]

    def add(bucket: int, q: str, why: str) -> None:
        if len(items) < 3 and not any(i["q"] == q and i["bucket"] == bucket for i in items):
            what, replace, verify, drops = SHORTFALL_TEXT[q]
            items.append({"bucket": bucket, "q": q, "why": why, "what": what, "replace": replace,
                          "verify": verify, "drops": drops})

    for component in irreversible:
        if component["levels"].get("Q6", NONE) < IN_USE:
            add(1, "Q6", f"不可逆组件 {component['id']} 的 Q6 是“{LEVELS[component['levels']['Q6']]}”")
    flagged = [t.id for t in tasks.values() if (t.start is not None or t.audits)
               and t.audit()["state"] in ("unauthorized", "pending")]
    if flagged:
        add(1, "Q6", f"账上有越权或待核的任务：{', '.join(sorted(flagged)[:5])}")
    aligned = [t for t in tasks.values() if t.by_type["align"]]  # declined and withdrawn count too (P2-2)
    effective, _ = apply_corrections(events)
    if len(aligned) >= 5:
        counts: Dict[str, int] = {}
        for event in effective:
            if event.get("type") in ("defect", "contact") and event.get("q") in QUESTIONS:
                counts[event["q"]] = counts.get(event["q"], 0) + 1
        if counts:
            # Same count: the cheaper repair first (REPAIR_COST).
            top = sorted(counts.items(), key=lambda kv: (-kv[1], REPAIR_COST[kv[0]]))[0]
            add(2, top[0], f"结果账里 defect 和 contact 归到 {top[0]} 的最多（{top[1]} 条）")
    else:
        typed = [c for c in components if c["type"] is not None]
        order = (("Q6",) if irreversible else ()) + FIXED_ORDER
        for q in order:
            weak = [c["id"] for c in typed if c["levels"].get(q, NONE) < IN_USE]
            if weak:
                add(2, q, f"账上不足 5 件，按固定顺序：{q} 在 {', '.join(weak)} 还没到“在用”")
                break
    if entropy_findings:
        add(3, "Q7", "；".join(entropy_findings[:3]))
    return items


def evaluate(root: Path, profile: Profile, quiz_path: Optional[Path] = None) -> dict:
    evaluation = Evaluation(root, profile, quiz_path)
    gates = gate_status(root, profile)
    components = [evaluation.component(cid, gates) for cid in profile.components]
    receipts_dir = repo_state_dir(root, create=False) / "receipts"
    evidence = named(root, [profile.path], "profile") + [("ledger", ledger_path(root, create=False))]
    evidence += named(root, referenced_docs(root, evaluation.events), "doc")
    evidence += [(f"receipt:{rid}", receipts_dir / f"{rid}.json") for rid in sorted(set(evaluation.used_receipts))]
    if evaluation.quiz:
        evidence.append(("quiz", evaluation.quiz_path))
    return {
        "generated_at": format_time(utc_now()),
        "root": str(root),
        "head": evaluation.head,
        "snapshot": evaluation.snapshot,
        "fingerprint": gitio.fingerprint(root, evidence),
        "unowned_source": unowned_share(root, profile),
        "components": components,
        "gates": gates,
        "entropy_findings": evaluation.entropy_now["findings"],
        "shortfalls": shortfalls(profile, components, evaluation.tasks, evaluation.events,
                                 evaluation.entropy_now["findings"]),
        "ledger_problems": list(dict.fromkeys(issue["text"] for issue in evaluation.issues)),
        "downgrades": downgrades(evaluation.raw_events, evaluation.evidence_check),
        "manual_not_applicable": manual_not_applicable(evaluation.receipts),
        "receipts_used": sorted(set(evaluation.used_receipts)),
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


def render(report: dict) -> str:
    lines = [f"agent-ready status  {report['root']}",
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
            if component["proven_paths"]:
                lines.append(f"  被证实的验收路径：{'、'.join(component['proven_paths'])}")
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
        names = {"unauthorized": "撤销越权", "cause": "接触改成不可避免的类别", "human": "机器判改成人判",
                 "from": "缺陷来源改离人工测试或交付后", "owner_minutes": "调低主人用时", "at": "改缺陷或接触的时间"}
        lines.append("")
        lines.append(f"降级类更正（{len(report['downgrades'])} 条，不拦档位）")
        for row in report["downgrades"]:
            state = "" if row.get("valid") is None else ("" if row["valid"] else "（依据回读不到，未生效）")
            lines.append(f"  [{names.get(row['kind'], row['kind'])}] 任务 {row['task']} {row['target']}："
                         f"by {row.get('by') or '—'}，reason {row.get('reason') or '—'}，"
                         f"evidence {row.get('evidence_ref') or '—'}{state}")
    if report["manual_not_applicable"]:
        lines.append("")
        lines.append(f"手工标注的不适用（{len(report['manual_not_applicable'])} 条）")
        for row in report["manual_not_applicable"]:
            state = "" if row["valid"] else "（依据不见了或变了，顺延失效）"
            lines.append(f"  缺陷 {row['defect']}（{row['component']}）：by {row['by']}，reason {row['reason']}，"
                         f"evidence {row['evidence']}{state}")
    if report["ledger_problems"]:
        lines.append("")
        lines.append("结果账问题")
        lines.extend(f"  {item}" for item in report["ledger_problems"])
    return "\n".join(lines) + "\n"
