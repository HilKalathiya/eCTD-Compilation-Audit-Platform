"""Tests for T-089: GET /dossier gives status, proof score, owner and blockers per section, worst-first, from the ledger and run files only."""
import unittest
from unittest import mock

from ectd_engine.api import dossier
from ectd_engine.ledger import run as R
from tests.test_api import ApiBase, walk

GATES_PASS = [{"unit_id": "u1", "draft": 1, "text": "d", "passed": True, "gates": [], "messages": []}]
GATE_B_FAILS = [{"unit_id": "u1", "draft": 1, "text": "d", "passed": False, "gates": ["b"], "messages": []}]


def find(tree, node_id):
    for n in tree:
        if n["id"] == node_id:
            return n
        hit = find(n["children"], node_id)
        if hit:
            return hit
    return None


class DossierBase(ApiBase):
    def dossier(self):
        r = self.client.get("/dossier")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["dossier"]

    def another_run(self, traced=1, total=1, attempts=GATES_PASS, cross_ok=True, end="COMPLETED", stem="M23"):
        """A new finished run (same input files, its own docx named <stem>.docx)."""
        folder = self.tmp / f"run_{stem}_{traced}_{total}_{len(self.created)}" / "draft" / "render_1"
        folder.mkdir(parents=True)
        html, docx = folder / f"{stem}.html", folder / f"{stem}.docx"
        html.write_text("<p>h</p>", encoding="utf-8")
        docx.write_bytes(b"docx " + stem.encode() + bytes([len(self.created)]))
        led = R.RunLedger(self.conn, self.key, None, self.table, self.anchors, base=self.tmp)
        led.run_start(self.tmp / "in.csv", "mock", "mock")
        led.facts_loaded({"F1": {"value_text": "80"}})
        led.graph_written(self.snap, 1, 1)
        led.writer_calls(attempts, "mock")
        led.validator(attempts, True)
        led.render(html, docx)
        led.crosscheck(cross_ok, {"traced": traced, "traced_total": total})
        if end:
            led.end(end)
        self.created.append(led.run_id)
        return led.run_id

    def setUp(self):
        super().setUp()
        self.created = []


class Status(DossierBase):
    def test_unsigned_verified_run_needs_review(self):
        sec = find(self.dossier(), "2.3")
        self.assertEqual(sec["status"], "NEEDS_REVIEW")
        self.assertEqual(sec["proof_score"], "1/1")
        self.assertEqual(sec["proof_percent"], "100.0%")
        self.assertEqual(sec["checks"], "11/11")                      # 9 gates + cross-check + verify --run
        self.assertEqual(sec["owner"], "unassigned")
        self.assertEqual(sec["blockers"], [])
        self.assertEqual(sec["run_id"], self.run_id)

    def test_signed_approve_is_approved_and_names_the_owner(self):
        self.assertEqual(self.sign().status_code, 200)
        sec = find(self.dossier(), "2.3")
        self.assertEqual(sec["status"], "APPROVED")
        self.assertEqual(sec["owner"], "Alice Example")

    def test_review_signature_alone_does_not_approve_or_own(self):
        self.assertEqual(self.sign(meaning="review").status_code, 200)
        sec = find(self.dossier(), "2.3")
        self.assertEqual(sec["status"], "NEEDS_REVIEW")
        self.assertEqual(sec["owner"], "unassigned")

    def test_owner_is_the_last_author_or_approver(self):
        self.assertEqual(self.sign(meaning="author").status_code, 200)
        self.assertEqual(self.sign(meaning="approve", user="bob", password=self.PW_BOB).status_code, 200)
        self.assertEqual(find(self.dossier(), "2.3")["owner"], "Bob Example")

    def test_edited_docx_is_blocked(self):
        self.assertEqual(self.sign().status_code, 200)
        self.docx.write_bytes(self.docx.read_bytes() + b"x")
        sec = find(self.dossier(), "2.3")
        self.assertEqual(sec["status"], "BLOCKED")
        self.assertIn(R.RENDER_MISMATCH, sec["blockers"])

    def test_failed_gate_is_blocked_with_its_code(self):
        self.another_run(attempts=GATE_B_FAILS)
        sec = find(self.dossier(), "2.3")
        self.assertEqual(sec["status"], "BLOCKED")
        self.assertIn("GATE_B_FAILED", sec["blockers"])
        self.assertEqual(sec["checks"], "10/11")

    def test_failed_crosscheck_is_blocked(self):
        self.another_run(cross_ok=False)
        sec = find(self.dossier(), "2.3")
        self.assertEqual((sec["status"], "CROSSCHECK_FAIL" in sec["blockers"]), ("BLOCKED", True))

    def test_unfinished_run_is_blocked(self):
        self.another_run(end=None)
        self.assertEqual(find(self.dossier(), "2.3")["status"], "BLOCKED")

    def test_failed_run_is_blocked(self):
        self.another_run(end="FAILED")
        sec = find(self.dossier(), "2.3")
        self.assertEqual(sec["status"], "BLOCKED")
        self.assertIn(R.RUN_INCOMPLETE, sec["blockers"])

    def test_untraced_number_lowers_the_score_and_blocks(self):
        self.another_run(traced=65, total=66)
        sec = find(self.dossier(), "2.3")
        self.assertEqual((sec["proof_score"], sec["proof_percent"]), ("65/66", "98.5%"))     # 98.4848... rounds half-up
        self.assertEqual(sec["status"], "BLOCKED")
        self.assertIn("UNTRACED_NUMBERS", sec["blockers"])

    def test_only_the_latest_run_of_a_section_counts(self):
        self.another_run(traced=0, total=5)
        self.assertEqual(find(self.dossier(), "2.3")["status"], "BLOCKED")
        good = self.another_run()
        sec = find(self.dossier(), "2.3")
        self.assertEqual((sec["run_id"], sec["status"]), (good, "NEEDS_REVIEW"))


class Tree(DossierBase):
    def test_module_section_run_levels(self):
        tree = self.dossier()
        mod = find(tree, "M2")
        self.assertEqual([c["id"] for c in mod["children"]], ["2.3"])
        self.assertEqual([(c["kind"], c["id"]) for c in mod["children"][0]["children"]], [("run", self.run_id)])
        self.assertEqual(mod["kind"], "module")

    def test_parent_takes_the_worst_child_and_sums_scores_and_blockers_first(self):
        with mock.patch.dict(dossier.SECTION_OF_STEM, {"P5": "3.2.P.5"}):
            self.another_run(traced=1, total=3, stem="P5")
            tree = self.dossier()
        self.assertEqual([m["id"] for m in tree], ["M3", "M2"])                # the blocked module is listed first
        self.assertEqual((find(tree, "M3")["status"], find(tree, "M2")["status"]), ("BLOCKED", "NEEDS_REVIEW"))
        self.assertEqual(find(tree, "3.2.P.5")["proof_score"], "1/3")
        self.assertEqual(find(tree, "M3")["proof_score"], "1/3")
        self.assertEqual(find(tree, "M3")["blockers"], ["UNTRACED_NUMBERS"])

    def test_rollup_function_can_fail(self):
        kids = [dossier.node("a", "a", "section", "APPROVED", (2, 2), (11, 11), "x", []),
                dossier.node("b", "b", "section", "BLOCKED", (1, 4), (9, 11), "y", ["UNTRACED_NUMBERS"]),
                dossier.node("c", "c", "section", "NEEDS_REVIEW", (3, 3), (11, 11), "z", [])]
        ordered, status, proof, checks, blockers = dossier.rollup(kids)
        self.assertEqual([k["id"] for k in ordered], ["b", "c", "a"])
        self.assertEqual((status, proof, checks, blockers), ("BLOCKED", (6, 9), (31, 33), ["UNTRACED_NUMBERS"]))
        ok = [dossier.node("a", "a", "section", "APPROVED", (1, 1), (1, 1), "x", []), dossier.node("c", "c", "section", "NEEDS_REVIEW", (1, 1), (1, 1), "z", [])]
        self.assertEqual(dossier.rollup(ok)[1], "NEEDS_REVIEW")                # not APPROVED while one child still needs review

    def test_percent_is_exact_decimal(self):
        self.assertEqual([dossier.percent(1, 3), dossier.percent(2, 3), dossier.percent(1, 8), dossier.percent(0, 0)], ["33.3%", "66.7%", "12.5%", "n/a"])


class Wire(DossierBase):
    def test_no_floats_anywhere(self):
        self.another_run(traced=1, total=3)
        self.assertEqual([v for v in walk(self.client.get("/dossier").json()) if isinstance(v, float)], [])

    def test_cors_only_for_the_dev_origin(self):
        ok = self.client.get("/dossier", headers={"Origin": "http://127.0.0.1:5173"})
        self.assertEqual(ok.headers.get("access-control-allow-origin"), "http://127.0.0.1:5173")
        bad = self.client.get("/dossier", headers={"Origin": "http://evil.example"})
        self.assertIsNone(bad.headers.get("access-control-allow-origin"))


if __name__ == "__main__":
    unittest.main()
