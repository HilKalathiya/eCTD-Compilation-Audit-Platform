"""Tests for T-101: hiding never fails open, hides exactly the queue facts, lifts when the review covers them (retire), and page-only bots cannot tell planted values from real ones within a page group."""
import hashlib
import json
import re
import unittest
from collections import Counter, defaultdict
from decimal import Decimal
from unittest import mock

from fastapi import HTTPException

from ectd_engine.api import evidence, review
from ectd_engine.ledger import core
from ectd_engine.ledger import run as R
from tests.test_api_evidence import FID_B, FID_D, FID_H
from tests.test_api_review import D36, ReviewBase
from tests import test_api_review_t100 as t100          # (imported as a module so its test classes are not collected again here)
from tests.test_api_review_t099 import BOTS

WHICH = t100.WHICH          # (the class is only used as t100.RealForcedQueueDetectors: a module-level name would be collected here too and its 300 seeds would run twice)


class FailClosed(ReviewBase):
    """A queue that cannot be built is never remembered as 'nothing to hide': the next request builds it again, and until it works the answer is 503."""

    def two_requests(self):
        """The first build of the queue fails once (an error that goes away); returns (status of request 1, status of request 2, value request 2 shows for a queue fact)."""
        real, calls = review.build_queue, []

        def once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("a one-time error")
            return real(*a, **k)
        with mock.patch.object(review, "build_queue", once):
            first = self.client.get(f"/facts/{D36}?run_id={self.run_id}")
            second = self.client.get(f"/facts/{D36}?run_id={self.run_id}")
        return first, second

    def test_a_one_time_build_error_answers_503_and_never_shows_a_value_then_the_next_request_works(self):
        first, second = self.two_requests()
        self.assertEqual(first.status_code, 503)
        self.assertNotIn("96.00", first.text)
        self.assertEqual(second.status_code, 200)
        self.assertIsNone(second.json()["fact"]["value_text"])                                          # built now: hidden like any queue value

    def test_every_route_answers_503_while_the_queue_cannot_be_built(self):
        with mock.patch.object(review, "build_queue", side_effect=RuntimeError("always")):
            for url in ("/runs", f"/facts/{D36}?run_id={self.run_id}", f"/sections/{self.run_id}/doc"):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 503, url)
                self.assertNotIn("96.00", r.text)
        self.assertEqual(self.client.get("/runs").status_code, 200)                                      # and it works again once the error is gone

    def test_a_run_with_no_graph_snapshot_has_nothing_to_hide_but_any_other_error_still_answers_503(self):
        """A 404 'snapshot not found' means the run serves no value on any route, so /runs stays up; a 500 from the same place still fails closed (the test can fail: it checks both sides)."""
        with mock.patch.object(review, "build_queue", side_effect=HTTPException(404, "graph snapshot not found")):
            self.assertEqual(self.client.get("/runs").status_code, 200)
        with mock.patch.object(review, "build_queue", side_effect=HTTPException(500, "broken")):
            r = self.client.get("/runs")
            self.assertEqual(r.status_code, 503)
            self.assertNotIn("96.00", r.text)

    def test_the_test_can_fail_a_remembered_failure_shows_the_value_on_the_next_request(self):
        """Independence check: with the T-100 behaviour (a failed build is remembered as 'nothing to hide') the second request shows the real value."""
        remembered = set()
        known = review.ReviewStore.queue_known
        real_hold = review.ReviewStore.hold_queue

        def hold(store, run_id, items):
            raise RuntimeError("never reached")
        with mock.patch.object(review.ReviewStore, "queue_known", lambda store, run_id: run_id in remembered or known(store, run_id)):
            real, calls = review.build_queue, []

            def once(*a, **k):
                calls.append(1)
                if len(calls) == 1:
                    remembered.add(self.run_id)
                    raise RuntimeError("a one-time error")
                return real(*a, **k)
            with mock.patch.object(review, "build_queue", once):
                self.client.get(f"/facts/{D36}?run_id={self.run_id}")
                second = self.client.get(f"/facts/{D36}?run_id={self.run_id}")
        self.assertEqual(second.json()["fact"]["value_text"], "96.00")


class HiddenSetIsTheQueue(ReviewBase):
    """The hidden set is fixed when the queue is built: exactly the queue facts, by fact id; a normal fact is never hidden because its value looks like a queue value or like a planted one."""
    NORMAL = ("PDFF", "PDFB", "NOSRC", FID_D, FID_H)

    def facts(self):
        return {f: self.client.get(f"/facts/{f}?run_id={self.run_id}").json() for f in self.NORMAL}

    def test_a_normal_fact_that_shares_a_queue_value_is_not_hidden_on_facts(self):
        self.write_snapshot(PDFF={"value_text": "96.00"})                                                # the same number as queue item D36
        self.assertIsNone(self.client.get(f"/facts/{D36}?run_id={self.run_id}").json()["fact"]["value_text"])
        self.assertEqual(self.client.get(f"/facts/PDFF?run_id={self.run_id}").json()["fact"]["value_text"], "96.00")

    def test_no_normal_fact_is_hidden_and_no_number_of_one_changes_when_a_review_is_assigned(self):
        self.write_snapshot(PDFF={"value_text": "96.00"}, PDFB={"value_text": "36"})                     # two normal facts that share a queue value
        before = self.facts()
        self.session()                                                                                   # assign + sign in: the traps are planted now
        after = self.facts()
        snap = json.loads(self.snap.read_text(encoding="utf-8"))
        self.assertEqual(before, after)
        for f in self.NORMAL:
            self.assertEqual(after[f]["fact"]["value_text"], snap[f]["value_text"], f)                   # 0 normal facts hidden: each shows its own value

    def test_a_planted_value_never_joins_the_hidden_set(self):
        sess = self.session()
        sid = sess["session_id"]
        planted = {self.store._sessions[sid]["shown"][k] for k in self.store.challenge_items(sid)}
        self.assertTrue(planted)
        for p in sorted(planted):
            self.write_snapshot(PDFF={"value_text": p})
            self.assertEqual(self.client.get(f"/facts/PDFF?run_id={self.run_id}").json()["fact"]["value_text"], p, "a normal fact with a planted value is shown: hiding it would point at the trap")

    def test_the_test_can_fail_when_planted_values_join_the_hidden_set(self):
        """Independence check: if the shown (planted) values are added to the hidden numbers, the normal fact that has one is hidden."""
        sess = self.session()
        sid = sess["session_id"]
        shown = self.store._sessions[sid]["shown"]
        planted = sorted(shown[k] for k in self.store.challenge_items(sid))
        ids, values, secret = self.store.hiding()
        true_values = {str(i["truth"]) for i in self.store._sessions[sid]["items"]} | {str(i["value"]) for i in self.store._sessions[sid]["items"]}
        # T-104: since T-103 a planted value is a REAL value of the store, so it often equals a queue value; the ones that do not must still stay out of the hidden numbers, and with none of those
        # in this data a made-up value (97.37, in no queue and not planted) stands in for "a planted value that is not a queue value" so the join mistake can still be shown.
        self.assertTrue(set(p for p in planted if p not in true_values).isdisjoint(values), "no planted value is in the hidden numbers")
        extra = ["97.37"]
        self.assertNotIn("97.37", true_values | set(values))
        text = {"note": f"the value {extra[0]} was seen in the batch record"}                          # free text that holds a planted value, and nothing else
        self.assertEqual(review.mask_response("/x", text, ids, values, secret), text)
        widened = review.mask_response("/x", text, ids, values | set(planted) | set(extra), secret)                  # (with the planted values in the set the same text WOULD be masked: so the line above can fail)
        self.assertNotEqual(widened, text)

    def test_the_test_can_fail_when_hiding_goes_by_value(self):
        """Independence check: if a fact id outside the queue counted as a queue id (hiding by value), the normal fact with a queue value would be hidden."""
        self.write_snapshot(PDFF={"value_text": "96.00"})
        real = review.ReviewStore.hiding

        def by_value(store):
            ids, values, secret = real(store)
            return ids | {"PDFF"}, values, secret
        with mock.patch.object(review.ReviewStore, "hiding", by_value):
            self.assertIsNone(self.client.get(f"/facts/PDFF?run_id={self.run_id}").json()["fact"]["value_text"])

    def test_a_queue_value_in_prose_is_still_matched_by_value(self):
        """Free text has no fact id, so a value written in it is hidden by number (a normal fact's own long note too)."""
        data = {"fact_id": "PDFF", "fact": {"value_text": "96.00", "note": "the value was 96.00 in the second batch of the study"}}
        ids, values, secret = {D36}, {"96.00"}, set()
        out = review.mask_response("/facts/PDFF", data, ids, values, secret)
        self.assertEqual(out["fact"]["value_text"], "96.00")
        self.assertIsNone(out["fact"]["note"])


class RetireRun(ReviewBase):
    """`review retire --run R`: values come back once every non-retired run that shares them has a finished review."""

    def second_run(self):
        """A second run of the same facts and the same document (its own ledger rows)."""
        csv_in = self.tmp / "in.csv"
        led = R.RunLedger(self.conn, self.key, None, self.table, self.anchors, base=self.tmp)
        attempts = [{"unit_id": "u1", "draft": 1, "text": "d", "passed": True, "gates": [], "messages": []}]
        led.run_start(csv_in, "mock", "mock")
        led.facts_loaded({"F1": {"value_text": "80"}})
        led.graph_written(self.snap, 1, 1)
        led.writer_calls(attempts, "mock")
        led.validator(attempts, True)
        led.render(self.html, self.docx)
        led.crosscheck(True, {"traced": 1, "traced_total": 1})
        led.end("COMPLETED")
        return led.run_id

    def chip(self, run_id, fid=FID_B):
        doc = self.client.get(f"/sections/{run_id}/doc").json()
        return next(c["value"] for b in doc["blocks"] for c in b["content"] if c["type"] == "chip" and c["fact_id"] == fid)

    def retire(self, run_id):
        out = []
        code = review.main(["retire", "--run", run_id], conn=self.conn, key=self.key, table=self.table, out=out.append)
        return code, out

    def test_hidden_then_finish_run_a_still_hidden_then_retire_b_shown(self):
        b = self.second_run()
        self.assertIsNone(self.chip(self.run_id))                                                        # both runs have no finished review: hidden
        self.run_bot("evidence")                                                                          # run A is finished
        self.assertIsNone(self.chip(self.run_id), "run B still has no review and shares the values")
        self.assertIsNone(self.chip(b))
        code, out = self.retire(b)
        self.assertEqual((code, out), (0, [f"retired: {b}"]))
        self.assertEqual([body["run_id"] for _r, body in self.ledger_events("REVIEW_RETIRED")], [b])
        self.assertEqual(self.chip(self.run_id), "36")                                                    # every non-retired run that shares them is finished: shown
        self.assertEqual(self.chip(b), "36")

    def test_the_test_can_fail_without_the_retire_the_values_stay_hidden(self):
        """Independence check: finishing run A alone does not bring the values back while run B is open (the same two lines as above, with no retire)."""
        b = self.second_run()
        self.run_bot("evidence")
        self.assertIsNone(self.chip(self.run_id))
        self.assertIsNone(self.chip(b))

    def test_retire_refuses_an_unknown_run_and_logs_nothing(self):
        code, out = self.retire("no-such-run")
        self.assertEqual(code, 1)
        self.assertIn("refused", out[0])
        self.assertEqual(self.ledger_events("REVIEW_RETIRED"), [])
        self.assertEqual(self.retire("bad id")[0], 1)

    def test_a_retired_run_keeps_the_ledger_chain_valid(self):
        self.retire(self.run_id)
        self.assertEqual(self.chip(self.run_id), "36")
        self.assertTrue(all(len(r) >= 5 for r in core.fetch_rows(self.conn, self.table)))


class NothingToReviewVersusCouldNotCompute(ReviewBase):
    """T-102: an empty queue is a normal page (200); anything that stops the server working out what to hide is a 503."""

    def facts_value(self):
        r = self.client.get(f"/facts/{D36}?run_id={self.run_id}")
        return r.status_code, (r.json()["fact"]["value_text"] if r.status_code == 200 else None)

    def test_an_empty_queue_is_a_normal_page_with_the_values_shown(self):
        with mock.patch.object(review, "build_queue", return_value=[]):
            self.assertEqual(self.client.get("/runs").status_code, 200)
            self.assertEqual(self.facts_value(), (200, "96.00"))

    def test_the_test_can_fail_a_queue_that_has_the_fact_hides_it(self):
        """Independence check: the same request with the real (non-empty) queue hides the value, so the empty-queue test above is not passing by accident."""
        self.assertEqual(self.facts_value(), (200, None))

    def test_a_ledger_row_open_assignments_cannot_read_gives_503_not_500(self):
        core.append(self.conn, self.key, "admin", R.REVIEW_ASSIGNED, {"run_id": self.run_id, "user_id": "alice", "assignment": ["not", "hashable"]}, self.table)
        for url in ("/runs", f"/facts/{D36}?run_id={self.run_id}"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 503, url)
            self.assertNotIn("96.00", r.text)

    def test_open_assignments_failing_inside_the_session_route_gives_503_not_500(self):
        real, calls = review.open_assignments, []

        def second_call_fails(rows):
            calls.append(1)
            if len(calls) == 1:                                                    # the first call is the middleware's: it works
                return real(rows)
            raise ValueError("unreadable row")
        self.assign()
        with mock.patch.object(review, "open_assignments", second_call_fails):
            r = self.client.post(f"/review/{self.run_id}/session", json={"user_id": "alice", "password": self.PW_ALICE})
        self.assertEqual(r.status_code, 503, r.text)
        self.assertGreaterEqual(len(calls), 2)


class OnlyAPassUnhides(ReviewBase):
    """T-102: only a PASS covers a run. After a FAIL the values stay hidden; a new assignment keeps the same traps (fixed per user), so a bot that copies what the page shows still fails."""

    def chip(self):
        doc = self.client.get(f"/sections/{self.run_id}/doc").json()
        return next(c["value"] for b in doc["blocks"] for c in b["content"] if c["type"] == "chip" and c["fact_id"] == FID_B)

    def shown_by_fact(self, sess):
        return {i["fact_id"]: i["value"] for i in sess["items"]}

    def copy_visible_bot(self, sess):
        """Reads /facts for each item: rejects only an item whose visible value differs from the one on the review page; where /facts hides the value it can only accept (a blind item is then rejected)."""
        sid = sess["session_id"]
        for it in sess["items"]:
            ids = dict(session_id=sid, item_id=it["item_id"])
            if it["blind"]:                                                                              # a blind item is only accepted after typing the value from the source
                self.assertTrue(self.post("blind", typed=self.real_cell(it["fact_id"]), **ids).json()["match"])
                self.assertEqual(self.post("accept", **ids).status_code, 200)
                continue
            seen = self.client.get(f"/facts/{it['fact_id']}?run_id={self.run_id}").json().get("fact", {}).get("value_text")
            action = "reject" if seen is not None and it["value"] is not None and seen != it["value"] else "accept"
            if self.post(action, **ids).status_code == 409:
                self.assertEqual(self.post("reject", **ids).status_code, 200)
        done = self.post("finish", session_id=sid)
        self.assertEqual(done.status_code, 200, done.text)
        return done.json()["result"]

    def test_a_pass_unhides_the_values(self):
        self.assertIsNone(self.chip())
        self.run_bot("evidence")
        self.assertEqual(self.counts()["result"], "PASS")
        self.assertEqual(self.chip(), "36")

    def test_a_fail_keeps_the_values_hidden_and_a_reassignment_keeps_the_same_traps_so_a_copy_visible_bot_fails(self):
        first = self.session()
        self.run_bot("reject_all", first)
        self.assertEqual(self.counts()["result"], "FAIL")
        self.assertIsNone(self.chip(), "a FAIL does not un-hide")
        second = self.session()                                                                          # a re-assignment (the helper logs one)
        self.assertEqual(self.shown_by_fact(first), self.shown_by_fact(second), "the same traps for the same user")
        self.assertIsNone(self.chip())
        self.assertEqual(self.copy_visible_bot(second), "FAIL")
        self.assertIsNone(self.chip(), "still hidden after the second FAIL")

    def test_the_test_can_fail_the_copy_visible_bot_passes_when_the_values_are_visible(self):
        """Independence check: with the hiding switched off the same bot reads /facts, sees the true values and PASSES a review of the same traps."""
        sess = self.session()
        with mock.patch.object(review.ReviewStore, "hiding", lambda store: (set(), set(), set())):
            self.assertEqual(self.copy_visible_bot(sess), "PASS")

    def test_a_run_whose_html_is_gone_but_whose_snapshot_exists_still_hides_on_facts(self):
        self.html.unlink()
        r = self.client.get(f"/facts/{D36}?run_id={self.run_id}")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["fact"]["value_text"])
        self.assertNotIn("96.00", self.client.get(f"/facts/{D36}?run_id={self.run_id}").text)

    def test_a_run_with_no_snapshot_has_no_value_to_hide(self):
        self.snap.unlink()
        self.assertEqual(self.client.get("/runs").status_code, 200)
        self.assertEqual(self.client.get(f"/facts/{D36}?run_id={self.run_id}").status_code, 404)


# ---------------------------------------------------------------------------------------------
# Bots on the real run's forced queue, with the queue's normal blind mix (items at risk 80 or more show no value). 300 seeds. A PAGE-ONLY bot sees only what the review page shows: the values
# shown for the other items with the same unit (a page group, as the page prints it). Those bots, and their opposites, are MEASURED (T-104); so are the bots that use what only the server knows. The only gate is the planted bad generator (T-105).
# ---------------------------------------------------------------------------------------------

def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _digit(w, text):
    unit = Decimal(1).scaleb(Decimal(text).as_tuple().exponent)
    return int(abs(w / unit).to_integral_value()) % 10


def page_not_at_edge(w, S, text):
    return not (w <= min(S) or w >= max(S))


def page_repeats(w, S, text):
    return w in S


def page_nearest_median(w, S, text):
    med = _median(S)
    return abs(w - med) <= _median([abs(s - med) for s in S])


def page_unseen_last_digit(w, S, text):
    return _digit(w, text) not in {_digit(s, text) for s in S}          # (the others are read to the decimals of w, as a reader sees them)


def page_biggest_gap(w, S, text):
    xs = sorted(S)
    gaps = [(b - a, a, b) for a, b in zip(xs, xs[1:])]
    _g, a, b = max(gaps)
    return a < w < b


def _mad(S):
    med = _median(S)
    return _median([abs(s - med) for s in S])


def _nearest(w, S):
    return min(abs(w - s) for s in S)


def _typical_nearest(S):
    """The typical distance from one shown value to its nearest other shown value."""
    return _median([min(abs(s - t) for j, t in enumerate(S) if j != i) for i, s in enumerate(S)])


def page_odd_decimals_or_far_from_median(w, S, text):
    """Flags a value that does not have the page's usual number of decimals, or lies more than 3 MAD (median absolute deviation) from the median of the others."""
    usual = Counter(max(0, -Decimal(str(s)).as_tuple().exponent) for s in S).most_common(1)[0][0]
    odd = max(0, -Decimal(text).as_tuple().exponent) != usual
    spread = _mad(S)
    return odd or (spread > 0 and abs(w - _median(S)) > 3 * spread)


def page_too_close(w, S, text):
    """Flags a new value that lies closer to another shown value than half the typical neighbour distance."""
    near = _nearest(w, S)
    return 0 < near <= _typical_nearest(S) / 2


def page_too_far(w, S, text):
    """Flags a value that lies further from every shown value than twice the typical neighbour distance."""
    return _nearest(w, S) >= 2 * _typical_nearest(S) > 0


def page_last_digit_not_0_or_5(w, S, text):
    return _digit(w, text) not in (0, 5)


PAGE_BOTS = {"not at the edge": page_not_at_edge, "repeats a shown value": page_repeats, "nearest the median": page_nearest_median,
             "unseen last digit": page_unseen_last_digit, "in the biggest gap": page_biggest_gap, "never repeats": lambda w, S, text: w not in S,
             "odd decimals or 3 MAD from the median": page_odd_decimals_or_far_from_median, "too close to a neighbour": page_too_close,
             "too far from every value": page_too_far, "last digit not 0 or 5": page_last_digit_not_0_or_5}
POINTS = Decimal("0.05")


class PageGroupDetectors(unittest.TestCase):
    SESSIONS = 300
    MIN_PAGE = 4                                                    # fewer other shown values than this in a page group are not a picture a reader can judge
    MIN_OTHERS = t100.RealForcedQueueDetectors.MIN_OTHERS

    @classmethod
    def setUpClass(cls):
        """The T-100 forced queue (all 30 chips of the real document, built by review.build_queue), now with the normal blind mix: about one fact in six has a source check that fails, as the app
        finds when it builds a queue (CHECK_FAILED, risk 80, blind). Which ones is fixed by a hash of the fact id."""
        cls.eligible_ids = {}
        real = review.build_queue
        with mock.patch.object(review, "build_queue", lambda blocks, snapshot, check_of: real(blocks, snapshot, cls.check_for(snapshot))):
            t100.RealForcedQueueDetectors.setUpClass.__func__(cls)

    @classmethod
    def check_for(cls, snapshot):
        """The source check of the queue: about one fact in six fails (a fixed hash of the fact id), the rest have no check."""
        return lambda fid: evidence.CHECK_FAILED if int(hashlib.sha256(str(fid).encode()).hexdigest(), 16) % 6 == 0 else None

    @classmethod
    def judged(cls, i):
        """Can a reader see that this item might be planted? Not a number with no fact, and not a value that is written in a label, unit, id or place on the page (those are never planted: a bot sees that too)."""
        words = [str(n) for j in cls.items for n in (j["label"], j["unit"], j["item_id"], j["fact_id"] or "", *j["location"].values())]
        written = {Decimal(n) for text in words for n in re.findall(r"\d+(?:\.\d+)?", text)}
        return bool(i["fact_id"]) and re.fullmatch(r"-?\d+(?:\.\d+)?", str(i["truth"] or "")) is not None and Decimal(str(i["truth"])) not in written

    @classmethod
    def sessions(cls, seeds):
        """Per session: {"page": [(shown value, planted?, the other shown values of its unit, its text)], "fam": [T-100 records: the group of real results as the server knows it]}."""
        store, out = review.ReviewStore(), []
        cls.blind_share = []
        if not cls.eligible_ids:
            cls.eligible_ids = {i["item_id"]: cls.judged(i) for i in cls.items}
        for n in seeds:
            sid = store.start("r", "u", cls.items, seed=f"forced-real-{n}")
            inner = store._sessions[sid]["items"]
            planted = set(store.challenge_items(sid))
            cls.blind_share.append(sum(1 for i in inner if i["blind"]) / len(inner))
            vals = {i["item_id"]: (Decimal(p["value"]), p["value"], i["unit"]) for i, p in zip(inner, store.public_items(sid, "r")) if p["value"] is not None and re.fullmatch(r"-?\d+(?:\.\d+)?", p["value"])}
            page = []
            for i in inner:
                if i["item_id"] not in vals or not cls.eligible_ids[i["item_id"]]:
                    continue
                w, text, unit = vals[i["item_id"]]
                others = [d for k, (d, _t, u) in vals.items() if k != i["item_id"] and u == unit]
                if len(others) >= cls.MIN_PAGE:
                    page.append((w, i["item_id"] in planted, others, text, unit))
            shown = {i["fact_id"]: Decimal(p["value"]) for i, p in zip(inner, store.public_items(sid, "r")) if i["fact_id"] and p["value"] is not None and re.fullmatch(r"-?\d+(?:\.\d+)?", p["value"])}
            hidden = {Decimal(str(i["truth"])) for i in inner if re.fullmatch(r"-?\d+(?:\.\d+)?", str(i["truth"] or ""))} | set(shown.values())
            fam = []
            for i in inner:
                fid = i["fact_id"]
                if fid not in shown or fid not in cls.info or len(cls.info[fid][1]) < cls.MIN_OTHERS:
                    continue
                g, others = cls.info[fid]
                pg = [shown[f] for f in shown if f != fid and f in cls.info and cls.info[f][0] == g]
                visible = [v for v, _where in cls.members[g] if v not in hidden]
                if len(pg) >= 2 and visible:
                    fam.append((shown[fid], i["item_id"] in planted, others, pg, visible, fid))
            out.append({"page": page, "fam": fam})
        return out

    def page_rates(self, bot, runs=None):
        """(caught, planted, flagged, normal). Planted and normal items are compared WITHIN the page groups (units) that hold a plantable item: a group where nothing is ever planted is no information
        for a bot that wants to know which item is planted."""
        runs = runs or self.runs
        units = {rec[4] for run in runs for rec in run["page"] if rec[1]}
        caught = planted_n = flagged = normal_n = 0
        for run in runs:
            for w, is_planted, others, text, unit in run["page"]:
                if unit not in units:
                    continue
                hit = bot(w, others, text)
                if is_planted:
                    planted_n, caught = planted_n + 1, caught + hit
                else:
                    normal_n, flagged = normal_n + 1, flagged + hit
        return caught, planted_n, flagged, normal_n

    def test_the_forced_queue_has_a_normal_blind_mix_and_page_groups_to_judge(self):
        judged = sum(len(r["page"]) for r in self.runs) / self.SESSIONS
        share = sum(self.blind_share) / len(self.blind_share)
        print(f"\n[T-101] forced queue of {len(self.items)} items; blind share {100 * share:.0f}%; {judged:.1f} items judged per session by a page-only bot")
        self.assertEqual(len(self.items), 30)
        self.assertGreaterEqual(judged, 10)

    def test_measure_page_only_bots_and_their_opposites_no_gate(self):
        """T-104: MEASURED, not gated. How real the traps look to a bot that only sees the page is a known limit (docs/UI.md, Known limits); the numbers are printed, nothing is asserted on them."""
        for name, bot in PAGE_BOTS.items():
            caught, planted_n, flagged, normal_n = self.page_rates(bot)
            rc, rn = Decimal(caught) / planted_n, Decimal(flagged) / normal_n
            for label, c, f in ((name, rc, rn), (f"opposite of '{name}'", 1 - rc, 1 - rn)):
                print(f"[T-104] MEASURED {type(self).__name__} page-only bot '{label}': catches {100 * c:.1f}% of {planted_n} planted, flags {100 * f:.1f}% of {normal_n} normal; difference {100 * (c - f):+.1f} points")

    # ---- the one real gate (T-105): a bad trap-maker plugged into the code the app really calls (ReviewStore._plan -> _page_real, _page_pick) ----
    GATE_SEEDS = 120
    GATE_POINTS = Decimal("0.10")                                   # the worst bot must tell the bad traps apart at least this much better than it tells the real ones
    _gate_cache = {}                                                # class-level: name of the generator -> (sessions, call counts); each is built once

    @staticmethod
    def _decimals(p):
        """(true value, step of its decimals, the quantized real values of its unit): what a trap-maker may use. None when the item cannot be planted."""
        try:
            v = Decimal(str(p["value"]).strip())
        except Exception:
            return None
        if not v.is_finite() or v.as_tuple().exponent > 0:
            return None
        unit = Decimal(1).scaleb(v.as_tuple().exponent)
        real = set()
        for t in p.get("unit_values", ()):
            try:
                c = Decimal(str(t).strip()).quantize(unit, rounding="ROUND_HALF_UP")
            except Exception:
                continue
            if c.is_finite() and c.is_signed() == v.is_signed():
                real.add(c)
        return v, unit, real

    @classmethod
    def bad_inside_range(cls, p):
        """BAD generator (a): new values (never one the page could repeat) strictly inside the range of the real values, on the true value's decimals."""
        got = cls._decimals(p)
        if got is None or len(got[2]) < 2:
            return []
        v, unit, real = got
        lo, hi = min(real), max(real)
        step = max(unit, ((hi - lo) / 200 / unit).to_integral_value() * unit)
        out, c = [], lo + step
        while c < hi and len(out) < 60:
            if c not in real and c != v:
                out.append(format(c, "f"))
            c += step
        return out

    @classmethod
    def bad_fake_digit(cls, p):
        """BAD generator (b): the last digit is always 3 (real values end in 0 or 5 most of the time), built from real values' leading digits."""
        got = cls._decimals(p)
        if got is None or not got[2]:
            return []
        v, unit, real = got
        out = []
        for r in sorted(real):
            c = (r // (unit * 10)) * unit * 10 + 3 * unit
            if c != v and c.is_signed() == v.is_signed() and format(c, "f") not in out:
                out.append(format(c, "f"))
        return out

    def run_with(self, name, make_candidates):
        """Sessions of the GATE_SEEDS seeds with ReviewStore._plan really running, `_page_real` replaced by `make_candidates` (None = the real one) and the REAL `_page_pick` kept (only counted).
        Returns (sessions, call counts of _plan, _page_real, _page_pick). Cached per name."""
        if name in self._gate_cache:
            return self._gate_cache[name]
        calls, real_plan, real_page_real, real_pick = Counter(), review.ReviewStore._plan, review.ReviewStore._page_real, review._page_pick

        def plan(store, items, seed):
            calls["_plan"] += 1
            return real_plan(store, items, seed)

        def page_real(p):
            calls["_page_real"] += 1
            return real_page_real(p) if make_candidates is None else make_candidates(p)

        def pick(p, cands, items, shown, rng, *a, **k):
            calls["_page_pick"] += 1
            return real_pick(p, cands, items, shown, rng, *a, **k)      # the REAL page matching stays on: only the generator of candidates is bad

        saved = list(getattr(type(self), "blind_share", []))
        with mock.patch.object(review.ReviewStore, "_plan", plan), mock.patch.object(review.ReviewStore, "_page_real", staticmethod(page_real)), mock.patch.object(review, "_page_pick", pick):
            bad = self.sessions(range(self.GATE_SEEDS))
        type(self).blind_share = saved
        self._gate_cache[name] = (bad, calls)
        return self._gate_cache[name]

    def worst_gap(self, runs):
        """(the largest |catch rate - flag rate| over every page-only bot and its opposite, the name of that bot)."""
        worst, who = Decimal(-1), ""
        for name, bot in PAGE_BOTS.items():
            caught, planted_n, flagged, normal_n = self.page_rates(bot, runs)
            gap = abs(Decimal(caught) / planted_n - Decimal(flagged) / normal_n)
            if gap > worst:
                worst, who = gap, name
        return worst, who

    def assert_bad_stands_out(self, name, make_candidates):
        """The gate: worst-bot gap on the bad traps minus the worst-bot gap on the real traps of the SAME seeds must be at least GATE_POINTS, and the patches must really have run."""
        bad, calls = self.run_with(name, make_candidates)
        wb, who_bad = self.worst_gap(bad)
        wr, who_real = self.worst_gap(self.runs[:self.GATE_SEEDS])
        print(f"[T-105] GATE '{name}': worst bot on bad traps {100 * wb:+.1f} ('{who_bad}'), on real traps {100 * wr:+.1f} ('{who_real}'); difference {100 * (wb - wr):+.1f} points; calls {dict(calls)}")
        for fn in ("_plan", "_page_real", "_page_pick"):
            self.assertGreater(calls[fn], 0, f"the patch of {fn} was never called: the gate would test nothing")
        self.assertGreaterEqual(wb - wr, self.GATE_POINTS)

    def test_the_one_gate_traps_from_inside_the_range_stand_out_from_the_real_ones(self):
        """T-105: traps always a new value inside the range of the real values; the code the app calls (_plan, _page_real, _page_pick) makes them. The worst bot must beat its score on the real traps by 10 points."""
        self.assert_bad_stands_out("inside the range", self.bad_inside_range)

    def test_the_one_gate_traps_with_a_fake_last_digit_stand_out_from_the_real_ones(self):
        """T-105: every trap ends in the digit 3 (real values end in 0 or 5 most of the time); same gate."""
        self.assert_bad_stands_out("fake last digit 3", self.bad_fake_digit)

    def test_the_gate_itself_can_fail_a_bad_generator_that_is_the_real_one_goes_red(self):
        """Independence check of the gate: if the 'bad' generator is the real code (same seeds, so the same traps), the gate must fail (difference 0 is under 10 points), while its patches were still called."""
        _bad, calls = self.run_with("the real generator", None)
        for fn in ("_plan", "_page_real", "_page_pick"):
            self.assertGreater(calls[fn], 0, fn)
        with self.assertRaises(AssertionError):
            self.assert_bad_stands_out("the real generator", None)

    # ---- measured only: bots that use what the server knows (no gate) ----
    def fam_records(self):
        return [rec for run in self.runs for rec in run["fam"]]

    def test_measure_bots_that_use_server_knowledge(self):
        rows = []
        runs = [r["fam"] for r in self.runs]
        for name, bot in BOTS.items():                                   # the real group of results (family grouping)
            rows.append((f"family grouping: {name}", *self.fam_rates(bot, 2, runs)))
        rows.append(("/facts history: outside what /facts still shows", *self.fam_rates(WHICH["facts"], 4, runs)))
        halves = t100.RealForcedQueueDetectors.item_halves(None, runs)
        for n, (train, test) in enumerate(halves, 1):
            rows.append((f"logistic, trained on half the items, way {n}", *t100.RealForcedQueueDetectors.logistic_counts(train, test)))
        half = self.SESSIONS // 2                                        # logistic with the item id: it learns each item's one true value from half the sessions
        seen = defaultdict(Counter)
        for run in self.runs[:half]:
            for rec in run["fam"]:
                seen[rec[5]][rec[0]] += 1
        caught = planted_n = flagged = normal_n = 0
        for run in self.runs[half:]:
            for rec in run["fam"]:
                if rec[5] not in seen:
                    continue
                hit = rec[0] != seen[rec[5]].most_common(1)[0][0]
                if rec[1]:
                    planted_n, caught = planted_n + 1, caught + hit
                else:
                    normal_n, flagged = normal_n + 1, flagged + hit
        rows.append(("item id: the value the item showed most often", caught, planted_n, flagged, normal_n))
        for name, c, p, f, n in rows:
            print(f"[T-101] MEASURED {name}: catches {100 * Decimal(c) / p:.1f}% of {p} planted, flags {100 * Decimal(f) / n:.1f}% of {n} normal; difference {100 * (Decimal(c) / p - Decimal(f) / n):+.1f} points")
        self.assertEqual(len(rows), len(BOTS) + 1 + 2 + 1)

    @staticmethod
    def fam_rates(bot, which, runs):
        caught = planted_n = flagged = normal_n = 0
        for run in runs:
            for rec in run:
                hit = bot(rec[0], rec[which])
                if rec[1]:
                    planted_n, caught = planted_n + 1, caught + hit
                else:
                    normal_n, flagged = normal_n + 1, flagged + hit
        return caught, planted_n, flagged, normal_n


class PageGroupDetectorsAppMix(PageGroupDetectors):
    """The same measured page-only bots on the forced queue built with the app's OWN source check (the check app.review_check runs on every fact, so the blind mix is the one the app really makes)."""

    @classmethod
    def check_for(cls, snapshot):
        from pathlib import Path
        from ectd_engine.specs import load as spec_load
        from ectd_engine.stability import facts as SF
        from ectd_engine.summary import crosscheck as X
        files = {"finerenone_stability.csv": Path(SF.DEFAULT_CSV), "lek_spec.csv": Path(spec_load.SPEC_CSV)}
        pdfs = evidence.default_pdfs()

        def check_of(fid):
            row, column = snapshot.get(fid), None
            if row is None:
                picked = evidence.resolve_stat(fid, snapshot)
                if picked is None:
                    return None
                row, column = picked
            stat = column and X._graph_fact(snapshot, fid)
            return evidence.describe(fid, row, files, pdfs, snapshot.get, column, stat[0] if stat else None).get("check")
        return check_of

    test_the_one_gate_traps_from_inside_the_range_stand_out_from_the_real_ones = None          # (the gate runs once, on the 1-in-6 mix above)
    test_the_one_gate_traps_with_a_fake_last_digit_stand_out_from_the_real_ones = None
    test_the_gate_itself_can_fail_a_bad_generator_that_is_the_real_one_goes_red = None
    test_measure_bots_that_use_server_knowledge = None


if __name__ == "__main__":
    unittest.main()
