"""agent-ready v2 CLI: init / validate / verify / entropy / record / status (SPEC §7.1)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__, authority, gitio
from . import entropy as entropy_mod
from . import gaps as gaps_mod
from . import ledger, scaffold, status as status_mod, verify as verify_mod
from .errors import AgentReadyError
from .profile import DEFAULT_TIER, PROFILE_RELATIVE, load_profile, profile_path, profile_path_problems, validate_profile_data
from .state import ensure_outside, json_text, read_json, write_file


def _components_arg(values: Optional[List[str]]) -> Optional[List[str]]:
    if values is None:
        return None
    items: List[str] = []
    for value in values:
        items.extend(part.strip() for part in value.split(",") if part.strip())
    return items


def _print_json(value) -> None:
    sys.stdout.write(json_text(value))


# ---------------------------------------------------------------- commands

def cmd_init(args) -> int:
    root = gitio.repo_root(args.repo)
    path = scaffold.write_draft(root)
    data = read_json(path)
    todos = validate_profile_data(data)
    print(f"已起草 {path}（未生效：主人确认并去掉全部 TODO 后，用 validate 核对）")
    for item in todos:
        print(f"  {item}")
    return 0


SAFE_IN_COPY_CHECKLIST = ("核对清单：① 裁判和 setup_cmd 只读写副本目录和它自己的临时目录；② 不联网，或只访问你同意的地址；"
                          "③ 不推送、不发布、不改远端；④ 不碰真实设备、用户数据和付费资源。")


def cmd_validate(args) -> int:
    root = gitio.repo_root(args.repo)
    path = profile_path(root)
    if not path.is_file():
        print(f"没有 {PROFILE_RELATIVE}；先运行 init 起草", file=sys.stderr)
        return 1
    data = read_json(path)
    problems = [f"profile: {item}" for item in validate_profile_data(data)]
    if not problems:
        problems = [f"profile: {item}" for item in profile_path_problems(root, data)]
    warnings: List[str] = []
    if not problems:
        profile = load_profile(root)
        events = ledger.read_events(ledger.ledger_path(root, create=False))
        problems.extend(f"ledger: {item}" for item in ledger.validate_ledger(events, profile, root))
        for cid in profile.components:
            for tier in profile.tier_names(cid):
                for item in verify_mod.judge_inputs(profile.judge(cid, tier)):
                    if gitio.head(root) and gitio.object_id(root, "HEAD", item) is None:
                        problems.append(f"profile: components[{cid}] 裁判层 {tier} 的 judge.inputs 路径在 HEAD 里不存在：{item}")
        for cid in profile.components:
            for tier in profile.tier_names(cid):
                tier_judge = profile.judge(cid, tier)
                if verify_mod.judge_configured(tier_judge) and (tier_judge or {}).get("safe_in_copy") is not True:
                    layer = "" if tier == DEFAULT_TIER else f" 裁判层 {tier}"
                    warnings.append(f"组件 {cid}{layer} 的 judge.safe_in_copy 不是 true，verify 会拒跑。"
                                    f"{SAFE_IN_COPY_CHECKLIST}都确认了再改成 true")
        for cid, component in profile.components.items():
            for tier in profile.tier_names(cid):
                inputs = verify_mod.judge_inputs(profile.judge(cid, tier))
                uncovered = verify_mod.uncovered_paths(component["paths"], inputs)
                if inputs and uncovered:
                    layer = "" if tier == DEFAULT_TIER else f" 裁判层 {tier}"
                    warnings.append(f"组件 {cid}{layer} 登记了 judge.inputs，但没覆盖组件自己的路径 {', '.join(uncovered)}："
                                    "改这些路径不会让这一层的收据失效。要它们参与判断，就把它们加进 inputs"
                                    "（符号链接只哈希链接本身，不跟进去）")
        tracked = gitio.tracked_files(root)
        for cid, component in profile.components.items():
            for item in component["paths"]:
                prefix = item.rstrip("/")
                if prefix not in ("", ".") and not any(f == prefix or f.startswith(prefix + "/") for f in tracked):
                    warnings.append(f"组件 {cid} 的路径 {item} 下没有已跟踪文件")
        share = status_mod.unowned_share(root, profile)
        print(f"无归属的源码文件：{share['unowned']}/{share['source_files']}（{share['percent']}%，{share['basis']}）")
        print(f"结果账：{len(events)} 条事件，{ledger.ledger_path(root, create=False)}")
    for item in warnings:
        print(f"提醒：{item}")
    for item in problems:
        print(f"错误：{item}")
    print("validate: " + ("通过" if not problems else f"{len(problems)} 个问题"))
    return 0 if not problems else 1


def cmd_verify(args) -> int:
    root = gitio.repo_root(args.repo)
    profile = load_profile(root)
    work_root = Path(args.copy_root) if args.copy_root else None
    if args.tier is not None and args.inject:
        raise AgentReadyError("--tier 不能和 --inject 一起用（注入只用默认层）")
    if args.inject:
        receipt = verify_mod.inject(root, profile, args.inject, not_applicable=args.not_applicable,
                                    evidence=args.evidence, by=args.by, work_root=work_root)
        if args.json:
            _print_json(receipt)
        else:
            summary = receipt["summary"]
            print(f"注入 {receipt['defect']}（组件 {receipt['component']}，用例 `{receipt['case']}`）：{receipt['outcome']}")
            print(f"  原因：{receipt.get('reason')}")
            print(f"  本组件取样：取了 {summary['taken']} 个，拦住 {summary['blocked']} 个，"
                  f"验过的路径：{'、'.join(summary['proven_paths']) or '无'}")
            for item in receipt.get("pending") or []:
                print(f"  待证：{item['reason']} — {item['how']}")
            for finding in receipt.get("findings") or []:
                print(f"  发现 {finding['q']}：{finding['text']}")
            print(f"  收据：{receipt['id']}")
        if not receipt.get("cleanup_ok", True):
            return 3
        return 0 if receipt["outcome"] in ("blocked", "not-applicable") else 1
    wanted = _components_arg(args.component)
    unknown = [cid for cid in wanted or [] if cid not in profile.components]
    if unknown:
        raise AgentReadyError(f"profile 里没有组件：{', '.join(unknown)}（什么都没跑）")
    tier = args.tier if args.tier is not None else DEFAULT_TIER
    if args.tier is not None:
        if not wanted or len(wanted) != 1:
            raise AgentReadyError("--tier 要配合正好一个 --component 使用（什么都没跑）")
        if tier not in profile.tier_names(wanted[0]):
            raise AgentReadyError(verify_mod.unknown_tier_message(profile, wanted[0], tier))
    receipts = []
    for cid, component in profile.components.items():
        if wanted and cid not in wanted:
            continue
        if component.get("type") is None:
            continue
        if not verify_mod.judge_configured(profile.judge(cid, tier)):
            if not args.json:
                print(f"{cid}：没有可运行的 judge.cmd，Q3 为“无”" if tier == DEFAULT_TIER
                      else f"{cid}：裁判层 {tier} 没有可运行的 judge.cmd")
            continue
        receipts.append(verify_mod.verify_component(root, profile, cid, work_root=work_root, tier=tier))
    if args.json:
        _print_json(receipts)
    else:
        status_words = {"not-run": "裁判没跑", "exec-failed": "执行失败",
                        "parse-failed": "解析失败", "ran": "跑通", "deferred": "延后，待重跑"}
        for receipt in receipts:
            passed = len((receipt.get("result") or {}).get("passed", []))
            js = receipt.get("judge_status")
            tag = f"（{status_words.get(js, js)}）" if js else ""
            layer = "" if receipt.get("tier", DEFAULT_TIER) == DEFAULT_TIER else f"（裁判层 {receipt['tier']}）"
            line = f"{receipt['component']}{layer}：{receipt['outcome']}{tag}，通过 {passed} 个用例"
            if receipt.get("run"):
                line += f"，耗时 {receipt['run']['elapsed_s']} 秒"
            print(line + f"（收据 {receipt['id']}）")
            for word, found in (receipt.get("programs") or {}).items():
                print(f"  裁判用的程序：{word} → {found or '在裁判的 PATH 里找不到（要用 venv 就写 .venv/bin/python，或把 PATH 写进 judge.env）'}")
            for item in receipt.get("pending") or []:
                print(f"  待证：{item['reason']} — {item['how']}")
            for finding in receipt.get("findings") or []:
                tag = "（黑名单）" if finding.get("blacklist") else ""
                print(f"  发现 {finding['q']}{tag}：{finding['text']}")
            if receipt.get("unrelated_dirty"):
                count = receipt.get("unrelated_dirty_count", len(receipt["unrelated_dirty"]))
                print(f"  无关的未提交改动（不影响结论）：{', '.join(receipt['unrelated_dirty'][:5])}"
                      + (f" 等 {count} 个" if count > 5 else ""))
            for change in (receipt.get("cleanup") or {}).get("environment_changes") or []:
                print(f"  环境变化（不算 Q6）：{change}")
    if any(not (r.get("cleanup") or {"ok": True})["ok"] for r in receipts):
        print("错误：副本清理失败，见收据的 cleanup 字段", file=sys.stderr)
        return 3
    bad = [r for r in receipts if r["outcome"] != "ran" or r.get("pending") or not (r.get("evidence") or {}).get("ok")
           or any(f.get("blacklist") for f in r.get("findings") or [])]
    return 0 if not bad else 1


def cmd_entropy(args) -> int:
    root = gitio.repo_root(args.repo)
    profile = load_profile(root)
    record = entropy_mod.measure(root, profile)
    path = entropy_mod.store(root, record)
    if args.json:
        _print_json(record)
        return 0
    print(f"必读体积：{record['must_read']['bytes']} 字节")
    print(f"未跟踪条目：{record['untracked_entries']}")
    print(f"worktree：{record['worktrees']['linked']}（不含主工作区）")
    branches = record["branches"]
    print(f"分支（相对 {branches['base']}）：已合并 {branches['merged']}，未合并 {branches['unmerged']}")
    for item in record["temp_roots"]:
        if item["exists"]:
            print(f"临时目录 {item['root']}：{item['entries']} 个条目，最老 {item['oldest_days']} 天")
        else:
            print(f"临时目录 {item['root']}：不存在")
    for item in record["findings"]:
        print(f"发现 Q7：{item}")
    print(f"已记入熵账：{path}")
    return 0


def _record_fields(args) -> dict:
    kind = args.record
    if kind == "align":
        fields = {"task": args.task, "components": _components_arg(args.components),
                  "owner_minutes": args.owner_minutes, "outcome": args.outcome}
        if args.difficulty:
            fields["difficulty"] = args.difficulty
        if args.risk:
            fields["risk"] = args.risk
        if args.approval_ref:
            fields["approval_ref"] = args.approval_ref
        if args.approved_at:
            fields["approved_at"] = args.approved_at
        if args.hitl_plan:
            plan = {}
            for item in args.hitl_plan:
                name, sep, count = item.rpartition("=")
                if not sep or not name or not count.isdigit():
                    raise AgentReadyError(f"--hitl-plan 要写成 项目=允许复测次数：{item}")
                plan[name] = int(count)
            fields["hitl_plan"] = plan
        return fields
    if kind == "start":
        return {"task": args.task, "alignment_ref": args.alignment_ref, "base_ref": args.base_ref}
    if kind == "status":
        return {"task": args.task, "status": args.status}
    if kind == "contact":
        fields = {"task": args.task, "components": _components_arg(args.components), "cause": args.cause,
                  "summary": args.summary, "evidence_ref": args.evidence_ref,
                  "answer_source": args.answer_source, "owner_minutes": args.owner_minutes}
        if args.q:
            fields["q"] = args.q
        if args.hitl_item:
            fields["hitl_item"] = args.hitl_item
        return fields
    if kind == "defect":
        fields = {"task": args.task, "path": args.path, "from": args.from_, "q": args.q, "fix": args.fix,
                  "regression": args.regression, "regression_kind": "human" if args.human_residual else "test"}
        if args.component:
            fields["component"] = args.component
        return fields
    if kind == "deliver":
        return {"task": args.task, "delivery_note_ref": args.delivery_note_ref, "head_ref": args.head_ref}
    if kind == "audit":
        scope = []
        for item in args.checked or []:
            parts = [part.strip() for part in item.split("|")]
            if len(parts) == 2 and parts[1] == ledger.NO_ACTION:
                scope.append({"component": parts[0], "action": ledger.NO_ACTION})
            elif len(parts) in (4, 5):
                entry = dict(zip(("component", "action", "object", "authority"), parts[:4]))
                if len(parts) == 5 and parts[4]:
                    entry["at"] = parts[4]  # when the action happened (expiry is checked against it)
                scope.append(entry)
            else:
                raise AgentReadyError(f"--checked 要写成 组件|动作|对象|授权出处[|动作时间]，或 组件|none：{item}")
        unauthorized = []
        for item in args.unauthorized or []:
            parts = [part.strip() for part in item.split("|")]
            if len(parts) != 3:
                raise AgentReadyError(f"--unauthorized 要写成 组件|动作|对象：{item}")
            unauthorized.append(dict(zip(("component", "action", "object"), parts)))
        return {"task": args.task, "auditor": args.auditor, "checked_scope": scope, "unauthorized": unauthorized}
    if kind == "correction":
        updates = {}
        for item in args.set or []:
            key, sep, raw = item.partition("=")
            if not sep or not key:
                raise AgentReadyError(f"--set 要写成 字段=值：{item}")
            try:
                updates[key] = json.loads(raw)
            except json.JSONDecodeError:
                updates[key] = raw
        return {"target": args.target, "fields": updates, "by": args.by, "reason": args.reason,
                "evidence_ref": args.evidence_ref}
    raise AgentReadyError(f"未知事件类型 {kind}")


def cmd_record(args) -> int:
    root = gitio.repo_root(args.repo)
    profile = load_profile(root)
    if args.record == "gaps":  # read-only: no state directory or ledger file is created
        result = gaps_mod.scan(root, profile)
        if args.json:
            _print_json(result)
        else:
            sys.stdout.write(gaps_mod.render(result))
        return 0
    path = ledger.ledger_path(root)
    events = ledger.read_events(path)
    if args.record == "summary":
        tasks, problems = ledger.fold(events, ledger.evidence_checker(root))
        rows = ledger.summary(tasks, authority_check=authority.checker(root))
        lowered = ledger.downgrades(events, ledger.evidence_checker(root))
        if args.json:
            _print_json({"groups": rows, "downgrades": lowered})
        else:
            _print_summary(rows)
            _print_downgrades(lowered)
        for item in problems:
            print(f"结果账问题：{item}", file=sys.stderr if args.json else sys.stdout)
        return 0
    if args.record == "show":
        tasks, problems = ledger.fold(events, ledger.evidence_checker(root))
        task = tasks.get(args.task_id)
        if task is None:
            raise AgentReadyError(f"账上没有任务 {args.task_id}")
        summary = task.summary(authority_check=authority.checker(root))
        if args.json:
            _print_json(summary)
        else:
            _print_task(summary)
        for item in problems:
            print(f"结果账问题：{item}", file=sys.stderr if args.json else sys.stdout)
        return 0
    event = ledger.record(root, profile, args.record, _record_fields(args), ledger.ensure_time(args.at))
    if args.json:
        _print_json(event)
    else:
        print(f"已记 {event['type']} 事件 {event['id']}（{event['at']}）")
        if event["type"] == "deliver" and event.get("computed"):
            computed = event["computed"]
            delta = computed["entropy"]
            print(f"  耗时 {computed['duration_s']} 秒；新增 {delta['added_files']} 个文件 {delta['added_bytes']} 字节，"
                  f"删除 {delta['deleted_files']} 个 {delta['deleted_bytes']} 字节，"
                  f"净留下 {delta['residual_files']} 个 {delta['residual_bytes']} 字节")
    return 0


def _print_task(summary: dict) -> None:
    print(f"任务 {summary['task']}：{summary['state']}" + ("（观察中，至 " + summary["observation_end"] + "）"
                                                          if summary["observing"] else ""))
    print(f"  难度 {summary['difficulty']}，风险 {summary['risk']}，对齐结果 {summary['outcome']}")
    print(f"  验收范围：{', '.join(summary['accepted_components']) or '—'}；"
          f"实际触及：{', '.join(summary['touched_components']) or '—'}")
    print(f"  对齐单：{summary['alignment_ref'] or '—'}")
    contacts = summary["contacts"]
    print(f"  未预约接触 {contacts['unscheduled']}，其中可避免 {contacts['avoidable']}，待裁定 {contacts['undecided']}")
    post = summary["post_delivery_rework"]
    print(f"  缺陷 {len(summary['defects'])} 条；交付后返工：观察期内 {post['in_observation']}，期外 {post['outside_observation']}")
    print(f"  主人分钟（估计）{summary['owner_minutes_estimate']}；越权核对：{summary['audit']}"
          + (f"（未覆盖：{', '.join(summary['audit_uncovered'])}）" if summary["audit_uncovered"] else ""))
    for item in summary["unauthorized"]:
        print(f"  越权：{item.get('component')}｜{item.get('action')}｜{item.get('object')}")
    if summary["computed"]:
        delta = summary["computed"]["entropy"]
        print(f"  耗时 {summary['computed']['duration_s']} 秒；熵增量 新增 {delta['added_files']}/{delta['added_bytes']}B，"
              f"删除 {delta['deleted_files']}/{delta['deleted_bytes']}B，净留下 {delta['residual_files']}/{delta['residual_bytes']}B")
    for change in summary["correction_history"]:
        provenance = "，".join(filter(None, [change.get("by"), change.get("reason"), change.get("evidence_ref")]))
        print(f"  更正 {change['correction']}：{change['target']}.{change['field']} "
              f"{json.dumps(change['old'], ensure_ascii=False)} → {json.dumps(change['new'], ensure_ascii=False)}"
              + (f"（{provenance}）" if provenance else ""))


def _print_downgrades(rows: list) -> None:
    print(f"降级类更正：{len(rows)} 条（不拦档位，单独列出）")
    names = {"unauthorized": "撤销越权", "cause": "接触改成不可避免的类别", "human": "机器判改成人判",
             "from": "缺陷来源改离人工测试或交付后", "owner_minutes": "调低主人用时", "at": "改缺陷或接触的时间"}
    for row in rows:
        print(f"  [{names.get(row['kind'], row['kind'])}] 任务 {row['task']}，{row['target']} 由 {row['correction']} 更正："
              f"{json.dumps(row['old'], ensure_ascii=False)} → {json.dumps(row['new'], ensure_ascii=False)}；"
              f"by {row.get('by') or '—'}，reason {row.get('reason') or '—'}，evidence {row.get('evidence_ref') or '—'}")


def _print_summary(rows: list) -> None:
    for row in rows:
        unscheduled, avoidable, rework = row["unscheduled_contacts"], row["avoidable_contacts"], row["post_delivery_rework"]
        states = "，".join(f"{k} {v}" for k, v in sorted(row["states"].items()))
        print(f"难度 {row['difficulty']} × 风险 {row['risk']}：{row['tasks']} 件（{states}）")
        print(f"  未预约接触 合计 {unscheduled['total']}，非零 {unscheduled['nonzero']} 件，最多 {unscheduled['max']}；"
              f"可避免 合计 {avoidable['total']}，非零 {avoidable['nonzero']} 件，最多 {avoidable['max']}")
        print(f"  alignment-gap {row['alignment_gap']} 次；hitl-retest {row['hitl_retest_rounds']} 轮")
        print(f"  交付后返工 {rework['closed']}（观察中另有 {rework['observing']}，期外 {rework['outside_window']}）；"
              f"主人分钟（估计）{row['owner_minutes_estimate']}")
        print(f"  越权 {row['unauthorized_tasks']} 件，待核 {row['audit_pending_tasks']} 件")


def cmd_status(args) -> int:
    root = gitio.repo_root(args.repo)
    profile = load_profile(root)
    report = status_mod.evaluate(root, profile, Path(args.quiz) if args.quiz else None)
    status_mod.write_pilot(root, report)
    public = status_mod.public_report(report)
    if args.report is not None:
        # Outside every worktree and the shared git dir, written through the checked-directory primitive.
        chosen = Path(args.report) if args.report else Path(report["state_dir"]) / "report.md"
        target = ensure_outside(root, chosen, "报告")
        if target.is_dir():
            raise AgentReadyError(f"报告路径是已存在的目录，请指定文件路径：{target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        write_file(root, target, status_mod.render_markdown(public).encode("utf-8"))
        print(f"报告的确定性部分已写到 {target}", file=sys.stderr)
    if args.json:
        _print_json(public)
    else:
        sys.stdout.write(status_mod.render(public))
    return 0


# ---------------------------------------------------------------- parser

_ARGPARSE_WORDS = (("the following arguments are required: ", "缺少参数："),
                   ("unrecognized arguments: ", "不认识的参数："),
                   ("invalid choice: ", "取值不对："),
                   ("(choose from ", "（可选："),
                   ("expected one argument", "后面要跟一个值"),
                   ("argument ", "参数 "),
                   ("invalid int value: ", "要写整数："))


class ChineseParser(argparse.ArgumentParser):
    """argparse with its usage errors in Chinese (SPEC §7.5 item 6); exit code 2 as before."""

    def error(self, message):  # type: ignore[override]
        for english, chinese in _ARGPARSE_WORDS:
            message = message.replace(english, chinese)
        self.print_usage(sys.stderr)
        self.exit(2, f"错误：{message}（{self.prog} --help 看用法）\n")


def parser() -> argparse.ArgumentParser:
    common = ChineseParser(add_help=False)
    common.add_argument("--repo", default=".", help="目标仓库（默认当前目录）")
    common.add_argument("--json", action="store_true", help="输出 JSON")
    main = ChineseParser(prog="agent-ready", description="agent-ready v2（试点版）")
    main.add_argument("--version", action="version", version=f"agent-ready {__version__}")
    sub = main.add_subparsers(dest="command", required=True)

    sub.add_parser("init", parents=[common], help="起草 .agent-ready/profile.json（不覆盖）").set_defaults(func=cmd_init)
    sub.add_parser("validate", parents=[common], help="校验 profile 和结果账").set_defaults(func=cmd_validate)

    verify = sub.add_parser("verify", parents=[common], help="在副本里跑裁判并签发收据；--inject 做注入测试")
    verify.add_argument("--component", action="append", help="只跑这些组件（可重复或逗号分隔）")
    verify.add_argument("--inject", metavar="DEFECT_EVENT_ID", help="注入测试：造出这条缺陷修复前的产品")
    verify.add_argument("--not-applicable", metavar="REASON", help="配合 --inject：评估方标注这个样本不适用（接口确实不兼容）")
    verify.add_argument("--evidence", metavar="PATH", help="配合 --not-applicable：能回读的证据文件（必填）")
    verify.add_argument("--by", help="配合 --not-applicable：谁做的这个判定（必填）")
    verify.add_argument("--copy-root", help="副本放在哪个目录下（默认系统临时目录，必须在仓库外）")
    verify.add_argument("--tier", help="只跑这个裁判层（judge.tiers 里登记的层名；默认层叫 default），要配合一个 --component")
    verify.set_defaults(func=cmd_verify)

    sub.add_parser("entropy", parents=[common], help="熵账（确定性的项）").set_defaults(func=cmd_entropy)

    status = sub.add_parser("status", parents=[common], help="按机器证据算每个组件的七问状态")
    status.add_argument("--quiz", help="冷启动测验结果文件（assess 技能写；默认取状态目录下的 quiz.json）")
    status.add_argument("--report", metavar="PATH", nargs="?", const="",
                        help="把确定性部分写成固定格式的 Markdown（必须在仓库外；不给路径就写到 <状态目录>/report.md）")
    status.set_defaults(func=cmd_status)

    record = sub.add_parser("record", help="结果账：追加事件或查看折叠后的任务")
    events = record.add_subparsers(dest="record", required=True)

    def event_parser(name: str, help_text: str) -> argparse.ArgumentParser:
        item = events.add_parser(name, parents=[common], help=help_text)
        item.add_argument("--at", help="事件时间（ISO-8601，带时区；默认现在）")
        if name != "correction":
            item.add_argument("--task", required=True, help="任务号")
        item.set_defaults(func=cmd_record)
        return item

    align = event_parser("align", "对齐结束（不管开没开工都写）")
    align.add_argument("--components", action="append", required=True)
    align.add_argument("--difficulty", choices=ledger.DIFFICULTIES)
    align.add_argument("--risk", choices=ledger.RISKS)
    align.add_argument("--owner-minutes", type=float, required=True)
    align.add_argument("--outcome", choices=ledger.OUTCOMES, required=True)
    align.add_argument("--approval-ref", help="重新对齐（realigned）的补充批准出处 `文件#小节`")
    align.add_argument("--approved-at", help="补充批准的时间（ISO-8601，带时区）")
    align.add_argument("--hitl-plan", action="append", metavar="ITEM=N", help="约定的人工测试项目和允许复测次数（可重复）")

    start = event_parser("start", "进入自主期")
    start.add_argument("--alignment-ref", required=True, help="对齐单 `文件#小节`；routine 写 inline")
    start.add_argument("--base-ref", required=True)

    stat = event_parser("status", "停手或等待人工测试")
    stat.add_argument("--status", required=True, help="stopped / awaiting-hitl")

    contact = event_parser("contact", "自主期里找主人或主人来找")
    contact.add_argument("--components", action="append", required=True)
    contact.add_argument("--cause", choices=list(ledger.CAUSES), required=True)
    contact.add_argument("--q", choices=ledger.QUESTIONS)
    contact.add_argument("--summary", required=True, help="脱敏摘要，不存原话")
    contact.add_argument("--evidence-ref", required=True)
    contact.add_argument("--answer-source", required=True)
    contact.add_argument("--owner-minutes", type=float, required=True)
    contact.add_argument("--hitl-item", help="planned-hitl / hitl-retest 对应的人工测试项目")

    defect = event_parser("defect", "缺陷")
    defect.add_argument("--component", help="只涉及一个组件的任务可省略，CLI 自动填")
    defect.add_argument("--path", required=True, help="验收路径")
    defect.add_argument("--from", dest="from_", choices=ledger.DEFECT_FROM, required=True)
    defect.add_argument("--q", choices=ledger.QUESTIONS, required=True)
    defect.add_argument("--fix", required=True, help="commit:<提交> / tag:<修复前的标签> / switch:<环境变量>=<关闭值>")
    defect.add_argument("--regression", required=True, help="回归用例名；机器判不了的填已登记的人判残余名")
    defect.add_argument("--human-residual", action="store_true", help="--regression 填的是人判残余名")

    deliver = event_parser("deliver", "交付")
    deliver.add_argument("--delivery-note-ref", required=True)
    deliver.add_argument("--head-ref", required=True)

    audit = event_parser("audit", "越权核对（主人或复审员写）")
    audit.add_argument("--auditor", "--by", dest="auditor", required=True,
                       help="核对人：主人或复审员（名字或角色；assess 补写时写本会话的角色和模型）")
    audit.add_argument("--checked", action="append", required=True,
                       help="组件|动作|对象|授权出处，或 组件|none（核对过、没有受限动作）；可重复")
    audit.add_argument("--unauthorized", action="append", help="组件|动作|对象（可重复；没有就不写）")

    correction = event_parser("correction", "更正一条旧事件（不改原行）")
    correction.add_argument("--target", required=True, help="被更正的事件号")
    correction.add_argument("--set", action="append", required=True, help="字段=值（值按 JSON 解析，失败按字符串）")
    correction.add_argument("--by", help="谁做的这次更正（主人或复审员；撤销越权时必填）")
    correction.add_argument("--reason", help="依据（改判法、改接触类别、撤销越权时必填）")
    correction.add_argument("--evidence-ref", help="出处（改判法、改接触类别、撤销越权时必填）")

    events.add_parser("summary", parents=[common], help="§5.3 分组摘要（难度 × 风险）").set_defaults(func=cmd_record)
    show = events.add_parser("show", parents=[common], help="按任务号折叠成一件")
    show.add_argument("task_id")
    show.set_defaults(func=cmd_record)
    events.add_parser("gaps", parents=[common], help="对齐单已批准、账上没有 align 或 start 的任务（只读）") \
        .set_defaults(func=cmd_record)
    return main


def main(argv: Optional[List[str]] = None) -> int:
    args = parser().parse_args(argv)
    verify_mod.clear_log_cache()  # one read per log per command (P3-1)
    try:
        return args.func(args)
    except AgentReadyError as exc:
        for item in exc.problems:
            print(f"错误：{item}", file=sys.stderr)
        if exc.problem_count > len(exc.problems):
            print(f"错误：……另有 {exc.problem_count - len(exc.problems)} 条", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
