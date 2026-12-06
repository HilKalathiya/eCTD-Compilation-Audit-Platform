"""Tests for T-095: the review queue lists only items that need a human, ranked by an integer risk; blind entry hides the value; hidden challenge items catch a reviewer who just copies; nothing leaks which items are challenges."""
import json
import logging
import random
import unittest
from decimal import Decimal

from fastapi.testclient import TestClient

from ectd_engine.api import evidence, review
from ectd_engine.api.app import create_app
from ectd_engine.ledger import core
from tests.test_api_evidence import EvidenceBase, FID_A, FID_B, FID_D, FID_H, FID_L

D36, D24 = "D36", "D24"
REVIEW_CHIPS = [(FID_B, "36"), (D36, "96.00"), (D24, "91.00"), (FID_L, "80")]          # four chips in the HUMAN REVIEW block: not blind (risk 60), each opens a value or limit cell


def span(fid, text):
    return f'<span class="n" data-src="{fid}">{text}</span>'


class ReviewBase(EvidenceBase):
    """The evidence test data (a real stability CSV row per fact) plus a run document built from it."""

    def setUp(self):
        super().setUp()
        self.store = review.ReviewStore()
        self.settings.review_store = self.store
        self.settings.current_facts = lambda: json.loads(self.snap.read_text(encoding="utf-8"))
        self.client = TestClient(create_app(self.settings))
        self.put_doc()

    def write_snapshot(self, **over):
        """The evidence test facts plus the four fields every real fact row has (kind, attribute, condition, test), which the chip states read."""
        super().write_snapshot(**over)
        facts = json.loads(self.snap.read_text(encoding="utf-8"))
        for row in facts.values():
            for k, v in (("kind", "public"), ("attribute", ""), ("condition", ""), ("test", "")):
                row.setdefault(k, v)
        self.snap.write_text(json.dumps(facts), encoding="utf-8")

    def put_doc(self, chips=REVIEW_CHIPS, human=True, wrong=((FID_A, "98.5", "98.6"),), trace=None):
        """Write the run's HTML + cross-check rows. `wrong` = (fact id, real text, text shown): a chip whose text differs from the fact store (MISMATCH, risk 100, blind)."""
        mark = "HUMAN REVIEW REQUIRED: " if human else ""
        html = ('<!DOCTYPE html><html><head><title>t</title></head><body><h1>Section</h1>'
                f'<p data-section="public">{mark}' + " and ".join(span(f, v) for f, v in chips) + "</p>"
                "<p>" + " and ".join(span(f, shown) for f, _real, shown in wrong) + "</p></body></html>")
        self.html.write_text(html, encoding="utf-8")
        rows = list(trace) if trace is not None else [("html", v, f, "MATCH") for f, v in chips]
        text = ["format,number,fact_id,v23,v32_graph,v32_saved,unit,verdict,reason"] + [f'{k},{n},"{i}",{n},{n},{n},,{v},' for k, n, i, v in rows]
        (self.render / "crosscheck.csv").write_text("\n".join(text) + "\n", encoding="utf-8")

    # -- helpers --
    def session(self, user="alice", run_id=None):
        r = self.client.post(f"/review/{run_id or self.run_id}/session", json={"user_id": user})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def post(self, what, **body):
        return self.client.post(f"/review/{self.run_id}/{what}", json=body)

    def ledger_events(self, *kinds):
        return [(r, core.parse_payload_strict(r[4])) for r in core.fetch_rows(self.conn, self.table) if r[3] in kinds]

    def real_cell(self, fid):
        j = self.client.get(f"/evidence/{fid}?run_id={self.run_id}").json()
        return j["cell_text"].replace("NLT ", "").strip()

    def run_bot(self, kind):
        """A reviewer bot. accept_all: accepts every item (rejects only where the API forces it). evidence: reads /evidence and compares with the shown value."""
        sess = self.session()
        sid = sess["session_id"]
        for it in sess["items"]:
            ids = dict(session_id=sid, item_id=it["item_id"])
            if kind == "accept_all":
                if self.post("accept", **ids).status_code == 409:
                    self.assertEqual(self.post("reject", **ids).status_code, 200)
            else:
                cell = self.real_cell(it["fact_id"])
                if it["blind"]:
                    self.assertTrue(self.post("blind", typed=cell, **ids).json()["match"])
                    self.assertEqual(self.post("accept", **ids).status_code, 200)
                else:
                    self.assertEqual(self.post("accept" if it["value"] == cell else "reject", **ids).status_code, 200)
        done = self.post("finish", session_id=sid)
        self.assertEqual(done.status_code, 200, done.text)
        return sid, done.json()


class QueueContents(ReviewBase):
    def test_only_items_that_need_a_human_riskiest_first(self):
        sess = self.session()
        by = {i["fact_id"]: i for i in sess["items"]}
        self.assertEqual(set(by), {FID_A, FID_B, D36, D24, FID_L})
        self.assertEqual(sess["items"][0]["fact_id"], FID_A)                        # MISMATCH = 100, the rest 60
        self.assertEqual([i["risk"] for i in sess["items"]], ["100", "60", "60", "60", "60"])
        self.assertEqual(by[FID_A]["reasons"], ["MISMATCH"])
        self.assertEqual(by[D36]["reasons"], ["HUMAN_REVIEW"])
        self.assertEqual(sess["count"], "5")

    def test_all_green_gives_an_empty_queue_and_a_session_that_finishes_at_once(self):
        self.put_doc(chips=[(FID_B, "36"), (D36, "96.00")], human=False, wrong=())
        sess = self.session()
        self.assertEqual((sess["items"], sess["count"]), ([], "0"))
        done = self.post("finish", session_id=sess["session_id"])
        self.assertEqual((done.status_code, done.json()["challenges"]), (200, "0/0"))

    def test_the_order_is_the_same_on_every_call(self):
        first = [i["item_id"] for i in self.session()["items"]]
        for _ in range(3):
            self.assertEqual([i["item_id"] for i in self.session()["items"]], first)
        self.assertEqual(first[1:], sorted(first[1:]))                              # equal risk: by item id

    def test_a_failing_highlight_adds_check_failed_and_makes_the_item_blind(self):
        self.src.write_text(self.src.read_text(encoding="utf-8").replace("96.00", "69.00"), encoding="utf-8", newline="\n")
        self.write_snapshot()
        it = next(i for i in self.session()["items"] if i["fact_id"] == D36)
        self.assertEqual(it["reasons"], ["CHECK_FAILED", "HUMAN_REVIEW"])
        self.assertEqual((it["risk"], it["blind"], it["value"]), ("140", True, None))

    def test_a_source_that_cannot_be_shown_is_check_failed_not_green(self):
        self.src.write_text(self.src.read_text(encoding="utf-8") + "25C/60%RH,48,assay,98.0,%,,DEMO p.5\n", encoding="utf-8", newline="\n")    # the file no longer has the recorded sha256
        it = next(i for i in self.session()["items"] if i["fact_id"] == D36)
        self.assertIn("CHECK_FAILED", it["reasons"])

    def test_the_risk_of_a_number_without_a_fact_id_is_untraced_and_never_blind(self):
        self.put_doc(wrong=())
        html = self.html.read_text(encoding="utf-8").replace("</body>", "<p>about 7 patients</p></body>")
        self.html.write_text(html, encoding="utf-8")
        it = next(i for i in self.session()["items"] if i["kind"] == "number")
        self.assertEqual((it["reasons"], it["risk"], it["blind"], it["fact_id"], it["value"]), (["UNTRACED"], "90", False, None, "7"))

    def test_the_risk_table_is_integers_only(self):
        for name, weight in review.RISK_TABLE.items():
            self.assertIs(type(weight), int, name)
        self.assertGreater(review.RISK_TABLE["OOS"], review.BLIND_THRESHOLD)


class LimitRules(unittest.TestCase):
    def test_near_limit_is_within_five_percent_and_out_of_limit_is_oos(self):
        r = lambda limit, value: review.limit_reasons({"limit_text": limit}, value)
        self.assertEqual(r("NLT 80", "83"), ["NEAR_LIMIT"])          # 3 is 3.75% of 80
        self.assertEqual(r("NLT 80", "84"), ["NEAR_LIMIT"])           # 4 is exactly 5% of 80: still "within 5%"
        self.assertEqual(r("NLT 80", "84.1"), [])
        self.assertEqual(r("NLT 80", "79.9"), ["OOS"])
        self.assertEqual(r("NMT 0.50", "0.49"), ["NEAR_LIMIT"])
        self.assertEqual(r("NMT 0.50", "0.51"), ["OOS"])
        self.assertEqual(r("95.0-105.0", "104.0"), ["NEAR_LIMIT"])
        self.assertEqual(r("90.0-110.0", "100.0"), [])                # 10 away from both ends, more than 5% of either
        self.assertEqual(r("", "5"), [])
        self.assertEqual(r("about 80", "80"), ["CHECK_FAILED"])        # an unreadable limit fails closed
        self.assertEqual(r("NLT 80", "n/a"), ["CHECK_FAILED"])

    def test_extrapolated_needs_a_marker_in_the_row(self):
        self.assertTrue(review.is_extrapolated({"extrapolated": "yes"}))
        self.assertTrue(review.is_extrapolated({"definition": "value extrapolated from 24 months"}))
        self.assertFalse(review.is_extrapolated({"definition": "stability row 3"}))

    def test_near_limit_and_oos_and_extrapolated_put_a_value_in_the_queue(self):
        facts = {"F-near": {"limit_text": "NLT 80", "value_text": "83", "unit": "%"}, "F-oos": {"limit_text": "NLT 80", "value_text": "70", "unit": "%"},
                 "F-ext": {"definition": "extrapolated", "limit_text": "", "value_text": "36", "unit": "mo"}, "F-ok": {"limit_text": "NLT 80", "value_text": "95", "unit": "%"}}
        for f, row in facts.items():
            row.update(fact_id=f, kind="public", attribute="x", condition="c", test="t", doc_id="x.csv", locator="row=2")
        blocks = [{"id": "b0", "human_review": False, "content": [{"type": "chip", "fact_id": f, "label": f, "value": r["value_text"], "unit": "", "state": "VERIFIED", "reason": ""} for f, r in facts.items()]}]
        items = review.build_queue(blocks, facts, lambda fid: "PASS")
        self.assertEqual([(i["fact_id"], i["reasons"], i["risk"], i["blind"]) for i in items],
                         [("F-oos", ["OOS"], 85, True), ("F-ext", ["EXTRAPOLATED"], 50, False), ("F-near", ["NEAR_LIMIT"], 30, False)])


class BlindEntry(ReviewBase):
    def item(self, sess, fid):
        return next(i for i in sess["items"] if i["fact_id"] == fid)

    def test_a_blind_item_has_a_location_but_no_value(self):
        a = self.item(self.session(), FID_A)
        self.assertTrue(a["blind"])
        self.assertIsNone(a["value"])
        self.assertEqual((a["location"]["file"], a["location"]["locator"]), ("finerenone_stability.csv", "row=2"))
        self.assertNotIn("98.5", json.dumps(a))
        self.assertNotIn("98.6", json.dumps(a))

    def test_a_copied_wrong_value_is_a_mismatch_and_is_logged(self):
        sid = self.session()["session_id"]
        r = self.post("blind", session_id=sid, item_id=FID_A, typed="98.6")             # the number printed in the document, not the source
        self.assertEqual((r.status_code, r.json()["match"]), (200, False))
        self.assertNotIn("98.5", r.text)                                                  # a mismatch never reveals the right value
        ev = self.ledger_events("REVIEW_BLIND")
        self.assertEqual([(b["fact_id"], b["match"], b["typed"], b["run_id"]) for _r, b in ev], [(FID_A, False, "98.6", self.run_id)])
        self.assertEqual(ev[0][0][2], "alice")

    def test_the_comparison_is_a_string_comparison(self):
        sid = self.session()["session_id"]
        for typed in ("98.50", "98,5"):                               # the same number written another way is still not equal
            self.assertFalse(self.post("blind", session_id=sid, item_id=FID_A, typed=typed).json()["match"], typed)
        self.assertTrue(self.post("blind", session_id=sid, item_id=FID_A, typed="98.5").json()["match"])           # the third try, exactly the stored text

    def test_accept_needs_a_matching_blind_entry_first(self):
        sid = self.session()["session_id"]
        ids = dict(session_id=sid, item_id=FID_A)
        r = self.post("accept", **ids)
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (409, "BLIND_REQUIRED"))
        self.assertEqual(self.ledger_events("REVIEW_ACCEPT"), [])
        self.assertFalse(self.post("blind", typed="1", **ids).json()["match"])
        self.assertEqual(self.post("accept", **ids).status_code, 409)
        self.assertTrue(self.post("blind", typed=" 98.5 ", **ids).json()["match"])      # spaces around the typed text are ignored
        self.assertEqual(self.post("accept", **ids).status_code, 200)
        self.assertEqual([b["fact_id"] for _r, b in self.ledger_events("REVIEW_ACCEPT")], [FID_A])

    def test_three_wrong_entries_lock_the_item_but_it_can_still_be_rejected(self):
        sid = self.session()["session_id"]
        ids = dict(session_id=sid, item_id=FID_A)
        for n in (1, 2, 3):
            self.assertEqual(self.post("blind", typed=f"9{n}", **ids).json()["tries_left"], str(3 - n))
        r = self.post("blind", typed="98.5", **ids)
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (423, "BLIND_LOCKED"))
        self.assertEqual(self.post("accept", **ids).status_code, 409)
        self.assertEqual(self.post("reject", **ids).status_code, 200)

    def test_a_normal_item_is_not_a_blind_item(self):
        sid = self.session()["session_id"]
        r = self.post("blind", session_id=sid, item_id=FID_B, typed="36")
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (409, "NOT_BLIND"))


class Challenges(ReviewBase):
    def test_three_challenge_items_show_a_wrong_value_and_look_like_any_other_item(self):
        sess = self.session()
        sid = sess["session_id"]
        chal = set(self.store.challenge_items(sid))
        self.assertEqual(len(chal), 3)
        real = {FID_B: "36", D36: "96.00", D24: "91.00", FID_L: "80"}
        for it in sess["items"]:
            if it["item_id"] in chal:
                self.assertNotEqual(it["value"], real[it["item_id"]])
                self.assertFalse(it["blind"])
            elif not it["blind"]:
                self.assertEqual(it["value"], real[it["item_id"]])
        self.assertEqual(len({tuple(sorted(i)) for i in sess["items"]}), 1)               # every item has exactly the same keys
        self.assertNotIn("challenge", json.dumps(sess).lower())

    def test_a_reviewer_who_accepts_everything_catches_none(self):
        sid, done = self.run_bot("accept_all")
        self.assertEqual((done["challenges"], done["caught"], done["total"]), ("0/3", "0", "3"))
        self.assertEqual(self.client.get(f"/review/{self.run_id}/summary?session_id={sid}").json()["challenges"], "0/3")

    def test_a_bot_that_reads_the_evidence_and_compares_catches_all_three(self):
        sid, done = self.run_bot("evidence")
        self.assertEqual((done["challenges"], done["caught"]), ("3/3", "3"))
        rejected = {b["item_id"] for _r, b in self.ledger_events("REVIEW_REJECT")}
        self.assertEqual(rejected, set(self.store.challenge_items(sid)))                 # exactly the three planted ones

    def test_the_summary_waits_until_the_session_is_finished(self):
        sess = self.session()
        r = self.client.get(f"/review/{self.run_id}/summary?session_id={sess['session_id']}")
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (409, "SESSION_OPEN"))
        r = self.post("finish", session_id=sess["session_id"])                           # not every item has a decision yet
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (409, "UNDECIDED_ITEMS"))

    def test_the_challenge_tokens_are_in_no_response_no_ledger_row_and_no_log_line(self):
        records = []

        class Grab(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        grab, logger = Grab(), logging.getLogger("ectd_engine.api")
        old = logger.level
        logger.addHandler(grab)
        logger.setLevel(logging.DEBUG)
        self.addCleanup(logger.removeHandler, grab)
        self.addCleanup(logger.setLevel, old)
        seen = []
        real_post, real_get = self.client.post, self.client.get
        self.client.post = lambda *a, **k: (lambda r: (seen.append(r.text), r)[1])(real_post(*a, **k))
        self.client.get = lambda *a, **k: (lambda r: (seen.append(r.text), r)[1])(real_get(*a, **k))
        sid, done = self.run_bot("accept_all")
        self.client.get(f"/review/{self.run_id}/queue?session_id={sid}")
        self.client.get(f"/review/{self.run_id}/summary?session_id={sid}")
        self.client.get(f"/runs/{self.run_id}")                                          # the run's event list shows the ledger rows
        tokens = self.store.challenge_ids(sid)
        self.assertEqual(len(tokens), 3)
        everything = "\n".join(seen + records + [str(r) for r in core.fetch_rows(self.conn, self.table)])
        self.assertGreater(len(seen), 5)
        self.assertGreater(len(everything), 1000)
        for t in tokens:
            self.assertEqual(everything.count(t), 0)
        for word in ("challenge_id", "is_challenge"):
            self.assertNotIn(word, everything)
        result = self.ledger_events("REVIEW_CHALLENGE_RESULT")
        self.assertEqual([(b["caught"], b["total"], sorted(b)) for _r, b in result], [(0, 3, ["caught", "run_id", "session_id", "total"])])

    def test_fewer_than_three_normal_items_give_fewer_challenges(self):
        self.put_doc(chips=[(FID_B, "36")], wrong=())
        sess = self.session()
        self.assertEqual(len(self.store.challenge_items(sess["session_id"])), 1)
        self.post("reject", session_id=sess["session_id"], item_id=FID_B)
        self.assertEqual(self.post("finish", session_id=sess["session_id"]).json()["challenges"], "1/1")

    def test_a_blind_item_is_never_a_challenge(self):
        for _ in range(8):
            sid = self.session()["session_id"]
            self.assertNotIn(FID_A, self.store.challenge_items(sid))


class Perturbation(unittest.TestCase):
    def test_a_wrong_value_always_differs_and_stays_a_number_text(self):
        rng = random.Random(7)
        for text in ("36", "96.00", "0.15", "9", "100", "20", "11", "0", "0.00", "-5"):
            for _ in range(20):
                out = review.perturb(text, rng)
                self.assertIsNotNone(out, text)
                self.assertNotEqual(out, text)
                Decimal(out)                                                              # still a number, written as text
        self.assertIsNone(review.perturb("n/a", rng))

    def test_every_entry_of_the_perturbation_table_changes_a_plain_number(self):
        for fn in review.PERTURBATIONS:
            self.assertNotEqual(fn("96.52"), "96.52", fn.__name__)


class SessionRules(ReviewBase):
    def test_unknown_session_or_run_is_404_and_never_echoes_what_was_sent(self):
        r = self.post("accept", session_id="nope-session", item_id="secret-item-xyz")
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (404, "NO_SUCH_SESSION"))
        self.assertNotIn("secret-item-xyz", r.text)
        sid = self.session()["session_id"]
        r = self.post("accept", session_id=sid, item_id="secret-item-xyz")
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (404, "NO_SUCH_ITEM"))
        self.assertNotIn("secret-item-xyz", r.text)
        self.assertEqual(self.client.get(f"/review/other-run/queue?session_id={sid}").status_code, 404)

    def test_a_bad_user_or_run_id_is_400_and_a_second_decision_is_409(self):
        self.assertEqual(self.client.post(f"/review/{self.run_id}/session", json={"user_id": "a b;c"}).status_code, 400)
        self.assertEqual(self.client.post("/review/x%20y/session", json={"user_id": "alice"}).status_code, 400)
        sid = self.session()["session_id"]
        self.assertEqual(self.post("reject", session_id=sid, item_id=FID_B).status_code, 200)
        self.assertEqual(self.post("accept", session_id=sid, item_id=FID_B).status_code, 409)

    def test_review_events_do_not_break_the_run_check(self):
        before = self.client.get(f"/runs/{self.run_id}").json()["verify"]
        self.run_bot("evidence")
        j = self.client.get(f"/runs/{self.run_id}").json()
        # This test rewrote the run's html and graph snapshot to build its queue, so the run's file check reports that (RENDER_MISMATCH). The event-order check comes BEFORE the file checks:
        # reaching a file check again, and never RUN_ORDER, shows the REVIEW rows are not counted as steps of the run.
        self.assertEqual((j["verify"]["reason"], j["verify"]["seq"]), (before["reason"], before["seq"]))
        self.assertIn(j["verify"]["reason"], ("RENDER_MISMATCH", "GRAPH_MISMATCH"))
        kinds = {e["event_type"] for e in j["events"]}
        self.assertTrue({"REVIEW_ACCEPT", "REVIEW_REJECT", "REVIEW_BLIND", "REVIEW_CHALLENGE_RESULT"} <= kinds)

    def test_a_finished_session_takes_no_more_decisions(self):
        sid, _ = self.run_bot("accept_all")
        r = self.post("reject", session_id=sid, item_id=FID_B)
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (409, "SESSION_FINISHED"))


class FoldIn(EvidenceBase):
    """T-095 fold-in: a highlight check whose fact has no limit_kind or no condition fails closed with MISSING_FIELD."""

    def test_a_limit_without_limit_kind_is_check_failed_missing_field(self):
        self.assertEqual(self.client.get(f"/evidence/{FID_L}?run_id={self.run_id}").json()["check"], "PASS")
        self.write_snapshot(**{FID_L: {"limit_kind": ""}})
        j = self.client.get(f"/evidence/{FID_L}?run_id={self.run_id}").json()
        self.assertEqual(j["check"], "CHECK_FAILED")
        self.assertTrue(j["check_reason"].startswith("MISSING_FIELD"), j["check_reason"])

    def test_the_condition_label_check_needs_a_condition(self):
        c = evidence.check_highlight
        r = c("condition", "20-25C CRT", "20", "P8|storage_low|36", {"attribute": "x"})
        self.assertEqual(r[0], "CHECK_FAILED")
        self.assertTrue(r[1].startswith("MISSING_FIELD"))
        self.assertEqual(c("condition", "20-25C CRT", "20", "M23-P8|20-25C CRT|storage_low|36", {"attribute": "x"})[0], "PASS")      # the condition inside the fact id is used
        self.assertEqual(c("condition", "20-25C CRT", "20", "P8|storage_low|36")[0], "PASS")                                       # no fact row given: only the cell is parsed (as before)

    def test_a_limit_check_without_a_fact_row_still_only_compares_the_value(self):
        self.assertEqual(evidence.check_highlight("limit", "NLT 80", "80", "x")[0], "PASS")
        self.assertEqual(evidence.check_highlight("limit", "NLT 80", "80", "x", {"attribute": "dissolution"})[0], "CHECK_FAILED")


if __name__ == "__main__":
    unittest.main()
