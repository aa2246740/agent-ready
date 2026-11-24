"""impl r14: v2.0 gives no 被证实 level; injection is experimental, reported in its own section, never counted.
Wrongly typed receipt or ledger fields never crash status, record or verify.
"""

import json

from test_adversarial_r12 import R12Base

from agent_ready import ledger


class R14NoProvenTest(R12Base):
    def assertNoProven(self):
        report = self.cli_json("status")
        levels = [q["level"] for c in report["components"] for q in c["questions"].values()]
        self.assertNotIn("被证实", levels)
        self.assertFalse(report["injection"]["counts_toward_levels"])
        return report

    def test_adv_r14_1_all_samples_blocked_is_in_use_with_the_injection_section(self):
        # normal use: what used to be 被证实 is 在用, and the section shows the blocked sample
        receipt = self.build("blocked")
        self.assertNoProven()
        self.assertEqual(self.levels("app")["Q4"], "在用")
        self.assertEqual(self.injection()[receipt["defect"]], "blocked")
        _, text, _ = self.cli("status", expect=0)
        self.assertIn("注入（实验，v2.0 不计档", text)

    def test_adv_r14_1_not_blocked_finding_is_still_reported(self):
        receipt = self.build("not-blocked")
        self.assertEqual(self.injection()[receipt["defect"]], "not-blocked")
        self.assertIn("注入未拦住", json.dumps(self.status_report()["app"]["findings"], ensure_ascii=False))

    def test_adv_r14_1_no_known_means_reaches_proven(self):
        # The r13 narrow check's three ways, applied to a fully blocked state: none can give 被证实.
        receipt = self.build("blocked")
        self.assertNoProven()
        reused = self.stored(receipt)["current_receipt"]
        path = self.path_of({"id": reused})
        original = path.read_text(encoding="utf-8")
        for label, change in (("evidence.ok false", lambda d: d["evidence"].update(ok=False)),
                              ("setup exit code 7", lambda d: d.update(setup={**(d.get("setup") or {}), "exit_code": 7}))):
            with self.subTest(label):
                data = json.loads(original)
                change(data)
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                self.assertNoProven()
                path.write_text(original, encoding="utf-8")
        manual = self.stored(receipt)
        copied = dict(manual, id=manual["id"] + "-copy", outcome="not-applicable", na_kind="manual", by="主人",
                      na_reason="接口改了", evidence={"path": "/nowhere", "sha256": "0" * 64})
        self.path_of(copied).write_text(json.dumps(copied, ensure_ascii=False), encoding="utf-8")
        self.assertNoProven()


class R14TypesTest(R12Base):
    def test_adv_r14_3_created_ns_as_a_string_does_not_crash(self):
        receipt = self.build("blocked")
        self.rewrite(receipt, lambda d: d.update(created_ns="not a number"))
        code, out, err = self.cli("status", "--json")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(any(receipt["id"] in item and "created_ns" in item for item in report["receipt_problems"]),
                        report["receipt_problems"])
        self.assertNotEqual(self.injection().get(receipt["defect"]), "blocked")
        code, _, err = self.cli("status")
        self.assertEqual(code, 0, err)
        self.assertIn("收据问题", self.cli("status")[1])

    def test_adv_r14_3_wrongly_typed_nested_fields_do_not_crash(self):
        receipt = self.build("blocked")
        for label, change in (("prefix is a list", lambda d: d.update(prefix=["x"])),
                              ("pending is a string", lambda d: d.update(pending="x")),
                              ("current_run.run is a number", lambda d: d.update(current_run={"run": 3})),
                              ("environment is a string", lambda d: d.update(environment="x"))):
            with self.subTest(label):
                original = self.stored(receipt)
                self.rewrite(receipt, change)
                code, _, err = self.cli("status", "--json")
                self.assertEqual(code, 0, err)
                code, _, err = self.cli("verify", "--copy-root", str(self.copies))
                self.assertIn(code, (0, 1), err)
                self.path_of(receipt).write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

    def test_adv_r14_3_wrongly_typed_ledger_fields_do_not_crash(self):
        self.build("blocked")
        path = ledger.ledger_path(self.root)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"id": "ev-bad", "type": "contact", "task": "T1", "at": 123, "components": "app",
                                     "owner_minutes": "5", "cause": ["x"]}, ensure_ascii=False) + "\n")
        code, _, err = self.cli("status", "--json")
        self.assertEqual(code, 0, err)
        code, _, err = self.cli("record", "show", "T1", "--json")
        self.assertIn(code, (0, 1), err)
