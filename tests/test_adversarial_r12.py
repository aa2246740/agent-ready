"""impl r12 (r11 narrow check): one isolated git configuration for every copy operation, and one invariant for
inject receipts: every conclusion field is derived from the evidence and must equal what is stored.
Run against e45d9b1 first.
"""

import copy
import hashlib
import json
import os
from pathlib import Path
from unittest import mock

from support import CALC_BUGGY, CALC_FIXED, ROOT, RepoTestCase

from agent_ready import verify
from agent_ready.state import repo_state_dir

ADD_NEG = "app/tests/run_checks.py::add_negative"
# Kept here as well, so these tests run (and fail) on code that predates the list.
KEYS = ("outcome", "na_kind", "na_evidence", "construction.outcome", "prefix.construction.outcome")
CANDIDATES = ("blocked", "not-blocked", "not-applicable", "pending", None, "tool", "manual",
              {"log": "/tmp/x.apply.log", "log_sha256": "0" * 64})


class R12Base(RepoTestCase):
    def start(self):
        self.record("align", "--task", "T1", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "started", "--at", "2026-11-20T10:00:00Z")
        self.record("start", "--task", "T1", "--alignment-ref", "records/T1.md", "--base-ref", "HEAD",
                    "--at", "2026-11-20T10:01:00Z")

    def inject(self, defect, *extra):
        _, out, err = self.cli("verify", "--inject", defect["id"], "--copy-root", str(self.copies), "--json", *extra)
        return json.loads(out) if out.strip() else {"outcome": None, "reason": err}

    def build(self, kind):
        """One inject receipt of `kind`: blocked, not-blocked, tool (patch conflict) or manual."""
        self.write_profile()
        self.write("app/helper.py", "LIMIT = 1\n")
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("before")
        if kind == "blocked":
            self.write("app/calc.py", CALC_FIXED)
        else:
            self.write("app/calc.py", CALC_FIXED)
            self.commit("calc fixed earlier")
            self.write("app/helper.py", "LIMIT = 2\n")  # the fix only touches the helper: the case passes before it
        fix = self.commit("fix")
        if kind == "tool":
            self.write("app/helper.py", "LIMIT = 3  # rewritten later\n")
            self.commit("rewrite the helper")
        self.start()
        defect = self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", ADD_NEG, "--at", "2026-11-20T11:00:00Z")
        self.verify(expect=0)
        if kind == "manual":
            notes = self.base / "notes.md"
            notes.write_text("# 依据\n\n## 接口\n\n接口签名变了。\n", encoding="utf-8")
            receipt = self.inject(defect, "--not-applicable", "接口签名变了", "--evidence", f"{notes}#接口", "--by", "主人")
        else:
            receipt = self.inject(defect)
        expected = {"blocked": "blocked", "not-blocked": "not-blocked", "tool": "not-applicable",
                    "manual": "not-applicable"}[kind]
        self.assertEqual(receipt["outcome"], expected, receipt.get("reason"))
        return receipt

    def path_of(self, receipt):
        return repo_state_dir(self.root) / "receipts" / f"{receipt['id']}.json"

    def stored(self, receipt):
        return json.loads(self.path_of(receipt).read_text(encoding="utf-8"))

    def rewrite(self, receipt, change):
        data = self.stored(receipt)
        change(data)
        self.path_of(receipt).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def problems(self, data):
        by_id = {r.get("id"): r for r in verify.load_receipts(self.root)}
        # Since r13 the re-read rebuilds the runs from the tool's files under the repository's state directory.
        return verify.inject_evidence_problems(data, by_id, self.root)

    def report(self):
        return self.cli_json("status")


def get(data, dotted):
    for part in dotted.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def put(data, dotted, value):
    parts = dotted.split(".")
    for part in parts[:-1]:
        data = data.setdefault(part, {}) if isinstance(data.get(part), dict) or part not in data else data[part]
    data[parts[-1]] = value


# ---------------------------------------------------------------- item 1: one isolated git configuration

class R12GitConfigTest(R12Base):
    def blocked_with(self, gitconfig=None, attributes=None):
        self.write_profile()
        if attributes:
            self.write(".gitattributes", attributes)
        self.write("app/calc.py", CALC_BUGGY)
        self.commit("buggy")
        self.write("app/calc.py", CALC_FIXED)
        fix = self.commit("fix")
        self.start()
        defect = self.record_json("defect", "--task", "T1", "--path", "p", "--from", "review", "--q", "Q4",
                                  "--fix", f"commit:{fix}", "--regression", ADD_NEG, "--at", "2026-11-20T11:00:00Z")
        home = self.base / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(gitconfig or "", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.verify(expect=0)
            return self.inject(defect)

    def test_adv_r12_1_autocrlf_in_the_user_config_gives_the_same_result(self):
        receipt = self.blocked_with(gitconfig="[core]\n\tautocrlf = true\n")
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))

    def test_adv_r12_1_crlf_attributes_in_the_repository_give_the_same_result(self):
        receipt = self.blocked_with(attributes="*.py text eol=crlf\n")
        self.assertEqual(receipt["outcome"], "blocked", receipt.get("reason"))


# ---------------------------------------------------------------- item 2: the review's three cases

class R12ReviewCasesTest(R12Base):
    def test_adv_r12_2_prefix_construction_outcome_changed(self):
        receipt = self.build("blocked")
        self.assertEqual(self.levels("app")["Q4"], "在用")  # r14: no 被证实 level; the injection shows in its own section
        self.assertEqual(self.injection()[receipt["defect"]], "blocked")
        self.rewrite(receipt, lambda d: d["prefix"]["construction"].update(outcome="not-applicable"))
        self.assertNotEqual(self.levels("app")["Q4"], "被证实")
        self.assertNotEqual(self.injection().get(receipt["defect"]), "blocked")
        self.assertNotIn(receipt["id"], self.report()["receipts_used"])

    def test_adv_r12_2_manual_mark_with_a_construction_outcome(self):
        receipt = self.build("manual")
        self.assertTrue(self.report()["manual_not_applicable"][0]["valid"])
        self.rewrite(receipt, lambda d: d.update(construction={"outcome": "blocked"}))
        self.assertFalse(self.report()["manual_not_applicable"][0]["valid"])

    def test_adv_r12_2_outer_outcome_pending_on_a_blocked_receipt(self):
        receipt = self.build("blocked")
        self.rewrite(receipt, lambda d: d.update(outcome="pending"))
        self.assertNotEqual(self.levels("app")["Q4"], "被证实")
        self.assertNotIn(receipt["id"], self.report()["receipts_used"])

    def test_adv_r12_2_outer_outcome_pending_keeps_the_not_blocked_finding(self):
        receipt = self.build("not-blocked")
        finding = "注入未拦住"
        self.assertIn(finding, json.dumps(self.status_report()["app"]["findings"], ensure_ascii=False))
        self.rewrite(receipt, lambda d: d.update(outcome="pending"))
        self.assertIn(finding, json.dumps(self.status_report()["app"]["findings"], ensure_ascii=False))

    def test_adv_r12_2_outer_outcome_pending_on_a_manual_mark(self):
        receipt = self.build("manual")
        self.rewrite(receipt, lambda d: d.update(outcome="pending"))
        self.assertFalse(self.report()["manual_not_applicable"][0]["valid"])


# ---------------------------------------------------------------- item 2: every conclusion field, four kinds

class R12EveryFieldTest(R12Base):
    def every_field(self, kind):
        receipt = self.build(kind)
        original = self.stored(receipt)
        self.assertEqual(self.problems(original), [], "the untouched receipt holds")
        for key in KEYS:
            current = get(original, key)
            for value in CANDIDATES:
                if value == current:
                    continue
                with self.subTest(kind=kind, key=key, value=value):
                    changed = copy.deepcopy(original)
                    put(changed, key, value)
                    self.assertTrue(self.problems(changed), f"{key} -> {value!r} went unnoticed")
        for path in ("verdict", "prefix.outcome", "current_run.outcome", "construction.verdict"):
            with self.subTest(kind=kind, stray=path):
                changed = copy.deepcopy(original)
                put(changed, path, "blocked")
                self.assertTrue(self.problems(changed), f"stray {path} went unnoticed")

    def test_adv_r12_2_conclusion_keys_are_listed_in_the_schema(self):
        self.assertEqual(tuple(verify.CONCLUSION_KEYS), KEYS)

    def test_adv_r12_2_every_field_of_a_blocked_receipt(self):
        self.every_field("blocked")

    def test_adv_r12_2_every_field_of_a_not_blocked_receipt(self):
        self.every_field("not-blocked")

    def test_adv_r12_2_every_field_of_a_tool_not_applicable_receipt(self):
        self.every_field("tool")

    def test_adv_r12_2_every_field_of_a_manual_not_applicable_receipt(self):
        self.every_field("manual")


# ---------------------------------------------------------------- item 3: apply log format

class R12ApplyLogTest(R12Base):
    def forge_log(self, receipt, data):
        log = Path(receipt["na_evidence"]["log"])
        log.write_bytes(data)
        entry = {"log": str(log), "log_sha256": hashlib.sha256(data).hexdigest()}

        def change(d):
            d["na_evidence"] = entry
            d["construction"]["evidence_log"] = entry
            d["prefix"]["construction"]["evidence_log"] = entry
        self.rewrite(receipt, change)

    def test_adv_r12_3_conflict_log_without_command_and_patch_is_void(self):
        receipt = self.build("tool")
        header = json.loads(Path(receipt["na_evidence"]["log"]).read_bytes().split(b"\n", 1)[0])
        self.forge_log(receipt, json.dumps({"exit_code": header["exit_code"], "stderr": header["stderr"]}).encode() + b"\n")
        self.assertTrue(self.problems(self.stored(receipt)))

    def test_adv_r12_3_conflict_log_without_the_patch_is_void(self):
        receipt = self.build("tool")
        head = Path(receipt["na_evidence"]["log"]).read_bytes().split(b"\n", 1)[0]
        self.forge_log(receipt, head + b"\n")
        self.assertTrue(self.problems(self.stored(receipt)))


# ---------------------------------------------------------------- item 4: the threat model is written down

class R12ReadmeTest(RepoTestCase):
    def test_adv_r12_4_readme_states_the_threat_model(self):
        # The threat model lives in docs/INTERNALS.md since polish r1; README links to it.
        self.assertIn("威胁模型", (ROOT / "README.md").read_text(encoding="utf-8"))
        internals = (ROOT / "docs" / "INTERNALS.md").read_text(encoding="utf-8")
        for words in ("威胁模型", "整体伪造", "v2.1"):
            self.assertIn(words, internals)
