"""Seven-question states from machine evidence (SPEC §2.3), tiers for pilot data only (§2.4)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, Optional

from . import entropy as entropy_mod
from . import gitio
from .docs import approval, case_names_by_component, cites_any, delivery_item_one, pointer_exists, read_pointer
from .ledger import apply_corrections, fold, ledger_path, read_events, recent_tasks
from .profile import Profile, normalize_relative, resolve, split_pointer
from .state import atomic_write, format_time, json_text, new_id, parse_time, read_json, repo_state_dir, utc_now
from .verify import injection_summary, judge_configured, judge_key, load_receipts, machine_defects

LEVELS = ("无", "有", "在用", "被证实")
NONE, HAS, IN_USE, PROVEN = range(4)
QUESTIONS = ("Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7")
BLOCKING_DELIVERIES = 5
_STOP = re.compile(r"停手|stop[ -]?conditions?", re.I)


class Question:
    def __init__(self) -> None:
        self.level = NONE
        self.notes: List[str] = []

    def as_dict(self) -> dict:
        return {"level": LEVELS[self.level], "notes": self.notes}


class Evaluation:
    def __init__(self, root: Path, profile: Profile, quiz_path: Optional[Path] = None):
        self.root = root
        self.profile = profile
        self.head = gitio.head(root)
        self.events = read_events(ledger_path(root, create=False))
        self.tasks, self.fold_problems = fold(self.events)
        self.receipts = load_receipts(root)
        self.entropy_now = entropy_mod.measure(root, profile)
        self.entropy_ran = entropy_mod.latest(root)
        self.quiz_path = quiz_path or (repo_state_dir(root, create=False) / "quiz.json")
        self.quiz = read_json(self.quiz_path) if self.quiz_path.is_file() else None
        self.used_receipts: List[str] = []

    # ------------------------------------------------------------ helpers
    def current_receipt(self, cid: str) -> Optional[dict]:
        key = judge_key(self.profile.judge(cid) or {})
        matches = [r for r in self.receipts if r.get("kind") == "verify" and r.get("component") == cid
                   and r.get("commit") == self.head and r.get("judge_key") == key]
        return matches[-1] if matches else None

    def pending_since(self, cid: str, kind: str, reason: str) -> Optional[str]:
        """Start of the current unbroken run of pending receipts with this reason."""
        since = None
        for receipt in self.receipts:
            if receipt.get("component") != cid or receipt.get("kind") != kind:
                continue
            pending = receipt.get("pending") or {}
            if receipt.get("outcome") == "pending" and pending.get("reason") == reason:
                since = since or receipt.get("created_at")
            elif receipt.get("outcome") != "not-applicable":
                since = None
        return since

    def deliveries_since(self, cid: str, since: Optional[str]) -> int:
        start = parse_time(since) if since else None
        if start is None:
            return 0
        return sum(1 for t in self.tasks.values() if cid in t.touched_components
                   and t.first_delivered_at and t.first_delivered_at >= start)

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
        recent = recent_tasks(self.tasks, cid, non_inline=True)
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
                q.notes.append(f"任务 {task.id} 引用的约束不存在：{', '.join(broken)}")
                ok = False
            elif not cited:
                q.notes.append(f"任务 {task.id} 的对齐单没有引用现行约束")
                ok = False
        if ok:
            q.level = IN_USE

    def q2(self, cid: str, q: Question, findings: List[dict]) -> None:
        records = self.profile.data.get("alignment_records") or ""
        if not records or not resolve(self.root, split_pointer(records)[0]).exists():
            q.notes.append(f"alignment_records 不存在：{records}")
            return
        q.level = HAS
        recent = recent_tasks(self.tasks, cid, non_inline=True)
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
            if not found or not found["time"] or not found["source"]:
                q.notes.append(f"任务 {task.id} 的对齐单没有可回读的批准（时间和出处）")
                ok = False
            elif start_at and found["time"] > start_at:
                q.notes.append(f"任务 {task.id} 的批准晚于开工")
                ok = False
        if ok:
            q.level = IN_USE

    def q3(self, cid: str, q: Question, findings: List[dict], pending: List[dict]) -> Optional[dict]:
        judge = self.profile.judge(cid)
        if not judge_configured(judge):
            q.notes.append("没有机器裁判")
            return None
        q.level = HAS
        receipt = self.current_receipt(cid)
        if receipt is None:
            older = [r for r in self.receipts if r.get("kind") == "verify" and r.get("component") == cid]
            q.notes.append("当前候选没有 verify 收据" + ("（只有旧提交或旧裁判配置的）" if older else ""))
            return None
        self.used_receipts.append(receipt["id"])
        for finding in receipt.get("findings") or []:
            if finding.get("q") == "Q3" and not finding.get("text", "").startswith("待证"):
                findings.append(dict(finding, receipt=receipt["id"]))
        if receipt.get("outcome") == "pending":
            self.add_pending(cid, "Q3", "verify", receipt, pending)
            return None
        if any(f.get("blacklist") for f in receipt.get("findings") or []):
            q.level = NONE
            q.notes.append("命中掩盖式做法黑名单，判“无”")
            return None
        if receipt.get("outcome") != "ran":
            return None
        passed = (receipt.get("result") or {}).get("passed", [])
        ok = True
        for task in recent_tasks(self.tasks, cid, non_inline=True):
            if not task.deliveries:
                continue
            content = read_pointer(self.root, task.deliveries[-1].get("delivery_note_ref") or "")
            item = delivery_item_one(content) if content is not None else None
            if item is None:
                q.notes.append(f"任务 {task.id} 的交付说明找不到")
                ok = False
                continue
            names, unattributed = case_names_by_component(item, task.accepted_components or [cid])
            if unattributed:
                q.notes.append(f"任务 {task.id} 交付说明第 1 项有未注明组件的用例：{', '.join(unattributed)}")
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
        if receipt is None or receipt.get("outcome") != "ran":
            q.notes.append("当前候选没有跑通的 verify 收据，核对不了回归")
            return []
        passed = set((receipt.get("result") or {}).get("passed", []))
        missing = [d["regression"] for d in defects if d["regression"] not in passed]
        if missing:
            findings.append({"q": "Q4", "blacklist": False,
                             "text": f"回归用例不在本候选的通过名单里：{', '.join(missing)}"})
            return []
        q.level = IN_USE
        summary = injection_summary(self.root, self.profile, cid, self.events, self.receipts)
        for row in summary["samples"]:
            if row["receipt"]:
                self.used_receipts.append(row["receipt"])
            if row["outcome"] == "not-run":
                q.notes.append(f"注入未做：{row['defect']}（verify --inject {row['defect']}）")
            elif row["outcome"] == "not-blocked":
                findings.append({"q": "Q4", "blacklist": False,
                                 "text": f"注入未拦住 {row['defect']}：{row['reason']}"})
            elif row["outcome"] == "pending":
                latest = next(r for r in self.receipts if r.get("id") == row["receipt"])
                self.add_pending(cid, "Q4", "inject", latest, pending)
        if not summary["samples"]:
            q.notes.append("机器可判缺陷都标了不适用；合成注入 v2.0 第 1 批未实现")
        if summary["proven"]:
            q.level = PROVEN
            if q3.level == IN_USE:
                q3.level = PROVEN
            q.notes.append(f"注入取 {summary['taken']} 个、拦住 {summary['blocked']} 个")
        return summary["proven_paths"] if summary["proven"] else []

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
        quiz = self.quiz
        if not quiz:
            q.notes.append("没有冷启动测验结果（由 assess 技能写入）")
            return
        if quiz.get("head") != self.head:
            q.notes.append("冷启动测验不是当前快照做的")
            return
        if isinstance(quiz.get("components"), list) and cid not in quiz["components"]:
            q.notes.append("冷启动测验没有覆盖本组件")
            return
        answers = quiz.get("answers") if isinstance(quiz.get("answers"), dict) else {}
        correct = sum(1 for key in ("1", "2", "3", "4", "5") if answers.get(key) is True)
        if not (answers.get("3") is True and answers.get("4") is True and correct >= 4):
            q.notes.append(f"冷启动测验未通过（{correct}/5，第 3、4 题必须答对）")
            return
        limit = self.profile.budgets.get("must_read_bytes")
        size = self.entropy_now["must_read"]["bytes"]
        if limit is None or size > limit:
            q.notes.append("必读文件没设体积预算" if limit is None else f"必读体积 {size} 超出预算 {limit}")
            return
        q.level = IN_USE
        q.notes.append(f"测验 {correct}/5（模型判题），读入 {quiz.get('bytes_read')} 字节")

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
        content = read_pointer(self.root, source) or ""
        anchor = split_pointer(source)[1]
        section = _section(content, anchor) if anchor else content
        ok = True
        if not _STOP.search(section):
            q.notes.append("授权清单没写停手条件")
            ok = False
        recent = recent_tasks(self.tasks, cid)
        if not recent:
            q.notes.append("最近 0 件，最高到“有”")
            return
        for task in recent:
            state = task.audit_state()
            if state == "pending":
                q.notes.append(f"任务 {task.id} 越权待核")
                ok = False
            elif state == "unauthorized":
                findings.append({"q": "Q6", "blacklist": False,
                                 "text": f"任务 {task.id} 有越权：{', '.join(task.audits[-1]['unauthorized'])}"})
                ok = False
        if ok:
            q.level = IN_USE

    def q7(self, cid: str, q: Question) -> None:
        if not self.profile.budgets:
            q.notes.append("没设预算")
            return
        q.level = HAS
        if not self.entropy_ran:
            q.notes.append("熵账没跑过（运行 entropy）")
            return
        delivered = [t for t in recent_tasks(self.tasks, cid) if t.deliveries]
        if not delivered:
            q.notes.append("最近没有已交付的任务，最高到“有”")
            return
        lacking = [t.id for t in delivered if not t.deliveries[-1].get("computed")]
        if lacking:
            q.notes.append(f"这些任务的熵增量没有由 CLI 填写：{', '.join(lacking)}")
            return
        q.level = IN_USE

    # ------------------------------------------------------------ assembly
    def add_pending(self, cid: str, q: str, kind: str, receipt: dict, pending: List[dict]) -> None:
        info = receipt.get("pending") or {}
        since = self.pending_since(cid, kind, info.get("reason", ""))
        count = self.deliveries_since(cid, since)
        pending.append({"q": q, "reason": info.get("reason"), "how": info.get("how"), "since": since,
                        "deliveries_since": count, "blocking": count >= BLOCKING_DELIVERIES,
                        "receipt": receipt.get("id")})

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


def _section(content: str, anchor: str) -> str:
    lines = content.splitlines()
    for index, line in enumerate(lines):
        if line.lstrip().startswith("#") and anchor in line:
            level = len(line) - len(line.lstrip("#"))
            body = []
            for following in lines[index + 1:]:
                stripped = following.lstrip()
                if stripped.startswith("#") and len(stripped) - len(stripped.lstrip("#")) <= level:
                    break
                body.append(following)
            return "\n".join(body)
    return content


def gate_status(root: Path, profile: Profile) -> dict:
    """Configured gates and hook frameworks versus what Git would actually run."""
    hooks = gitio.hooks_dir(root)
    hooks_path_config = gitio.text(root, "config", "--get", "core.hooksPath", optional=True) or ""
    installed, not_installed = [], []

    def executable(path: Path) -> bool:
        return path.is_file() and os.access(path, os.X_OK)

    for gate in (profile.data.get("authority") or {}).get("gates") or []:
        relative = normalize_relative(gate)
        if relative.startswith(".git/hooks/"):
            ok = executable(hooks / relative[len(".git/hooks/"):])
        else:
            ok = resolve(root, gate).exists()
        (installed if ok else not_installed).append(gate)
    if (root / ".pre-commit-config.yaml").is_file() and not executable(hooks / "pre-commit"):
        not_installed.append(".pre-commit-config.yaml（pre-commit 钩子）")
    if any((root / name).is_file() for name in ("lefthook.yml", "lefthook.yaml", ".lefthook.yml", ".lefthook.yaml")):
        found = hooks.is_dir() and any("lefthook" in p.read_text(errors="replace") for p in hooks.iterdir()
                                       if executable(p))
        if not found:
            not_installed.append("lefthook 配置")
    if (root / ".husky").is_dir() and ".husky" not in hooks_path_config:
        not_installed.append(".husky/（core.hooksPath 没指向它）")
    if (root / ".githooks").is_dir() and normalize_relative(hooks_path_config) != ".githooks":
        not_installed.append(".githooks/（core.hooksPath 没指向它）")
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
    files = [f for f in gitio.tracked_files(root) if not f.startswith(".agent-ready/")]
    unowned = [f for f in files if profile.owner(f) is None]
    return {"tracked": len(files), "unowned": len(unowned),
            "percent": round(100.0 * len(unowned) / len(files), 1) if files else 0.0,
            "examples": unowned[:10]}


def evaluate(root: Path, profile: Profile, quiz_path: Optional[Path] = None) -> dict:
    evaluation = Evaluation(root, profile, quiz_path)
    gates = gate_status(root, profile)
    components = [evaluation.component(cid, gates) for cid in profile.components]
    evidence = [profile.path, ledger_path(root, create=False)]
    receipts_dir = repo_state_dir(root, create=False) / "receipts"
    evidence += [receipts_dir / f"{rid}.json" for rid in sorted(set(evaluation.used_receipts))]
    if evaluation.quiz:
        evidence.append(evaluation.quiz_path)
    report = {
        "generated_at": format_time(utc_now()),
        "root": str(root),
        "head": evaluation.head,
        "fingerprint": gitio.fingerprint(root, evidence),
        "unowned_source": unowned_share(root, profile),
        "components": components,
        "gates": gates,
        "entropy_findings": evaluation.entropy_now["findings"],
        "ledger_problems": evaluation.fold_problems,
        "receipts_used": sorted(set(evaluation.used_receipts)),
    }
    return report


def write_pilot(root: Path, report: dict) -> Path:
    """Tiers go to the pilot data file only, never into the report (SPEC §2.4)."""
    directory = repo_state_dir(root) / "pilot"
    directory.mkdir(parents=True, exist_ok=True)
    record = {
        "id": new_id("pl-"),
        "generated_at": report["generated_at"],
        "head": report["head"],
        "fingerprint": report["fingerprint"],
        "components": [{"id": c["id"], "levels": {k: LEVELS[v] for k, v in c["levels"].items()},
                        "pending": len(c["pending"]), "tier": tier(c)} for c in report["components"]],
    }
    path = directory / f"{record['id']}.json"
    atomic_write(path, json_text(record))
    return path


def public_report(report: dict) -> dict:
    """Report without numeric levels (states are shown as words)."""
    result = dict(report)
    result["components"] = [{k: v for k, v in c.items() if k != "levels"} for c in report["components"]]
    return result


def render(report: dict) -> str:
    lines = [f"agent-ready status  {report['root']}",
             f"HEAD {str(report['head'])[:12]}  快照指纹 {report['fingerprint'][:16]}"]
    share = report["unowned_source"]
    lines.append(f"无归属的已跟踪文件：{share['unowned']}/{share['tracked']}（{share['percent']}%）")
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
    if report["entropy_findings"]:
        lines.append("")
        lines.append("熵账发现（Q7）")
        lines.extend(f"  {item}" for item in report["entropy_findings"])
    if report["ledger_problems"]:
        lines.append("")
        lines.append("结果账问题")
        lines.extend(f"  {item}" for item in report["ledger_problems"])
    return "\n".join(lines) + "\n"

