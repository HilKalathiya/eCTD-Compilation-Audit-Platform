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
    def session(self, user="alice", run_id=None, password=None):
        r = self.client.post(f"/review/{run_id or self.run_id}/session", json={"user_id": user, "password": password or (self.PW_BOB if user == "bob" else self.PW_ALICE)})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def post(self, what, **body):
        return self.client.post(f"/review/{self.run_id}/{what}", json=body)

    def ledger_events(self, *kinds):
        return [(r, core.parse_payload_strict(r[4])) for r in core.fetch_rows(self.conn, self.table) if r[3] in kinds]

    def real_cell(self, fid):
        j = self.client.get(f"/evidence/{fid}?run_id={self.run_id}").json()
        return j["cell_text"].replace("NLT ", "").strip()

    def run_bot(self, kind, sess=None):
        """A reviewer bot. accept_all: accepts every item (rejects only where the API forces it). reject_all: rejects every item without looking.
        evidence: reads /evidence and compares with the shown value (the bot that does what a careful reviewer does)."""
        sess = sess or self.session()
        sid = sess["session_id"]
        for it in sess["items"]:
            ids = dict(session_id=sid, item_id=it["item_id"])
            if kind == "accept_all":
                if self.post("accept", **ids).status_code == 409:
                    self.assertEqual(self.post("reject", **ids).status_code, 200)
            elif kind == "reject_all":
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
        self.assertEqual(r("NLT 80", "83"), ["NEAR_LIMIT"])          # one-sided: 3 is 3.75% of the bound 80
        self.assertEqual(r("NLT 80", "84"), ["NEAR_LIMIT"])           # 4 is exactly 5% of 80: still "within 5%"
        self.assertEqual(r("NLT 80", "84.1"), [])
        self.assertEqual(r("NLT 80", "79.9"), ["OOS"])
        self.assertEqual(r("NMT 0.50", "0.49"), ["NEAR_LIMIT"])
        self.assertEqual(r("NMT 0.50", "0.51"), ["OOS"])
        # two-sided: 5% of the spec WIDTH (here 10.0 wide -> 0.5), not 5% of a bound
        self.assertEqual(r("95.0-105.0", "95.5"), ["NEAR_LIMIT"])
        self.assertEqual(r("95.0-105.0", "104.5"), ["NEAR_LIMIT"])
        self.assertEqual(r("95.0-105.0", "95.6"), [])
        self.assertEqual(r("95.0-105.0", "104.4"), [])
        self.assertEqual(r("95.0-105.0", "104.0"), [])                # the old rule (5% of the bound, 5.25) called this NEAR
        self.assertEqual(r("95.0-105.0", "100.0"), [])                # mid-range is never near
        self.assertEqual(r("95.0-105.0", "105.1"), ["OOS"])
        self.assertEqual(r("90.0-110.0", "100.0"), [])
        self.assertEqual(r("", "5"), [])
        self.assertEqual(r("about 80", "80"), ["CHECK_FAILED"])        # an unreadable limit fails closed
        self.assertEqual(r("NLT 80", "n/a"), ["CHECK_FAILED"])

    def test_extrapolated_needs_a_marker_in_the_row(self):
        self.assertTrue(review.is_extrapolated({"extrapolated": "yes"}))
        self.assertTrue(review.is_extrapolated({"definition": "value extrapolated from 24 months"}))
        self.assertFalse(review.is_extrapolated({"definition": "stability row 3"}))

    def test_a_limit_is_checked_only_for_the_attribute_it_belongs_to(self):
        """T-096: the minutes of "Dissolution (15 min)" (15) are not a dissolution result: against 'NLT 80' they gave a false OOS. A value read from a condition text has no limit either."""
        row = {"limit_text": "NLT 80", "attribute": "Dissolution (15 min)", "derived": ""}
        self.assertEqual(review.limit_reasons(row, "15", "M23-STAT|25C/60%RH|Dissolution (15 min)|timepoint"), [])
        self.assertEqual(review.limit_reasons(row, "70", "M23-STAT|25C/60%RH|Dissolution (15 min)|min"), ["OOS"])             # planted: the same row's real result still fails
        self.assertEqual(review.limit_reasons(dict(row, derived="yes"), "20", "M23-P8|20-25C CRT|storage_low|36"), [])
        self.assertEqual(review.limit_reasons(dict(row, derived="yes"), "20"), [])
        self.assertFalse(review.limit_applies("x|timepoint", {}))
        self.assertTrue(review.limit_applies("x|min", {}))

    def test_a_timepoint_chip_never_enters_the_queue_for_its_limit(self):
        stat = "M23-STAT|25C/60%RH|Dissolution (15 min)|timepoint"
        facts = {"R1": {"fact_id": "R1", "family": "stability", "kind": "demo", "condition": "25C/60%RH", "attribute": "Dissolution (15 min)", "limit_text": "NLT 80", "value_text": "90",
                        "unit": "%", "test": "t", "doc_id": "x.csv", "locator": "row=2"}}
        blocks = [{"id": "b0", "human_review": False, "content": [{"type": "chip", "fact_id": stat, "label": "tp", "value": "15", "unit": "min", "state": "VERIFIED", "reason": ""}]}]
        self.assertEqual(review.build_queue(blocks, facts, lambda fid: "PASS"), [])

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
        self.assertEqual([(b["caught"], b["total"], b["result"], sorted(b)) for _r, b in result],
                         [(0, 3, "FAIL", ["caught", "normal", "result", "run_id", "session_id", "total", "wrong"])])
        stored = "\n".join(records + [str(r) for r in core.fetch_rows(self.conn, self.table)])
        self.assertNotIn(sid, stored)                                                    # the session id is a key: ledger rows and log lines hold only its public reference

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


def decimals(text):
    return len(text.split(".")[1]) if "." in text else 0


def digits(text):
    return sum(ch.isdigit() for ch in text)


class Perturbation(unittest.TestCase):
    def test_a_wrong_value_looks_exactly_like_a_real_one(self):
        """T-096: same decimals, same digit count, same sign; always different; plausible (inside the spec range, else within 10% of the true value)."""
        rng = random.Random(7)
        for text in ("36", "96.00", "0.15", "100", "20", "11", "98.52", "0.050", "-5.5", "1234.5"):
            for _ in range(60):
                out = review.perturb(text, rng)
                self.assertIsNotNone(out, text)
                self.assertNotEqual(out, text)
                self.assertEqual((decimals(out), digits(out), out.startswith("-")), (decimals(text), digits(text), text.startswith("-")), (text, out))
                self.assertLessEqual(abs(Decimal(out) - Decimal(text)) * 10, abs(Decimal(text)), (text, out))                # within 10% of the true value
        self.assertIsNone(review.perturb("n/a", rng))

    def test_no_value_for_which_a_same_looking_wrong_one_does_not_exist(self):
        rng = random.Random(1)
        for text in ("0", "0.00", "9", "n/a", "NaN", ""):             # 9: the 10% band (8.1-9.9) holds no other integer; 0 has no band; the rest is not a number
            self.assertIsNone(review.perturb(text, rng), text)

    def test_the_old_odd_looking_entries_are_gone(self):
        """No x10 (36 -> 360) and no digit swap (96.52 -> 69.52): they test the eye for oddness, not the reading of the source."""
        rng = random.Random(3)
        for text in ("36", "96.52", "12.5"):
            for _ in range(200):
                out = review.perturb(text, rng)
                self.assertNotEqual(Decimal(out), Decimal(text) * 10, (text, out))
                self.assertLess(abs(Decimal(out) - Decimal(text)), Decimal(text) / 5, (text, out))
        self.assertFalse(hasattr(review, "PERTURBATIONS"))

    def test_a_two_sided_spec_range_is_the_band(self):
        rng = random.Random(5)
        seen = set()
        for _ in range(300):
            out = Decimal(review.perturb("100.0", rng, "99.5-100.5"))
            self.assertTrue(Decimal("99.5") <= out <= Decimal("100.5"), out)       # not the 10% band (90-110): the spec range
            seen.add(out)
        self.assertGreater(len(seen), 3)

    def test_a_one_sided_limit_keeps_the_value_on_the_right_side_of_the_bound(self):
        rng = random.Random(6)
        for _ in range(300):
            out = Decimal(review.perturb("80.5", rng, "NLT 80"))
            self.assertTrue(Decimal("80") <= out <= Decimal("88.55"), out)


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
        self.assertEqual(self.client.post(f"/review/{self.run_id}/session", json={"user_id": "a b;c", "password": "x"}).status_code, 400)
        self.assertEqual(self.client.post("/review/x%20y/session", json={"user_id": "alice", "password": self.PW_ALICE}).status_code, 400)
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
        self.assertTrue({"REVIEW_SESSION_START", "REVIEW_ACCEPT", "REVIEW_REJECT", "REVIEW_BLIND", "REVIEW_CHALLENGE_RESULT"} <= kinds)

    def test_a_finished_session_takes_no_more_decisions(self):
        sid, _ = self.run_bot("accept_all")
        r = self.post("reject", session_id=sid, item_id=FID_B)
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (409, "SESSION_FINISHED"))


class Scoring(ReviewBase):
    """T-096: a session passes only with every challenge caught AND no wrong rejection. Rejecting everything is not care."""

    def test_a_reviewer_who_reads_the_source_passes(self):
        sid, done = self.run_bot("evidence")
        self.assertEqual((done["challenges"], done["wrong_rejections"], done["result"]), ("3/3", "0/2", "PASS"))                   # 5 items: 3 challenges, 2 normal (the blind one + one more)
        self.assertEqual(self.client.get(f"/review/{self.run_id}/summary?session_id={sid}").json()["result"], "PASS")

    def test_a_reviewer_who_rejects_everything_fails(self):
        sid, done = self.run_bot("reject_all")
        self.assertEqual(done["challenges"], "3/3")                                       # every planted value was "caught" ...
        self.assertEqual((done["wrong"], done["normal"], done["result"]), ("2", "2", "FAIL"))         # ... and every good item was rejected too
        self.assertEqual(done["wrong_rejections"], "2/2")

    def test_a_reviewer_who_accepts_everything_fails(self):
        sid, done = self.run_bot("accept_all")
        self.assertEqual((done["challenges"], done["result"]), ("0/3", "FAIL"))

    def test_catching_all_challenges_but_rejecting_one_good_item_still_fails(self):
        sess = self.session()
        sid, chal = sess["session_id"], set(self.store.challenge_items(sess["session_id"]))
        normal = [i for i in sess["items"] if i["item_id"] not in chal]
        for it in sess["items"]:
            ids = dict(session_id=sid, item_id=it["item_id"])
            if it["item_id"] in chal or it is normal[0]:
                self.assertEqual(self.post("reject", **ids).status_code, 200)
            elif it["blind"]:
                self.assertTrue(self.post("blind", typed=self.real_cell(it["fact_id"]), **ids).json()["match"])
                self.assertEqual(self.post("accept", **ids).status_code, 200)
            else:
                self.assertEqual(self.post("accept", **ids).status_code, 200)
        done = self.post("finish", session_id=sid).json()
        self.assertEqual((done["challenges"], done["result"]), ("3/3", "FAIL"))
        self.assertEqual(done["wrong"], "1")

    def test_a_locked_blind_item_may_be_rejected_without_a_penalty_but_an_untried_one_may_not(self):
        sess = self.session()
        sid, chal = sess["session_id"], set(self.store.challenge_items(sess["session_id"]))
        ids = dict(session_id=sid, item_id=FID_A)
        for n in (1, 2, 3):
            self.post("blind", typed=f"9{n}", **ids)
        for it in sess["items"]:
            if it["item_id"] in chal:
                self.post("reject", session_id=sid, item_id=it["item_id"])
            elif it["item_id"] == FID_A:
                self.post("reject", **ids)                                                  # locked after three wrong entries: the only move left
            else:
                self.post("accept", session_id=sid, item_id=it["item_id"])
        self.assertEqual(self.post("finish", session_id=sid).json()["result"], "PASS")

    def test_an_empty_queue_is_a_pass(self):
        self.put_doc(chips=[(FID_B, "36")], human=False, wrong=())
        done = self.post("finish", session_id=self.session()["session_id"]).json()
        self.assertEqual((done["challenges"], done["wrong_rejections"], done["result"]), ("0/0", "0/0", "PASS"))


class SignIn(ReviewBase):
    """T-096: a review session needs user id + password (same scrypt check and lock-out as /sign) and is logged."""

    def start(self, user, password):
        return self.client.post(f"/review/{self.run_id}/session", json={"user_id": user, "password": password})

    def test_an_unregistered_user_is_401_and_no_session_exists(self):
        r = self.start("mallory", "whatever-1234")
        self.assertEqual((r.status_code, r.json()["detail"]), (401, "user id or password is wrong"))
        self.assertNotIn("session_id", r.text)
        self.assertEqual(self.ledger_events("REVIEW_SESSION_START"), [])
        self.assertEqual([b["user_id"] for _r, b in self.ledger_events("SIGN_FAILED")], ["mallory"])

    def test_a_wrong_password_is_401_and_a_missing_password_is_422(self):
        self.assertEqual(self.start("alice", "not-the-password").status_code, 401)
        self.assertEqual(self.client.post(f"/review/{self.run_id}/session", json={"user_id": "alice"}).status_code, 422)
        self.assertEqual(self.start("alice", "x" * 1025).status_code, 400)                  # refused before any hashing, as for /sign

    def test_the_lock_out_is_the_same_as_for_sign(self):
        for _ in range(5):
            r = self.start("alice", "wrong")
        self.assertEqual(r.status_code, 423)
        self.assertEqual(self.start("alice", self.PW_ALICE).status_code, 423)              # locked: even the right password is not looked at
        self.assertEqual(self.sign(password=self.PW_ALICE).status_code, 423)               # the lock is the user's, so /sign is locked too

    def test_a_good_sign_in_logs_a_session_start_and_every_review_row_carries_the_session_reference(self):
        sess = self.session()
        self.assertEqual(sess["session_ref"], review.public_ref(sess["session_id"]))
        self.assertNotEqual(sess["session_ref"], sess["session_id"])
        start = self.ledger_events("REVIEW_SESSION_START")
        self.assertEqual([(r[2], b["run_id"], b["session_id"], b["count"]) for r, b in start], [("alice", self.run_id, sess["session_ref"], 5)])
        self.run_bot("evidence", sess)
        rows = self.ledger_events("REVIEW_SESSION_START", "REVIEW_BLIND", "REVIEW_ACCEPT", "REVIEW_REJECT", "REVIEW_CHALLENGE_RESULT")
        self.assertGreaterEqual(len(rows), 8)
        self.assertEqual({b["session_id"] for _r, b in rows}, {sess["session_ref"]})
        for _r, b in rows:
            self.assertNotIn(sess["session_id"], json.dumps(b))
        self.assertNotIn(self.PW_ALICE, "\n".join(str(r) for r in core.fetch_rows(self.conn, self.table)))              # the password is in no ledger row

    def test_two_sessions_have_two_references(self):
        self.assertNotEqual(self.session()["session_ref"], self.session()["session_ref"])

    def sign(self, password):
        return self.client.post("/sign", json={"run_id": self.run_id, "record_sha256": "0" * 64, "meaning": "approve", "user_id": "alice", "password": password})


class Masking(ReviewBase):
    """T-096: while a review session is open on a run, /sections/{run}/doc and /facts show no value for that session's queue items (a local-demo protection)."""

    def doc_values(self):
        j = self.client.get(f"/sections/{self.run_id}/doc").json()
        return {c["fact_id"]: c["value"] for b in j["blocks"] for c in b["content"] if c["type"] == "chip"}

    def test_a_bot_that_reads_the_document_during_a_session_gets_nulls(self):
        before = self.doc_values()
        self.assertEqual(before[FID_B], "36")
        sess = self.session()
        during = self.doc_values()
        self.assertEqual({f: during[f] for f in (FID_A, FID_B, D36, D24, FID_L)}, {f: None for f in (FID_A, FID_B, D36, D24, FID_L)})
        self.assertNotIn("98.6", self.client.get(f"/sections/{self.run_id}/doc").text)                         # the number printed in the document is gone from the answer too
        self.run_bot("accept_all", sess)
        self.assertEqual(self.doc_values()[FID_B], "36")                                                     # finished: the values are back

    def test_facts_show_no_value_for_a_queue_item_while_the_session_is_open(self):
        self.assertEqual(self.client.get(f"/facts/{FID_B}?run_id={self.run_id}").json()["fact"]["value_text"], "36")
        sess = self.session()
        fact = self.client.get(f"/facts/{FID_B}?run_id={self.run_id}").json()["fact"]
        self.assertIsNone(fact["value_text"])
        self.assertEqual(fact["unit"], "months")                                                              # only the value is hidden
        self.assertEqual(self.client.get("/facts/PDFF?run_id=" + self.run_id).json()["fact"]["value_text"], "0.15")      # a fact that is not in the queue is untouched
        self.post("reject", session_id=sess["session_id"], item_id=FID_B)                                   # a decision does not end the session
        self.assertIsNone(self.client.get(f"/facts/{FID_B}?run_id={self.run_id}").json()["fact"]["value_text"])
        self.assertIn(FID_B, self.store.hidden())                                                          # /facts asks without a run id: any open session counts
        self.assertEqual(self.store.hidden("some-other-run"), set())                                       # a session on another run hides nothing here

    def test_the_review_page_still_gets_its_values(self):
        sess = self.session()
        by = {i["fact_id"]: i["value"] for i in sess["items"]}
        self.assertIsNone(by[FID_A])                                                                       # blind: never a value
        self.assertTrue(all(by[f] for f in (FID_B, D36, D24, FID_L)))
        again = self.client.get(f"/review/{self.run_id}/queue?session_id={sess['session_id']}").json()["items"]
        self.assertEqual({i["fact_id"]: i["value"] for i in again}, by)

    def test_a_number_with_no_fact_id_is_masked_too(self):
        self.put_doc(wrong=())
        html = self.html.read_text(encoding="utf-8").replace("</body>", "<p>about 7 patients</p></body>")
        self.html.write_text(html, encoding="utf-8")
        loose = lambda: [c["value"] for b in self.client.get(f"/sections/{self.run_id}/doc").json()["blocks"] for c in b["content"] if c["type"] == "chip" and not c["fact_id"]]
        self.assertEqual(loose(), ["7"])
        self.session()
        self.assertEqual(loose(), [None])


class PlausibilityBot(ReviewBase):
    """T-096: a bot that has only the page (no source) and flags values that look odd (decimals or distance from the median of the same unit) must catch the planted values
    no more often than it flags normal ones. A value that looks odd gives the reviewer nothing to learn from the source."""

    @staticmethod
    def flags(items):
        out = set()
        by_unit = {}
        for i in items:
            if i["value"] is not None:
                by_unit.setdefault(i["unit"], []).append(i)
        for group in by_unit.values():
            if len(group) < 2:
                continue
            dec = sorted(decimals(i["value"]) for i in group)[len(group) // 2]
            vals = sorted(Decimal(i["value"]) for i in group)
            med = vals[len(vals) // 2]
            for i in group:
                if decimals(i["value"]) != dec or (med != 0 and abs(Decimal(i["value"]) - med) * 5 > abs(med)):
                    out.add(i["item_id"])
        return out

    def test_the_oddness_bot_catches_planted_values_no_better_than_it_flags_normal_ones(self):
        real = {FID_B: "36", D36: "96.00", D24: "91.00", FID_L: "80"}
        caught = chal_n = flagged = normal_n = flips = 0
        for n in range(30):
            self.store.rng = random.Random(1000 + n)
            sess = self.session()
            chal = set(self.store.challenge_items(sess["session_id"]))
            odd = self.flags(sess["items"])
            truth = self.flags([dict(i, value=real.get(i["fact_id"], i["value"])) for i in sess["items"]])          # the same page with every planted value put back
            for it in sess["items"]:
                if it["value"] is None:
                    continue
                if it["item_id"] in chal:
                    chal_n += 1
                    caught += it["item_id"] in odd
                    flips += (it["item_id"] in odd) != (it["item_id"] in truth)
                else:
                    normal_n += 1
                    flagged += it["item_id"] in odd
        rate_chal, rate_normal = Decimal(caught) / chal_n, Decimal(flagged) / normal_n
        print(f"\n[T-096] oddness bot over 30 sessions: catches {caught}/{chal_n} challenges = {rate_chal:.3f}; flags {flagged}/{normal_n} normal items = {rate_normal:.3f}; planting changed its verdict on {flips} of {chal_n}")
        self.assertGreater(chal_n, 80)
        # Which items are picked is random (a normal item is picked or not), so the two rates differ by sampling noise only (stderr about 0.05 here). What the planting itself does is
        # measured by `flips`: how often putting the true value back changes the bot's verdict. It must be rare.
        self.assertLessEqual(rate_chal, rate_normal + Decimal("0.05"), "planted values look odder than real ones")
        self.assertLessEqual(flips * 20, chal_n, "planting changes how odd a value looks")

    def test_the_old_x10_and_digit_swap_values_would_have_been_caught_by_the_same_bot(self):
        """Independence check: the bot CAN catch odd values. A 36 shown as 360 and a 96.00 shown as 69.00 are flagged."""
        items = [{"item_id": "a", "value": "91.00", "unit": "u"}, {"item_id": "b", "value": "96.00", "unit": "u"}, {"item_id": "c", "value": "69.00", "unit": "u"}, {"item_id": "d", "value": "910.0", "unit": "u"}]
        self.assertTrue({"c", "d"} <= self.flags(items))


class ConditionMissingField(unittest.TestCase):
    """T-096: the MISSING_FIELD branch of the condition-label check has its own test."""

    def test_a_condition_cell_for_a_fact_with_no_condition_at_all_fails_closed(self):
        fact = {"attribute": "storage_low", "condition": ""}                    # a fact row with the field empty
        r = evidence.check_highlight("condition", "20-25C CRT", "20", "M23-P8||storage_low|36", fact)       # the id has no condition between its bars either
        self.assertEqual(r[0], evidence.CHECK_FAILED)
        self.assertTrue(r[1].startswith(evidence.MISSING_FIELD), r[1])
        self.assertIn("no condition", r[1])

    def test_the_same_cell_passes_when_the_condition_is_there(self):
        fact = {"attribute": "storage_low", "condition": "20-25C CRT"}
        self.assertEqual(evidence.check_highlight("condition", "20-25C CRT", "20", "M23-P8|20-25C CRT|storage_low|36", fact)[0], evidence.PASS)

    def test_a_wrong_condition_word_is_a_condition_failure_not_a_missing_field(self):
        fact = {"attribute": "storage_low", "condition": "20-25C CRT"}
        r = evidence.check_highlight("condition", "20-25C FRIDGE", "20", "M23-P8|20-25C CRT|storage_low|36", fact)
        self.assertEqual(r[0], evidence.CHECK_FAILED)
        self.assertTrue(r[1].startswith(evidence.CONDITION), r[1])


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
