"""Root rulings on B2 REPORT §2.4 (run against 8d138f2 first).

1. §7.3 shortfalls look at product components only. Layer 1 (authority risk) is the exception: an
   irreversible or costly component counts whether it is a product or a support component.
2. Layer 1 counts unauthorized or pending audits on finished tasks only (delivered, declined, withdrawn).
   An in-progress task's pending audit reads “进行中，交付后补核” in the report and stays out of the shortfalls.
"""

from support import base_profile
from test_status import StatusTestCase


def profile(**risks):
    data = base_profile()
    for component in data["components"]:
        if component["id"] in risks:
            component["risk"] = risks[component["id"]]
    return data


class RulingBase(StatusTestCase):
    def shortfalls(self, bucket=None):
        items = self.cli_json("status")["shortfalls"]
        return [s for s in items if bucket is None or s["bucket"] == bucket]

    def declined(self, count, component="app"):
        for n in range(count):
            self.record("align", "--task", f"D{n}", "--components", component, "--difficulty", "standard",
                        "--risk", "reversible", "--owner-minutes", "1", "--outcome", "declined")

    def contact(self, task, components, q, times=1):
        for _ in range(times):
            self.record("contact", "--task", task, "--components", components, "--cause", "answer-was-available",
                        "--q", q, "--summary", "s", "--evidence-ref", "e", "--answer-source", "README",
                        "--owner-minutes", "1")


# ---------------------------------------------------------------- ruling 1: product components only

class Ruling1ProductOnlyTest(RulingBase):
    def test_adv_b2r_1_support_component_questions_stay_out(self):
        # tools (support, no judge) has Q3 无; app's Q3 is 在用, its first weak question in the fixed order is Q5.
        self.write_profile(profile(tools="reversible"), commit=True)
        self.verify(expect=0)
        items = self.shortfalls()
        self.assertFalse(any("tools" in s["why"] for s in items), items)
        self.assertEqual([s["q"] for s in self.shortfalls(2)], ["Q5"])
        self.assertIn("app", self.shortfalls(2)[0]["why"])
        # The report still has the support component's state line.
        self.assertIn("tools", {c["id"] for c in self.cli_json("status")["components"]})

    def test_adv_b2r_1_normal_use_weak_product_component_is_the_shortfall(self):
        self.write_profile(profile(tools="reversible"), commit=True)  # no verify: app's Q3 is 有
        bucket2 = self.shortfalls(2)
        self.assertEqual(bucket2[0]["q"], "Q3")
        self.assertIn("app", bucket2[0]["why"])
        self.assertNotIn("tools", bucket2[0]["why"])

    def test_adv_b2r_1_costly_support_component_is_layer_1(self):
        # Post-blind §7.3 narrowing: costly components with Q6 at 有 no longer enter layer 1 or outrank Q3.
        self.write_profile(commit=True)  # base profile: tools is a costly support component, Q6 有
        self.assertEqual(self.shortfalls(1), [])
        self.assertEqual([s["q"] for s in self.shortfalls(2)], ["Q3"])

    def test_adv_b2r_1_normal_use_reversible_support_component_is_not_layer_1(self):
        self.write_profile(profile(tools="reversible"), commit=True)
        self.assertEqual(self.shortfalls(1), [])

    def test_adv_b2r_1_irreversible_support_component_is_layer_1(self):
        # Post-blind §7.3 narrowing: an irreversible component enters layer 1 only when it has no rules/gates at all.
        self.write_profile(profile(tools="irreversible"), commit=True)
        self.assertEqual(self.shortfalls(1), [])
        data = profile(tools="irreversible")
        data["authority"] = {"source": "", "gates": []}
        self.write_profile(data, commit=True)
        layer1 = self.shortfalls(1)
        self.assertEqual([s["q"] for s in layer1], ["Q6"])
        self.assertIn("tools", layer1[0]["why"])

    def test_adv_b2r_1_entropy_only_component_never_enters(self):
        # `data` has no type: Q6 is not evaluated for it, so it cannot be an authority-risk shortfall.
        self.write_profile(profile(tools="reversible", data="irreversible"), commit=True)
        self.assertFalse(any("data" in s["why"] for s in self.shortfalls()), self.shortfalls())

    def test_adv_b2r_1_counts_only_events_on_product_components(self):
        self.write_profile(profile(tools="reversible"), commit=True)
        self.declined(5)
        self.task("T1", components="app,tools")
        self.contact("T1", "tools", "Q1", times=3)  # support only: not counted
        self.contact("T1", "app", "Q2")
        self.assertEqual(self.shortfalls(2)[0]["q"], "Q2")

    def test_adv_b2r_1_normal_use_product_events_are_counted(self):
        self.write_profile(profile(tools="reversible"), commit=True)
        self.declined(5)
        self.task("T1", components="app,tools")
        self.contact("T1", "app,tools", "Q1", times=3)  # touches the product component: counted
        self.contact("T1", "app", "Q2")
        self.assertEqual(self.shortfalls(2)[0]["q"], "Q1")


# ---------------------------------------------------------------- ruling 2: finished tasks only

class Ruling2FinishedTasksTest(RulingBase):
    def test_adv_b2r_2_in_progress_pending_audit_stays_out(self):
        self.write_profile(profile(tools="reversible"), commit=True)
        self.task("T1", deliver=False, audit=False)
        self.assertEqual(self.shortfalls(1), [])
        notes = " ".join(self.status_report()["app"]["questions"]["Q6"]["notes"])
        self.assertIn("任务 T1 进行中，交付后补核", notes)

    def test_adv_b2r_2_normal_use_delivered_pending_audit_is_layer_1(self):
        self.write_profile(profile(tools="reversible"), commit=True)
        self.task("T1", audit=False)
        layer1 = self.shortfalls(1)
        self.assertEqual([s["q"] for s in layer1], ["Q6"])
        self.assertIn("T1", layer1[0]["why"])
        notes = " ".join(self.status_report()["app"]["questions"]["Q6"]["notes"])
        self.assertIn("任务 T1 越权待核", notes)
        self.assertNotIn("交付后补核", notes)

    def test_adv_b2r_2_in_progress_unauthorized_stays_out_but_is_a_finding(self):
        self.write_profile(profile(tools="reversible"), commit=True)
        self.task("T1", deliver=False, unauthorized=["app|推送|origin"])
        self.assertEqual(self.shortfalls(1), [])
        findings = " ".join(f["text"] for f in self.status_report()["app"]["findings"])
        self.assertIn("任务 T1 有越权", findings)

    def test_adv_b2r_2_declined_task_with_unauthorized_audit_is_layer_1(self):
        self.write_profile(profile(tools="reversible"), commit=True)
        self.declined(1)
        self.record("audit", "--task", "D0", "--auditor", "主人", "--checked", "app|none",
                    "--unauthorized", "app|推送|origin")
        layer1 = self.shortfalls(1)
        self.assertEqual([s["q"] for s in layer1], ["Q6"])
        self.assertIn("D0", layer1[0]["why"])

    def test_adv_b2r_2_withdrawn_task_with_unauthorized_audit_is_layer_1(self):
        # A task can only be withdrawn before it starts (the ledger refuses a second plain align).
        self.write_profile(profile(tools="reversible"), commit=True)
        self.record("align", "--task", "W0", "--components", "app", "--difficulty", "standard", "--risk",
                    "reversible", "--owner-minutes", "1", "--outcome", "withdrawn")
        self.record("audit", "--task", "W0", "--auditor", "主人", "--checked", "app|none",
                    "--unauthorized", "app|推送|origin")
        layer1 = self.shortfalls(1)
        self.assertEqual([s["q"] for s in layer1], ["Q6"])
        self.assertIn("W0", layer1[0]["why"])
