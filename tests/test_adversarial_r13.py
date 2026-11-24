"""impl r13 (r12 narrow check, Neon): every key of an inject receipt is classified; runs are rebuilt from the
tool's own files and findings follow that evidence. Run against 64d7ad6 first.
"""

import copy
import json

from support import CALC_BUGGY, CALC_FIXED, PY, base_profile, judge
from test_adversarial_r12 import R12Base

from agent_ready import ledger, verify

ADD_BASIC = "app/tests/run_checks.py::add_basic"
SETUP_FAILS_ON_THE_BUG = (f'{PY} -c "import sys; sys.path.insert(0, \'.\'); import app.calc as c; '
                          f'sys.exit(0 if c.add(-1, -1) == -2 else 1)"')


class R13Base(R12Base):
    def setup_failure_receipt(self):
        """A native pending receipt: the pre-fix product's setup_cmd fails, the current one's passes."""
        data = base_profile()
        data["components"][0]["judge"] = judge(setup_cmd=SETUP_FAILS_ON_THE_BUG)
        self.write_profile(data)
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        self.start()
        defect = self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", "app/tests/run_checks.py::add_negative",
                                  "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        receipt = self.inject(defect)
        self.assertEqual(receipt["outcome"], "pending", receipt.get("reason"))
        return receipt

    def finding_present(self):
        return "注入未拦住" in json.dumps(self.status_report()["app"]["findings"], ensure_ascii=False)


# ---------------------------------------------------------------- the review's four cases and the hardening item

class R13ReviewCasesTest(R13Base):
    def test_adv_r13_4_native_setup_failure_is_a_valid_pending_with_the_manual_hint(self):
        # normal use must pass: the untouched receipt holds and its way forward is kept
        receipt = self.setup_failure_receipt()
        report = self.status_report()["app"]
        q4 = " ".join(report["questions"]["Q4"]["notes"])
        self.assertNotIn("注入未做或收据已失效", q4)
        hows = " ".join(p.get("how") or "" for p in report["pending"] if p["q"] == "Q4")
        self.assertIn("--not-applicable", hows)
        self.assertEqual(self.problems(self.stored(receipt)), [])

    def test_adv_r13_1_not_blocked_without_prefix_run_keeps_the_finding(self):
        receipt = self.build("not-blocked")

        def change(d):
            d["prefix"].pop("run")
            d.update(outcome="pending")
        self.rewrite(receipt, change)
        self.assertTrue(self.finding_present())

    def test_adv_r13_2_case_swapped_keeps_the_finding(self):
        receipt = self.build("not-blocked")
        self.rewrite(receipt, lambda d: d.update(case=ADD_BASIC, outcome="pending"))
        self.assertTrue(self.finding_present())
        receipt2 = self.stored(receipt)
        self.assertTrue(self.problems(receipt2))

    def test_adv_r13_3_manual_field_on_a_not_blocked_receipt_keeps_the_finding(self):
        for key, value in (("by", "x"), ("na_reason", "接口改了"), ("evidence", {"path": "/x", "sha256": "0"})):
            with self.subTest(key):
                receipt = self.build("not-blocked") if key == "by" else receipt
                original = self.stored(receipt)
                self.rewrite(receipt, lambda d: d.update({key: value}))
                self.assertTrue(self.finding_present())
                self.path_of(receipt).write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

    def test_adv_r13_2_current_receipt_from_an_older_commit_is_void(self):
        self.write_profile()
        self.write("app/helper.py", "LIMIT = 1\n")
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/helper.py", "LIMIT = 2\n")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        self.start()
        _, out, _ = self.verify("--json", expect=0)
        old_receipt = json.loads(out)[0]["id"]
        self.write("app/helper.py", "LIMIT = 3  # rewritten later\n")
        self.commit("rewrite the helper")
        defect = self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", "app/tests/run_checks.py::add_negative",
                                  "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        receipt = self.inject(defect)
        self.assertEqual(receipt["outcome"], "not-applicable", receipt.get("reason"))
        self.assertEqual(self.problems(self.stored(receipt)), [])
        self.rewrite(receipt, lambda d: d.update(current_receipt=old_receipt))
        self.assertTrue(self.problems(self.stored(receipt)))
        self.assertIn(defect["id"], " ".join(self.status_report()["app"]["questions"]["Q4"]["notes"]))

    def test_adv_r13_hardening_timed_out_changed_keeps_the_finding(self):
        receipt = self.build("not-blocked")

        def change(d):
            d["prefix"]["run"]["timed_out"] = True
            d.update(outcome="pending")
        self.rewrite(receipt, change)
        self.assertTrue(self.finding_present())
        self.assertTrue(self.problems(self.stored(receipt)))


class R13NoPrefixTest(R12Base):
    def test_adv_r13_5_source_diff_noprefix_gives_the_same_result(self):
        self.write_profile()
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        self.git("config", "diff.noprefix", "true")  # the source repository's own local config
        self.start()
        defect = self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", "app/tests/run_checks.py::add_negative",
                                  "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        receipt = self.inject(defect)
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))


# ---------------------------------------------------------------- every key of five kinds of receipt

def paths(value, prefix=()):
    """Every dict key path in a receipt (lists are values)."""
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            here = prefix + (key,)
            found.append(here)
            found.extend(paths(item, here))
    return found


def mutate(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value + 1
    if isinstance(value, str):
        return value + "x"
    if value is None:
        return "x"
    if isinstance(value, dict):
        return {"zz": 1}
    if isinstance(value, list):
        return [{"zz": 1}] if value else ["zz"]
    return "zz"


def locate(data, path):
    """The dict holding the last key of `path`."""
    for key in path[:-1]:
        data = data[key]
    return data


def value_at(data, path):
    for key in path:
        data = data[key]
    return data


class R13EveryKeyTest(R13Base):
    def every_key(self, receipt):
        original = self.stored(receipt)
        receipts = verify.load_receipts(self.root)
        by_id = {r.get("id"): r for r in receipts}
        events = ledger.read_events(ledger.ledger_path(self.root))
        defect = next(d for d in verify.machine_defects(events, "app") if d["id"] == original["defect"])
        sample = (original["commit"], original["snapshot"], original["judge_key"],
                  verify.env_fingerprint(original["environment"]))
        self.assertEqual(verify.inject_evidence_problems(original, by_id, self.root, defect), [])
        before = {key: verify._field(original, key) for key in verify.CONCLUSION_KEYS}
        changes = []
        for path in paths(original):
            changes.append((f"delete {'.'.join(path)}", path, "delete"))
            changes.append((f"change {'.'.join(path)}", path, "change"))
        for path in [()] + [p for p in paths(original) if isinstance(value_at(original, p), dict)]:
            changes.append((f"add a key under {'.'.join(path) or 'the top'}", path, "add"))
        unnoticed = []
        for label, path, how in changes:
            changed = copy.deepcopy(original)
            if how == "add":
                value_at(changed, path)["zz_new_key"] = 1
            elif how == "delete":
                del locate(changed, path)[path[-1]]
            else:
                holder = locate(changed, path)
                holder[path[-1]] = mutate(holder[path[-1]])
            mixed = [changed if r.get("id") == original["id"] else r for r in receipts]
            problems = verify.inject_evidence_problems(changed, {r.get("id"): r for r in mixed}, self.root, defect)
            after = {key: verify._field(changed, key) for key in verify.CONCLUSION_KEYS}
            if not problems and after != before:
                unnoticed.append(label)
            if original["outcome"] == "not-blocked":
                found = verify._latest_inject(self.root, mixed, defect, *sample)
                if not found or found[1] != "not-blocked":
                    unnoticed.append(f"{label}: the not-blocked finding disappeared")
        self.assertEqual(unnoticed, [])

    def test_adv_r13_every_key_of_a_blocked_receipt(self):
        self.every_key(self.build("blocked"))

    def test_adv_r13_every_key_of_a_not_blocked_receipt(self):
        self.every_key(self.build("not-blocked"))

    def test_adv_r13_every_key_of_a_tool_not_applicable_receipt(self):
        self.every_key(self.build("tool"))

    def test_adv_r13_every_key_of_a_manual_not_applicable_receipt(self):
        self.every_key(self.build("manual"))

    def test_adv_r13_every_key_of_a_pending_receipt(self):
        self.every_key(self.setup_failure_receipt())
