"""Tests for T-095: the review queue lists only items that need a human, ranked by an integer risk; blind entry hides the value; hidden challenge items catch a reviewer who just copies; nothing leaks which items are challenges."""
import json
import logging
import os
import random
import re
import string
import tempfile
import unittest
from decimal import Decimal
from unittest import mock

from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from ectd_engine.api import evidence, review, section_doc
from ectd_engine.api.app import create_app
from ectd_engine.ledger import core
from ectd_engine.summary import crosscheck as X
from tests import test_api_evidence as evidence_tests          # (as a module: a test class imported by name is collected again here and runs twice)
from tests.test_api_evidence import EvidenceBase, FID_A, FID_B, FID_D, FID_H, FID_L

D36, D24 = "D36", "D24"
REVIEW_CHIPS = [(FID_B, "36"), (D36, "96.00"), (D24, "91.00"), (FID_L, "80")]          # four chips in the HUMAN REVIEW block: not blind (risk 60), each opens a value or limit cell


def span(fid, text):
    return f'<span class="n" data-src="{fid}">{text}</span>'


def letters_only_mkdtemp(suffix=None, prefix=None, dir=None):
    """A temp folder whose name has no digit (T-104): a path shown in an error answer must never look like a number to the route walk."""
    base = dir or tempfile.gettempdir()
    while True:
        path = os.path.join(base, (prefix or "t_") + "".join(random.SystemRandom().choice(string.ascii_lowercase) for _ in range(10)) + (suffix or ""))
        try:
            os.mkdir(path)
            return path
        except FileExistsError:
            continue


class ReviewBase(EvidenceBase):
    """The evidence test data (a real stability CSV row per fact) plus a run document built from it."""

    def setUp(self):
        with mock.patch.object(tempfile, "mkdtemp", letters_only_mkdtemp):          # T-104: the run folder's name holds no digit
            super().setUp()
        self.store = review.ReviewStore()
        self.settings.review_store = self.store
        self.seed_n = 0
        self.settings.review_seed = lambda user, run: self.seed_n               # tests that need other traps change seed_n; the real default (an HMAC under the ledger key) is tested on its own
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
    def assign(self, user="alice", run_id=None):
        """What an admin does (T-099): log one REVIEW_ASSIGNED row for this user and run. A session can only start while such an assignment is open."""
        return review.assign(self.conn, self.key, run_id or self.run_id, user, self.table)

    def counts(self, resp=None):
        """The counts of the LAST finished review, from its ledger row (the API only says PASS or FAIL), in the older shape: challenges "n/k", wrong_rejections "n/m", misses, result."""
        rows = self.ledger_events("REVIEW_CHALLENGE_RESULT")
        b = rows[-1][1]
        done = {"caught": str(b["caught"]), "total": str(b["total"]), "challenges": f"{b['caught']}/{b['total']}", "wrong": str(b["wrong"]), "normal": str(b["normal"]),
                "wrong_rejections": f"{b['wrong']}/{b['normal']}", "misses": str(b["misses"]), "result": b["result"]}
        if resp is not None:
            self.assertEqual(resp.json(), {"result": b["result"]})              # the answer holds the result and nothing else
        return done

    def raw_session(self, user="alice", run_id=None, password=None, assign=True):
        """The answer of the API as the page gets it: item ids are opaque refs, no fact id. An assignment is logged first (assign=False: none)."""
        if assign:
            self.assign(user, run_id)
        r = self.client.post(f"/review/{run_id or self.run_id}/session", json={"user_id": user, "password": password or (self.PW_BOB if user == "bob" else self.PW_ALICE)})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def session(self, user="alice", run_id=None, password=None, assign=True):
        """The same, read for the tests: every item also carries its internal `fact_id` and `item_id` (taken from the store, never from the API), so a test can say which fact it means.
        `ref` is the opaque id the API uses; self.post() turns an internal id back into it."""
        j = self.raw_session(user, run_id, password, assign)
        inner = {i["ref"]: i for i in self.store._sessions[j["session_id"]]["items"]}
        for it in j["items"]:
            it["ref"], i = it["item_id"], inner[it["item_id"]]
            it["item_id"], it["fact_id"] = i["item_id"], i["fact_id"]
        return j

    def ref_of(self, sid, item_id):
        s = self.store._sessions.get(sid)
        return next((i["ref"] for i in s["items"] if i["item_id"] == item_id), item_id) if s else item_id

    def post(self, what, **body):
        if "item_id" in body and "session_id" in body:
            body["item_id"] = self.ref_of(body["session_id"], body["item_id"])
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
        return sid, self.counts(done)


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
        self.assertEqual((done.status_code, self.counts(done)["challenges"]), (200, "0/0"))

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
        self.assertEqual(self.client.get(f"/review/{self.run_id}/summary?session_id={sid}").json(), {"result": "FAIL"})          # T-099: PASS or FAIL, no counts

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
                         [(0, 3, "FAIL", ["assignment", "caught", "misses", "normal", "result", "run_id", "session_id", "total", "wrong"])])
        stored = "\n".join(records + [str(r) for r in core.fetch_rows(self.conn, self.table)])
        self.assertNotIn(sid, stored)                                                    # the session id is a key: ledger rows and log lines hold only its public reference

    def test_fewer_than_three_normal_items_give_fewer_challenges(self):
        self.put_doc(chips=[(D36, "96.00")], wrong=())
        sess = self.session()
        self.assertEqual(len(self.store.challenge_items(sess["session_id"])), 1)
        self.post("reject", session_id=sess["session_id"], item_id=D36)
        self.assertEqual(self.counts(self.post("finish", session_id=sess["session_id"]))["challenges"], "1/1")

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
        done = self.counts(self.post("finish", session_id=sid))
        self.assertEqual((done["challenges"], done["result"]), ("3/3", "FAIL"))
        self.assertEqual(done["wrong"], "1")

    def test_a_locked_blind_item_is_a_miss_even_though_rejecting_it_is_not_a_wrong_rejection(self):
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
        done = self.counts(self.post("finish", session_id=sid))
        self.assertEqual((done["result"], done["wrong"], done["misses"]), ("FAIL", "0", "1"))          # T-099: three wrong entries are a miss

    def test_a_wrong_blind_entry_is_a_miss_even_when_the_right_one_follows(self):
        sess = self.session()
        sid, chal = sess["session_id"], set(self.store.challenge_items(sess["session_id"]))
        ids = dict(session_id=sid, item_id=FID_A)
        self.assertFalse(self.post("blind", typed="90", **ids).json()["match"])
        self.assertTrue(self.post("blind", typed=self.real_cell(FID_A), **ids).json()["match"])
        for it in sess["items"]:
            self.post("reject" if it["item_id"] in chal else "accept", session_id=sid, item_id=it["item_id"])
        done = self.counts(self.post("finish", session_id=sid))
        self.assertEqual((done["result"], done["misses"], done["wrong"], done["challenges"]), ("FAIL", "1", "0", "3/3"))

    def test_an_empty_queue_is_a_pass(self):
        self.put_doc(chips=[(FID_B, "36")], human=False, wrong=())
        done = self.counts(self.post("finish", session_id=self.session()["session_id"]))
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
        self.assertIsNone(before[FID_B])                                                                     # T-100: hidden from the moment the queue is built, before any assignment or session
        sess = self.session()
        during = self.doc_values()
        self.assertEqual({f: during[f] for f in (FID_A, FID_B, D36, D24, FID_L)}, {f: None for f in (FID_A, FID_B, D36, D24, FID_L)})
        self.assertNotIn("98.6", self.client.get(f"/sections/{self.run_id}/doc").text)                         # the number printed in the document is gone from the answer too
        self.run_bot("evidence", sess)                                                                        # T-103: only a finished PASS brings the values back (T-102), so the bot must catch the traps
        self.assertEqual(self.doc_values()[FID_B], "36")                                                     # finished: the values are back

    def test_facts_show_no_value_for_a_queue_item_while_the_session_is_open(self):
        self.assertIsNone(self.client.get(f"/facts/{FID_B}?run_id={self.run_id}").json()["fact"]["value_text"])          # T-100: already hidden before the session (the queue exists)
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
        self.assertEqual({i["item_id"]: i["value"] for i in again}, {i["ref"]: i["value"] for i in sess["items"]})          # the same values, under the same session refs

    def test_a_number_with_no_fact_id_is_masked_too(self):
        self.put_doc(wrong=())
        html = self.html.read_text(encoding="utf-8").replace("</body>", "<p>about 7 patients</p></body>")
        self.html.write_text(html, encoding="utf-8")
        loose = lambda: [c["value"] for b in self.client.get(f"/sections/{self.run_id}/doc").json()["blocks"] for c in b["content"] if c["type"] == "chip" and not c["fact_id"]]
        self.assertEqual(loose(), [None])                                                                    # T-100: hidden as soon as the queue holds it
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

    @staticmethod
    def mad_flags(items):
        """T-097: flags a value that is more than 3 x MAD (median absolute deviation) from the median of its unit group."""
        out, by_unit = set(), {}
        for i in items:
            if i["value"] is not None:
                by_unit.setdefault(i["unit"], []).append(i)
        for group in by_unit.values():
            if len(group) < 3:
                continue
            vals = sorted(Decimal(i["value"]) for i in group)
            med = vals[len(vals) // 2]
            devs = sorted(abs(v - med) for v in vals)
            mad = devs[len(devs) // 2]
            for i in group:
                if abs(Decimal(i["value"]) - med) > 3 * mad:
                    out.add(i["item_id"])
        return out

    # T-098: the 30-session rate tests of the oddness bot and the 3 x MAD bot moved to tests/test_api_review_t098.py (DetectorBots). This 5-item fixture has exactly three items
    # that can be planted, so every one of them is planted in every session and there is no normal item to compare with; the new test uses a 38-item distribution.

    def test_the_mad_bot_can_catch_an_odd_value(self):
        """Independence check: the bot CAN fire (a value far outside its group is flagged, a value inside it is not)."""
        items = [{"item_id": k, "value": v, "unit": "u"} for k, v in (("a", "91.00"), ("b", "92.00"), ("c", "93.00"), ("d", "94.00"), ("e", "910.0"))]
        self.assertEqual(self.mad_flags(items), {"e"})

    def test_the_old_x10_and_digit_swap_values_would_have_been_caught_by_the_same_bot(self):
        """Independence check: the bot CAN catch odd values. A 36 shown as 360 and a 96.00 shown as 69.00 are flagged."""
        items = [{"item_id": "a", "value": "91.00", "unit": "u"}, {"item_id": "b", "value": "96.00", "unit": "u"}, {"item_id": "c", "value": "69.00", "unit": "u"}, {"item_id": "d", "value": "910.0", "unit": "u"}]
        self.assertTrue({"c", "d"} <= self.flags(items))


class SiblingChallenges(unittest.TestCase):
    """T-097: a planted value is chosen from the item's own sibling distribution (same attribute, same decimals), inside the sibling range, never the true value."""

    SIBS = ["91.00", "93.50", "96.00", "94.00", "92.00", "95.00"]
    BIGGEST_GAP = Decimal("1.50")                                                                  # the largest step between neighbours in SIBS (92.00 to 93.50): a new end value lies no further past the end than that

    def test_the_wrong_value_has_the_structure_of_the_true_one_and_is_never_the_true_value(self):
        """T-099: a true value inside its group gets a planted value inside it; a true lowest (highest) value gets a planted value at the lowest (highest) end too."""
        for n in range(200):
            inside = review.perturb("93.00", random.Random(n), "", self.SIBS)
            self.assertTrue(Decimal("91.00") < Decimal(inside) < Decimal("96.00") and inside != "93.00", inside)
            top = review.perturb("97.00", random.Random(n), "", self.SIBS)                 # above every sibling: a new top
            self.assertTrue(Decimal("96.00") <= Decimal(top) <= Decimal("96.00") + self.BIGGEST_GAP and top != "97.00", top)          # T-101: and not further past the end than the group's biggest gap
            low = review.perturb("90.00", random.Random(n), "", self.SIBS)                 # below every sibling: a new bottom
            self.assertTrue(Decimal("91.00") - self.BIGGEST_GAP <= Decimal(low) <= Decimal("91.00") and low != "90.00", low)
            for text in (inside, top, low):
                self.assertEqual(len(text.split(".")[1]), 2)                                # same decimals

    def test_a_tie_at_the_top_is_replaced_by_a_value_at_the_top(self):
        for n in range(100):
            wrong = review.perturb("96.00", random.Random(n), "", self.SIBS)               # 96.00 is also a sibling: the group's highest value
            self.assertTrue(Decimal("96.00") < Decimal(wrong) <= Decimal("96.00") + self.BIGGEST_GAP, wrong)

    def test_siblings_with_other_decimals_still_give_the_group_but_the_planted_value_keeps_the_true_decimals(self):
        for n in range(50):
            wrong = review.perturb("96.00", random.Random(n), "", ["91.0", "95", "93"])      # 96 is above all three: the planted value is a new top too
            self.assertTrue(Decimal("95") < Decimal(wrong) <= Decimal("95") + 2 and len(wrong.split(".")[1]) == 2, wrong)          # T-101: the biggest gap of 91, 93, 95 is 2

    def test_too_few_siblings_or_only_the_same_value_leave_the_ten_percent_band(self):
        for sibs in (["96.00"], [], ["abc"], ["91.00", "92.00"], ["96.00", "96.00", "96.00"]):                 # fewer than review.MIN_SIBLINGS is not a distribution
            wrong = review.perturb("96.00", random.Random(1), "", sibs)
            self.assertTrue(Decimal("86.40") <= Decimal(wrong) <= Decimal("105.60") and wrong != "96.00", (sibs, wrong))

    def test_a_limit_still_clamps_a_sibling_value(self):
        for n in range(100):
            wrong = review.perturb("96.00", random.Random(n), "NLT 95", ["91.00", "99.00", "97.00"])
            self.assertTrue(Decimal("95") <= Decimal(wrong) <= Decimal("99.00") and wrong != "96.00", wrong)

    def test_the_queue_hands_every_item_the_siblings_of_its_attribute(self):
        row = lambda attribute, unit, value: {"attribute": attribute, "unit": unit, "value_text": value, "kind": "public", "condition": "", "test": ""}
        snapshot = {"A": row("dissolution", "%", "96.00"), "B": row("dissolution", "%", "91.00"), "C": row("dissolution", "mg", "5.00"), "D": row("assay", "%", "98.5")}
        blocks = [{"id": "b", "content": [{"type": "chip", "fact_id": "A", "label": "x", "unit": "%", "value": "96.00", "state": "STALE", "reason": ""}]}]
        item = review.build_queue(blocks, snapshot, lambda f: None)[0]
        self.assertEqual(item["siblings"], ["91.00"])                                       # not itself, not another unit, not another attribute
        self.assertTrue({"siblings", "truth", "limit_text"}.isdisjoint(store_item_keys()))


def store_item_keys():
    """The keys a page item has (the planted-value helpers of an item are never among them)."""
    s = review.ReviewStore()
    item = {"item_id": "A", "fact_id": "A", "kind": "fact", "label": "x", "unit": "%", "value": "96.00", "reasons": ["STALE"], "risk": 70, "blind": False, "location": {},
            "siblings": ["91.00"], "truth": "96.00", "limit_text": ""}
    sid = s.start("r", "u", [item])
    return s.public_items(sid, "r")[0]


class RouteWalk(ReviewBase):
    """T-097: while a session is open, every GET route of the app (found by walking app.routes, so a route added later is covered) is called; none may show a queue item's value.
    Only /evidence, /sources (and the review page's own /review routes) are allowed to."""
    ALLOWED = ("/evidence/", "/evidence-file/", "/sources/")                      # the doors that may show a source value (written here again on purpose: nothing is taken from the mask)

    # ---- the finder: its own, Decimal-based, nothing imported from the mask ----
    @staticmethod
    def numbers_of(text, known):
        """Every number written in `text`, even glued to letters, as Decimals. Known ids are cut out first, then dates/times and long hex words."""
        for k in sorted(known, key=len, reverse=True):
            text = text.replace(k, " ")
        text = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?", " ", text)
        text = re.sub(r"(?i)[0-9a-f]{8,}", " ", text)
        found = set()
        for t in re.findall(r"\d+(?:[.,]\d+)*(?:[eE][+-]?\d+)?", text):                 # 98.5, 98,5 (decimal comma), 1,234, 9.85e1, and the numbers inside a list "12,24,36"
            tries = {t}
            if "," in t:
                tries |= set(t.split(",")) | {t.replace(",", "."), t.replace(",", "")}
            for u in tries:
                try:
                    found.add(Decimal(u))
                except ArithmeticError:
                    pass
        return found

    def leaks_in(self, data, hidden, known):
        """Where in an answer a number equals a hidden one (as a number: 98.5 = 98.50). The shown value of a non-blind review item is the page's own and not counted. Keys count too."""
        found = []

        def walk(node, where):
            if isinstance(node, dict):
                page_item = node.get("blind") is False and "item_id" in node
                for k, x in node.items():
                    if isinstance(k, str) and k not in known and self.numbers_of(k, known) & hidden:
                        found.append(f"{where}<key>")
                    if not (page_item and k == "value"):
                        walk(x, f"{where}.{k}")
            elif isinstance(node, list):
                for n, x in enumerate(node):
                    walk(x, f"{where}[{n}]")
            elif isinstance(node, bool) or node is None:
                pass
            elif isinstance(node, str):
                if node not in known and self.numbers_of(node, known) & hidden:
                    found.append(where)
            elif Decimal(str(node)) in hidden:
                found.append(where)
        walk(data, "$")
        return found

    def hidden_numbers(self):
        """(every value of the queue, only the ones a reviewer must not see) as Decimals, worked out from the store's own data."""
        every, secret = set(), set()
        for s in self.store._sessions.values():
            for i in s["items"]:
                texts = {str(v) for v in (i["value"], i.get("truth")) if v}          # T-101: the set is fixed when the queue is built: a planted (shown) value is not in it
                every |= {Decimal(t) for t in texts}
                if i["blind"] or i["item_id"] in s["challenges"]:
                    secret.add(Decimal(str(i.get("truth") or i["value"])))
        return every, secret

    def known_strings(self, sess):
        known = {self.run_id, sess["session_id"], sess["session_ref"], "alice", "bob"} | {i["ref"] for i in sess["items"]}
        known |= set(json.loads(self.snap.read_text(encoding="utf-8")))
        known |= {i["item_id"] for s in self.store._sessions.values() for i in s["items"]}
        known |= {str(self.tmp), self.tmp.as_posix(), str(self.tmp).replace("\\", "\\\\")}          # T-104: the run folder's path is cut out before the search (it is not a value)
        return known

    def urls_of(self, route, sid, facts):
        """Every URL for a route: each path parameter is filled with every sensible value (every fact id of the run, the run id, the file ids), each query parameter with and without."""
        pools = {"run_id": [self.run_id, "x"], "fact_id": [*facts, "x"], "file_id": ["TESTPDF", "x"]}
        names = re.findall(r"\{(\w+)(?::\w+)?\}", route.path)
        out = [route.path]
        for n in names:
            out = [u.replace(re.search(r"\{" + n + r"(?::\w+)?\}", u).group(0), v) for u in out for v in pools.get(n, ["x"])]
        asked = [q.name for q in route.dependant.query_params]
        queries = [""]
        if "session_id" in asked:
            queries = [f"session_id={sid}"]
        if "run_id" in asked:
            queries = [q for base in queries for q in (base, (base + "&" if base else "") + f"run_id={self.run_id}")]
        return [u + ("?" + q if q else "") for u in out for q in queries]

    ASSIGNED = {Decimal(x) for x in ("36", "96.00", "91.00", "80", "98.5", "98.6")}          # the values of the test queue (chips and true values), written here again on purpose

    def walk(self, app=None, client=None, session=True):
        """Open a session (or only assign the review: session=False, T-099), then call every GET route of the app (walked from app.routes, nothing listed by hand) with every parameter
        filled. Returns (routes, calls, leaks)."""
        client = client or TestClient(self.client.app, raise_server_exceptions=False)         # a route that fails on this test data (a 500) is not a leak; its answer is still read
        if session:
            sess = self.session()
            every, secret = self.hidden_numbers()
        else:
            self.assign()
            sess = {"session_id": "none", "session_ref": "S-none", "items": []}
            every = secret = self.ASSIGNED
        known = self.known_strings(sess)
        facts = sorted(json.loads(self.snap.read_text(encoding="utf-8")))
        routes = [r for r in (app or client.app).routes if isinstance(r, APIRoute) and "GET" in r.methods]
        calls, leaks = 0, []
        for route in routes:
            for url in self.urls_of(route, sess["session_id"], facts):
                if url.startswith(self.ALLOWED):
                    continue
                r = client.get(url)
                calls += 1
                hidden = secret if url.startswith("/review/") else every
                kind = r.headers.get("content-type", "")
                if "json" in kind:
                    leaks += [(route.path, where) for where in self.leaks_in(r.json(), hidden, known)]
                elif kind.startswith(("text/plain", "text/csv")):
                    if self.numbers_of(r.text, known) & hidden:
                        leaks.append((route.path, "$text"))
                elif r.content and r.status_code != 406:                         # T-099: any other kind of answer must have been refused (406)
                    leaks.append((route.path, "$type"))
        return len(routes), calls, leaks

    def planted_app(self):
        """The real app plus routes that show a hidden number in one form each (and one that answers HTML). The walk is not told about them: it finds them in app.routes."""
        app = create_app(self.settings)

        @app.get("/zz/comma")
        def comma():
            return {"x": "98,5"}

        @app.get("/zz/exp")
        def exp():
            return {"x": "9.85e1"}

        @app.get("/zz/key")
        def keyed():
            return {"98.5": "a value used as a key"}

        @app.get("/zz/glued")
        def glued():
            return {"x": "mg98.5"}

        @app.get("/zz/html")
        def html():
            return HTMLResponse("<p>the assay was 98.5 percent</p>")

        @app.get("/zz/dash")
        def dash():
            return {"x": "95.0-98.5"}

        @app.get("/zz/slash")
        def slash():
            return {"x": "99.1/98.5"}

        @app.get("/zz/plus")
        def plus():
            return {"x": "±98.5"}

        @app.get("/zz/json")
        def jsn():
            return {"n": 98.5}

        @app.get("/zz/zeros")
        def zeros():
            return {"x": "98.50"}

        @app.get("/zz/text")
        def text():
            return PlainTextResponse("the assay was 98.5 percent")

        return app

    def test_no_get_route_shows_a_queue_number_while_a_session_is_open(self):
        routes, calls, leaks = self.walk()
        print(f"\n[T-098] route walk: {routes} GET routes, {calls} calls, {len(leaks)} leaks")
        self.assertGreaterEqual(routes, 8)
        self.assertGreater(calls, 30)                                    # every fact id fills every fact route (with and without a run id), every run id and file id its routes
        self.assertEqual(leaks, [])

    def test_a_run_folder_path_in_an_error_answer_is_never_a_false_leak_200_folders(self):
        """T-104: the old flake. A fresh folder name, shown in an answer in every form a path takes, must hold no hidden number: 200 folders, 0 false leaks (the helper's names and the path strip)."""
        sess = {"session_id": "none", "session_ref": "S-none", "items": []}
        false_leaks = 0
        for _ in range(200):
            folder = letters_only_mkdtemp(prefix="api_t_")
            try:
                self.assertFalse(re.search(r"\d", os.path.basename(folder)), folder)
                self.tmp = type(self.tmp)(folder)                                   # known_strings reads self.tmp
                known = self.known_strings(sess)
                for form in (folder, folder.replace("\\", "/"), folder.replace("\\", "\\\\"), f"[Errno 2] No such file: '{folder}\\run1\\draft\\graph_snapshot.json'"):
                    false_leaks += bool(self.numbers_of(form, known) & self.ASSIGNED)
            finally:
                os.rmdir(folder)
        self.assertEqual(false_leaks, 0)

    def test_the_folder_test_can_fail_a_digit_in_the_name_is_found_when_the_path_is_not_cut_out(self):
        """Independence check: a folder named with a hidden number (36) is read as a leak by the finder, and only the path strip (known_strings) hides it."""
        path = f"{self.tmp.parent}\\api_t_x36y\\run1"
        self.assertTrue(self.numbers_of(path, {"alice"}) & self.ASSIGNED)
        self.assertFalse(self.numbers_of(path, {path}) & self.ASSIGNED)

    def test_every_planted_form_is_masked_and_a_route_added_later_is_walked(self):
        app = self.planted_app()
        routes, calls, leaks = self.walk(app, TestClient(app, raise_server_exceptions=False))
        print(f"\n[T-098] route walk with 6 planted routes: {routes} GET routes, {calls} calls, {len(leaks)} leaks")
        self.assertEqual(leaks, [])
        self.assertTrue(any(r.path == "/zz/dash" for r in app.routes))
        got = TestClient(app).get("/zz/dash").json()
        self.assertEqual(got, {"x": None})                                # masked, not just missed by the finder
        self.assertEqual(TestClient(app).get("/zz/json").json(), {"n": None})
        self.assertNotIn("98.5", TestClient(app).get("/zz/text").text)

    def test_turning_off_one_rule_makes_the_walk_fail_on_exactly_its_route(self):
        """Planted: the mask stops recognising one form of a number. The independent finder must notice, on the planted route of that form."""
        for rule, route in (("dash", "/zz/dash"), ("json_number", "/zz/json"), ("slash", "/zz/slash"), ("plus", "/zz/plus"), ("trailing_zero", "/zz/zeros"),
                            ("comma", "/zz/comma"), ("exponent", "/zz/exp"), ("keys", "/zz/key"), ("glued", "/zz/glued")):
            with self.subTest(rule=rule), mock.patch.dict(review.MASK_RULES, {rule: False}):
                app = self.planted_app()
                _routes, _calls, leaks = self.walk(app, TestClient(app, raise_server_exceptions=False))
                self.assertIn(route, {p for p, _w in leaks}, f"the walk did not notice that the {rule} rule is off")
                self.assertEqual({p for p, _w in leaks} - {route}, set(), rule)                     # and no other route leaks (T-100: strict again, no allowed leak)

    def test_a_review_that_is_only_assigned_already_hides_every_route(self):
        """T-099: from the REVIEW_ASSIGNED row on, with no session at all, no GET route shows a queue number. Planted: the store does not keep the assignment's plan -> the walk fails."""
        app = self.planted_app()
        routes, calls, leaks = self.walk(app, TestClient(app, raise_server_exceptions=False), session=False)
        print(f"\n[T-099] route walk, review assigned and no session: {routes} GET routes, {calls} calls, {len(leaks)} leaks")
        self.assertEqual(leaks, [])
        self.assertGreater(calls, 30)
        self.tearDown_assignments()
        with mock.patch.object(review.ReviewStore, "hold_assignment", lambda *a, **k: None), mock.patch.object(review.ReviewStore, "hold_queue", lambda *a, **k: None):          # T-103: hiding starts when the queue is built, so both holds go
            self.settings.review_store = review.ReviewStore()                                    # and the first walk's holds are forgotten (the old store kept them)
            app = self.planted_app()
            _r, _c, leaks = self.walk(app, TestClient(app, raise_server_exceptions=False), session=False)
        self.assertTrue(leaks, "the walk did not notice that an assignment hides nothing")

    def tearDown_assignments(self):
        """Close every open assignment (a finished-review row for each), so the next walk starts clean."""
        for a in review.open_assignments(core.fetch_rows(self.conn, self.table)):
            core.append(self.conn, self.key, "admin", "REVIEW_CHALLENGE_RESULT", {"run_id": a["run_id"], "session_id": "S-x", "assignment": a["assignment"], "result": "FAIL"}, self.table)
        self.store._assigned.clear()

    def test_the_walk_fires_when_the_mask_is_removed_from_one_route(self):
        """Planted: the mask is switched off for /verdicts only. The walk must find the leak there and nowhere else."""
        real = review.mask_response
        with mock.patch.object(review, "mask_response", side_effect=lambda path, data, *a: data if path.startswith("/verdicts") else real(path, data, *a)):
            _routes, _calls, leaks = self.walk()
        self.assertTrue(leaks, "the walk did not notice the unmasked route")
        self.assertEqual({p for p, _w in leaks}, {"/verdicts/{run_id}"})

    def test_without_any_mask_the_walk_finds_leaks_on_several_routes(self):
        with mock.patch.object(review, "mask_response", side_effect=lambda path, data, *a: data):
            _routes, _calls, leaks = self.walk()
        self.assertGreaterEqual(len({p for p, _w in leaks}), 3, leaks)

    def test_a_route_added_later_is_masked_without_any_change(self):
        app = create_app(self.settings)

        @app.get("/zz-later/{run_id}")
        def later(run_id: str):
            return {"fact_id": FID_B, "value_text": "36", "month": "36", "note": "assay was 98.5 percent", "numbers": ["96.00"], "other": "unrelated"}

        client = TestClient(app)
        self.assertIsNone(client.get("/zz-later/x").json()["value_text"])                     # T-100: masked before any session too (the queue exists)
        self.session()
        j = client.get("/zz-later/x").json()
        self.assertEqual((j["value_text"], j["month"], j["note"], j["numbers"]), (None, None, None, None))
        self.assertEqual((j["fact_id"], j["other"]), (FID_B, "unrelated"))

    def test_the_allow_list_still_shows_the_source(self):
        self.session()
        j = self.client.get(f"/evidence/{FID_A}?run_id={self.run_id}").json()
        self.assertEqual(j["cell_text"], "98.5")
        self.assertEqual(self.client.get(f"/sources/{FID_B}?run_id={self.run_id}").json()["cells"]["value"], "36")

    def test_a_post_answer_is_masked_too(self):
        """The draft-text answer holds chips with values: one layer covers POST as well as GET."""
        self.session()
        blocks = [{"id": "b0", "type": "paragraph", "parts": [{"t": "text", "text": "Assay "}, {"t": "chip", "fact_id": FID_A}, {"t": "text", "text": " and dissolution "}, {"t": "chip", "fact_id": D36}]}]
        r = self.client.post(f"/sections/{self.run_id}/draft-text", json={"blocks": blocks, "dry_run": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(FID_A, r.text)                                                      # the answer still names its chips
        self.assertNotIn("98.5", r.text)
        self.assertNotIn("96.00", r.text)


class RealRunBlind(unittest.TestCase):
    """T-097: the blind path on the real latest run. The clean run has an empty queue, so items are forced: two facts fail their highlight check (risk 80, blind), the other plain-number facts are marked extrapolated (risk 50)."""

    def test_forced_items_of_the_real_run_follow_the_blind_rules(self):
        render = evidence_tests.EveryChipOpens().latest_run()
        snapshot = json.loads((render.parent / "graph_snapshot.json").read_text(encoding="utf-8"))
        doc = section_doc.build_doc(render, snapshot, snapshot)
        chips = {c["fact_id"] for b in doc["blocks"] for c in b["content"] if c["type"] == "chip" and c["fact_id"]}
        usable = sorted(f for f in chips if f in snapshot and review.limit_applies(f, snapshot[f]) and re.fullmatch(r"-?\d+(?:\.\d+)?", str(snapshot[f].get("value_text") or "")))
        self.assertGreaterEqual(len(usable), 5, "the real run should have plain number facts to force")
        forced_blind, forced_plain = set(usable[:2]), set(usable[2:])
        # The real values of this run are all written in a label, a fact id or a place on the page, so none of them could stay blind (that is the rule, checked below). To run the blind path
        # itself, the two blind facts get a planted value in this in-memory copy that nothing on the page repeats.
        quiet = dict(zip(sorted(forced_blind), ("0.7391", "0.8264")))
        forced = {k: dict(v, extrapolated="yes") if k in forced_plain else (dict(v, value_text=quiet[k]) if k in forced_blind else v) for k, v in snapshot.items()}
        items = review.build_queue(doc["blocks"], forced, lambda f: evidence.CHECK_FAILED if f in forced_blind else evidence.PASS)
        self.assertEqual({i["fact_id"] for i in items if i["blind"]}, forced_blind)
        self.assertEqual({i["fact_id"] for i in items if not i["blind"]}, forced_plain)

        store = review.ReviewStore()
        sid = store.start("real", "alice", items, seed="real-run-seed", assignment="A-first")
        inner = store._sessions[sid]["items"]
        shown = {i["item_id"]: p for i, p in zip(inner, store.public_items(sid, "real"))}
        challenges = set(store.challenge_items(sid))
        blind_now = {i["fact_id"] for i in inner if i["blind"]}
        self.assertTrue(blind_now and blind_now <= forced_blind, "an item stays blind only when nothing shown gives its value away; at least one of the forced ones does")
        # The three plain facts here (36, 36, 6) each have their number in their own fact id, so a planted value could be undone by reading it there: none is planted. At most 3 anyway.
        self.assertLessEqual(len(challenges), min(3, len(forced_plain)))
        for i in inner:
            if i["item_id"] in challenges:
                self.assertFalse(review.loose_numbers(i["truth"]) & review.loose_numbers(i["fact_id"]), "a planted item must not give its true value away in its own id")
        for it in inner:
            truth = X._graph_fact(forced, it["fact_id"])[0]
            self.assertNotIn(it["fact_id"], json.dumps(shown[it["item_id"]]))                      # the page never gets a fact id
            if it["blind"]:
                self.assertIsNone(shown[it["item_id"]]["value"], "a blind item shows no value")
                self.assertTrue(store.blind(sid, "real", it["ref"], truth, truth)[0])
            elif it["item_id"] in challenges:
                wrong, true = shown[it["item_id"]]["value"], Decimal(truth)
                self.assertNotEqual(wrong, truth)
                self.assertEqual(decimals(wrong), decimals(truth))
                same = [Decimal(t) for t in it["siblings"] if re.fullmatch(r"-?\d+(?:\.\d+)?", t) and Decimal(t) != true]
                band = (min(true * Decimal("0.9"), true * Decimal("1.1")), max(true * Decimal("0.9"), true * Decimal("1.1")))
                span = (min(same + [true]), max(same + [true])) if same else band          # the sibling range; the 10% band only when the siblings leave no room
                self.assertTrue(span[0] <= Decimal(wrong) <= span[1] or band[0] <= Decimal(wrong) <= band[1], (wrong, truth, span, band))
            else:
                self.assertEqual(shown[it["item_id"]]["value"], truth)
        masked = review.mask_response("/sections/real/doc", {"blocks": doc["blocks"]}, *store.hiding())
        values = {c["fact_id"]: c["value"] for b in masked["blocks"] for c in b["content"] if c["type"] == "chip"}
        self.assertTrue(all(values[f] is None for f in forced_blind | forced_plain))
        for it in inner:                                                   # a reader of the source decides correctly: accept the true ones, reject the planted ones
            store.decide(sid, "real", it["ref"], "reject" if it["item_id"] in challenges else "accept")
        self.assertEqual(store.finish(sid, "real")["result"], "PASS")
        again = store.start("real", "alice", items, seed="real-run-seed", assignment="A-second")                  # T-099: a wrong blind entry is a miss, even when the reviewer then types it right and does everything else right (T-100: a new assignment, so the tries start again)
        for it in store._sessions[again]["items"]:
            truth = X._graph_fact(forced, it["fact_id"])[0]
            if it["blind"]:
                self.assertFalse(store.blind(again, "real", it["ref"], truth + "1", truth)[0])
                self.assertTrue(store.blind(again, "real", it["ref"], truth, truth)[0])
            store.decide(again, "real", it["ref"], "reject" if it["item_id"] in challenges else "accept")
        missed = store.finish(again, "real")
        self.assertEqual((missed["result"], missed["misses"]), ("FAIL", str(len(blind_now))))
        print(f"\n[T-098] real run, forced items: {len(forced_blind)} asked blind, {len(blind_now)} still blind, {len(challenges)} planted of {len(forced_plain)} plain; blind entry, planted range, refs and masking hold; PASS")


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

    def test_a_condition_that_is_not_a_range_still_compares_the_label(self):
        """T-097 planted: the fact's condition is 25C/60%RH (no range), the cell says 20-25C CRT: the label CRT is not the fact's, so the check fails (before, it passed silently)."""
        fid = "M23-P8|25C/60%RH|storage_low|36"
        for fact in ({"attribute": "storage_low", "condition": "25C/60%RH"}, {"attribute": "storage_low"}):          # the condition from the fact row, and from inside the id
            r = evidence.check_highlight("condition", "20-25C CRT", "20", fid, fact)
            self.assertEqual(r[0], evidence.CHECK_FAILED, fact)
            self.assertTrue(r[1].startswith(evidence.CONDITION), r[1])
        self.assertEqual(evidence.check_highlight("condition", "20-25C", "20", fid, {"attribute": "storage_low", "condition": "25C/60%RH"})[0], evidence.PASS)      # no word on either side
        self.assertEqual(evidence.check_highlight("condition", "20-25C CRT", "20", fid, {"attribute": "storage_low", "condition": "25C CRT"})[0], evidence.PASS)   # the same word on both

    def test_an_unreadable_condition_is_a_missing_field(self):
        """T-097 planted: a condition that is neither a range nor a plain storage condition cannot be compared: MISSING_FIELD, never a pass."""
        for text in ("see protocol", "??", "25C/60%RH; 40C/75%RH", "20-"):
            r = evidence.check_highlight("condition", "20-25C CRT", "20", "M23-P8|x|storage_low|36", {"attribute": "storage_low", "condition": text})
            self.assertEqual(r[0], evidence.CHECK_FAILED, text)
            self.assertTrue(r[1].startswith(evidence.MISSING_FIELD), (text, r[1]))

    def test_a_range_with_no_label_still_compares_the_cells_label(self):
        """T-098 planted: the fact's condition is the range 20-25C (no word), the cell says 20-25C CRT: the cell's word is not the fact's, so it fails (before, a fact with no word passed any cell)."""
        fid = "M23-P8|20-25C|storage_low|36"
        r = evidence.check_highlight("condition", "20-25C CRT", "20", fid, {"attribute": "storage_low", "condition": "20-25C"})
        self.assertEqual(r[0], evidence.CHECK_FAILED)
        self.assertTrue(r[1].startswith(evidence.CONDITION), r[1])
        self.assertEqual(evidence.check_highlight("condition", "20-25C", "20", fid, {"attribute": "storage_low", "condition": "20-25C"})[0], evidence.PASS)
        self.assertEqual(evidence.check_highlight("condition", "20-25C CRT", "20", fid)[0], evidence.PASS)        # no fact row given: only the cell is parsed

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
