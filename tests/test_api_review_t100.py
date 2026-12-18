"""Tests for T-100: queue values hidden from the moment the queue is built, a replaced session has no result, blind tries count per assignment, and eleven detector bots on the REAL run's forced queue."""
import json
import random
import re
import unittest
from collections import defaultdict
from decimal import Decimal
from unittest import mock

from ectd_engine.api import evidence, review, section_doc
from ectd_engine.api.app import create_app
from tests import test_api_evidence as evidence_tests          # (as a module: a test class imported by name is collected again here and runs twice)
from tests.test_api_evidence import FID_A, FID_B
from tests.test_api_review import D24, D36, ReviewBase
from tests.test_api_review_t099 import (BOTS, features, last_digit, median, score_logistic, train_logistic)
from fastapi.testclient import TestClient


class HiddenFromTheQueue(ReviewBase):
    """The values of a queue are hidden from the moment the queue is built, for everyone, until a finished review covers the run."""

    def chips(self):
        doc = self.client.get(f"/sections/{self.run_id}/doc").json()
        return {c["fact_id"]: c["value"] for b in doc["blocks"] for c in b["content"] if c["type"] == "chip"}

    def pre_assignment_bot(self):
        """Reads the document and the facts BEFORE anything is assigned, then (once assigned and signed in) flags every shown value that differs from what it read. Returns (read, flagged, traps)."""
        read = {f: v for f, v in self.chips().items() if v is not None}
        for fid in (FID_B, D36, D24):
            value = self.client.get(f"/facts/{fid}?run_id={self.run_id}").json()["fact"]["value_text"]
            if value is not None:
                read[fid] = value
        sess = self.session()
        flagged = {i["item_id"] for i in sess["items"] if i["fact_id"] in read and i["value"] is not None and read[i["fact_id"]] != i["value"]}
        return read, flagged, set(self.store.challenge_items(sess["session_id"]))

    def test_the_pre_assignment_bot_reads_nothing_and_finds_no_trap(self):
        read, flagged, traps = self.pre_assignment_bot()
        self.assertEqual((read, flagged), ({}, set()))
        self.assertEqual(len(traps), 3)

    def test_the_pre_assignment_bot_does_work_when_the_hiding_starts_only_at_the_assignment(self):
        """Independence check: with the T-099 behaviour (hiding from the assignment on) the same bot reads every true value and finds every trap."""
        with mock.patch.object(review.ReviewStore, "hold_queue", lambda *a, **k: None), mock.patch.object(review.ReviewStore, "hold_assignment", lambda *a, **k: None):
            read, flagged, traps = self.pre_assignment_bot()
        self.assertTrue(read)
        self.assertEqual(flagged, traps)

    def test_facts_and_the_document_are_hidden_with_no_assignment_and_no_session(self):
        self.assertEqual({v for f, v in self.chips().items() if f in (FID_B, D36, D24)}, {None})
        self.assertIsNone(self.client.get(f"/facts/{D36}?run_id={self.run_id}").json()["fact"]["value_text"])
        self.assertEqual(self.client.get("/facts/PDFF?run_id=" + self.run_id).json()["fact"]["value_text"], "0.15")          # a fact that is not in a queue is untouched

    def test_a_finished_review_covers_the_run_and_the_values_come_back(self):
        sid, _done = self.run_bot("evidence")
        self.assertEqual(self.chips()[FID_B], "36")

    def test_a_run_that_is_not_covered_stays_hidden_after_another_runs_review(self):
        """A finished review covers ITS run only: the values of a run that has no finished review stay hidden."""
        self.assertIsNone(self.chips()[FID_B])
        sid, _done = self.run_bot("evidence")
        self.assertEqual(self.chips()[FID_B], "36")
        self.assign()                                                                                  # a new review of the same run (a retry): hidden again until it is finished
        self.assertIsNone(self.chips()[FID_B])

    def test_a_ledger_that_cannot_be_read_serves_nothing(self):
        """Fail closed: if the ledger cannot be read nothing is known about what to hide, so no route answers (except the source routes)."""
        good = self.settings.conn_factory

        def broken():
            raise RuntimeError("no ledger")
        self.settings.conn_factory = broken
        try:
            r = self.client.get("/runs")
            self.assertEqual(r.status_code, 503)
            self.assertIn("ledger", r.json()["detail"])
            self.assertEqual(self.client.get(f"/facts/{D36}?run_id={self.run_id}").status_code, 503)
            self.assertEqual(self.client.get("/evidence-file/TESTPDF").status_code, 200)
        finally:
            self.settings.conn_factory = good
        self.assertEqual(self.client.get("/runs").status_code, 200)


class ReplacedSessionsAndBlindTries(ReviewBase):
    """A session that a newer sign-in replaced has no result. Blind tries and lock-outs count per assignment, not per session."""

    def decide_all(self, sess, action="accept"):
        for it in sess["items"]:
            self.post(action, session_id=sess["session_id"], item_id=it["item_id"])

    def probe(self, sid):
        """One probe of the result routes for a session id: returns what each answered."""
        return (self.client.get(f"/review/{self.run_id}/summary?session_id={sid}"), self.client.post(f"/review/{self.run_id}/finish", json={"session_id": sid}))

    def test_a_replaced_session_has_no_summary_and_cannot_finish(self):
        first = self.session()
        self.decide_all(first, "reject")                                                                # every item decided: only the finish is missing
        second = self.session(assign=False)                                                             # the same assignment: a new sign-in replaces the first session
        summary, finish = self.probe(first["session_id"])
        self.assertEqual((summary.status_code, finish.status_code), (409, 409))
        self.assertEqual(summary.json()["detail"]["code"], "SESSION_REPLACED")
        self.assertNotIn("result", summary.json())                                                      # no result key (the message text may say the word)
        self.assertNotIn("result", finish.json())
        self.assertEqual(self.ledger_events("REVIEW_CHALLENGE_RESULT"), [])                             # nothing was finished or scored
        self.assertEqual(self.probe(second["session_id"])[0].status_code, 409)                          # the open one has no summary yet either

    def oracle_probes(self, probes, summary_of=None):
        """The re-sign-in oracle bot: sign in again and again, decide the items its guess says, then ask for the result of the session it just left. Returns how many answers held a result."""
        results = 0
        sess = self.session()
        for n in range(probes // 50):
            guess = random.Random(n)
            for it in sess["items"]:
                self.post(guess.choice(("accept", "reject")), session_id=sess["session_id"], item_id=it["item_id"])
            old = sess["session_id"]
            sess = self.session(assign=False)                                                           # the new sign-in replaces `old`
            for _ in range(50):
                summary, finish = self.probe(old)
                results += ("result" in summary.json()) + ("result" in finish.json())
        return results

    def test_the_re_sign_in_oracle_bot_gets_no_result_in_2000_probes(self):
        self.assertEqual(self.oracle_probes(2000), 0)
        self.assertEqual(self.ledger_events("REVIEW_CHALLENGE_RESULT"), [])

    def test_the_oracle_bot_does_work_when_a_replaced_session_still_gives_its_score(self):
        """Independence check: with the old rule (a replaced session counts as finished and scores) the same bot gets a result on every probe."""
        def old_summary(self_store, sid, run_id):
            s = self_store.get(sid, run_id)
            if not s["finished"]:
                raise review.ReviewError(409, "SESSION_OPEN", "open")
            return self_store.score(s)
        with mock.patch.object(review.ReviewStore, "summary", old_summary):
            results = self.oracle_probes(100)
        self.assertGreater(results, 0)

    def wrong_tries(self, sess, item, typed="0.0001"):
        """One wrong blind entry; returns the status."""
        return self.post("blind", session_id=sess["session_id"], item_id=item["item_id"], typed=typed).status_code

    def blind_item(self, sess):
        return next(i for i in sess["items"] if i["blind"])

    def test_the_blind_reset_bot_gets_the_same_few_tries_however_often_it_signs_in(self):
        allowed = answered = 0
        for _ in range(8):                                                                              # sign in, use every try, sign in again ...
            sess = self.session(assign=False) if allowed else self.session()
            item = self.blind_item(sess)
            for _ in range(review.BLIND_MAX_TRIES + 2):
                code = self.wrong_tries(sess, item)
                answered += 1
                allowed += code == 200
        self.assertEqual(allowed, review.BLIND_MAX_TRIES)                                               # in total, for the whole assignment
        last = self.session(assign=False)
        self.assertEqual(self.wrong_tries(last, self.blind_item(last)), 423)

    def test_the_blind_reset_bot_does_work_when_the_tries_belong_to_the_session(self):
        """Independence check: with the tries kept per session (the old rule) the same bot gets fresh tries at every sign-in."""
        allowed = 0
        with mock.patch.object(review, "blind_history", lambda rows, assignment: {}):
            for n in range(4):
                self.store._attempts.clear()
                sess = self.session(assign=False) if n else self.session()
                item = self.blind_item(sess)
                allowed += sum(self.wrong_tries(sess, item) == 200 for _ in range(review.BLIND_MAX_TRIES + 1))
        self.assertGreater(allowed, review.BLIND_MAX_TRIES)

    def test_the_tries_survive_a_restart_of_the_server(self):
        sess = self.session()
        item = self.blind_item(sess)
        for _ in range(review.BLIND_MAX_TRIES):
            self.assertEqual(self.wrong_tries(sess, item), 200)
        self.assertEqual(self.wrong_tries(sess, item), 423)
        self.settings.review_store = review.ReviewStore()                                              # a restart: nothing in memory
        self.client = TestClient(create_app(self.settings))
        self.store = self.settings.review_store
        again = self.session(assign=False)
        self.assertEqual(self.wrong_tries(again, self.blind_item(again)), 423)

    def test_a_right_entry_stays_right_in_the_next_session_and_a_wrong_one_is_still_a_miss(self):
        sess = self.session()
        item = self.blind_item(sess)
        self.assertEqual(self.wrong_tries(sess, item), 200)
        self.assertTrue(self.post("blind", session_id=sess["session_id"], item_id=item["item_id"], typed=self.real_cell(item["fact_id"])).json()["match"])
        again = self.session(assign=False)
        the_item = self.blind_item(again)
        self.assertTrue(self.post("blind", session_id=again["session_id"], item_id=the_item["item_id"], typed=self.real_cell(the_item["fact_id"])).json()["match"])
        for it in again["items"]:                                                                       # everything else right: the earlier wrong entry still counts as a miss
            if it["item_id"] in self.store.challenge_items(again["session_id"]):
                self.post("reject", session_id=again["session_id"], item_id=it["item_id"])
            else:
                self.post("accept", session_id=again["session_id"], item_id=it["item_id"])
        done = self.post("finish", session_id=again["session_id"])
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json(), self.counts()["misses"]), ({"result": "FAIL"}, "1"))


# ---------------------------------------------------------------------------------------------
# Eleven detector bots on the REAL run's forced queue (all 30 chips of its document). Every bot is written here or in the T-099 test file; nothing is taken from the review module.
# ---------------------------------------------------------------------------------------------

def bot_page_only_never_repeats(w, S):
    """Knows only the values shown on the review page for the other items of the same group: flags a value no other item shows."""
    return w not in S


def bot_past_a_result_shown_in_facts(w, S):
    """Knows what /facts still shows of the group (every result whose value is not hidden): flags a value outside that range."""
    return w < min(S) or w > max(S)


WHICH = {"page": bot_page_only_never_repeats, "facts": bot_past_a_result_shown_in_facts}


class RealForcedQueueDetectors(unittest.TestCase):
    """T-100: eleven detector bots on the real latest run: its document has 30 chips, all forced into the queue the way the review code builds it (build_queue over the real blocks, each chip
    given a reason). 300 seeds. A bot knows the real value of every other result of a group (the T-099 bots), only what the review page shows (page-only), or only what /facts still shows
    (every result whose value the mask does not hide). Each must catch planted values no more often than it flags normal ones + 5 points. Groups with fewer than 6 other results are not a
    distribution a bot can judge: they are left out of both rates."""
    SESSIONS = 300
    MIN_OTHERS = 6

    @classmethod
    def setUpClass(cls):
        render = evidence_tests.EveryChipOpens().latest_run()
        cls.snapshot = json.loads((render.parent / "graph_snapshot.json").read_text(encoding="utf-8"))
        doc = section_doc.build_doc(render, cls.snapshot, cls.snapshot)
        for block in doc["blocks"]:
            for c in block["content"]:
                if c["type"] == "chip" and c["fact_id"] and c["state"] == section_doc.VERIFIED:
                    c["state"] = "STALE"                                                                # the forcing: every chip needs a look, so all 30 enter the queue
        cls.items = review.build_queue(doc["blocks"], cls.snapshot, lambda f: None)
        cls.group_of = lambda row: (row["attribute"], row.get("unit") or "", row.get("family") or "", row.get("limit_kind") or "")
        cls.members = defaultdict(list)                                                                  # the bots' own grouping of the real results
        for fid, row in cls.snapshot.items():
            if isinstance(row, dict) and row.get("attribute") and re.fullmatch(r"-?\d+(?:\.\d+)?", str(row.get("value_text") or "")) and not str(fid).endswith("|timepoint") \
                    and str(row.get("derived") or "").lower() != "yes":
                cls.members[cls.group_of(row)].append((Decimal(row["value_text"]), (row.get("doc_id"), row.get("locator"))))
        cls.info = {}                                                                                    # per item: its group and the real values of the OTHER results of the group
        written = Decimal(0), *[Decimal(n) for i in cls.items for n in re.findall(r"\d+(?:\.\d+)?", " ".join([i["label"], i["unit"], i["item_id"], i["fact_id"] or "", *i["location"].values()]))]
        for i in cls.items:
            if Decimal(str(i["truth"])) in written[1:]:
                continue                                                                                 # its value is written in a label, unit or place on the page: it can never be planted, and a bot can see that
            row =cls.snapshot.get(i["fact_id"]) or (evidence.resolve_stat(i["fact_id"], cls.snapshot) or [None])[0]
            if row and row.get("attribute") and cls.group_of(row) in cls.members:
                g, own = cls.group_of(row), (row.get("doc_id"), row.get("locator"))
                cls.info[i["fact_id"]] = (g, [v for v, where in cls.members[g] if where != own])
        cls.runs = cls.sessions(range(cls.SESSIONS))

    @classmethod
    def sessions(cls, seeds):
        """Per session, one record per judged item: (shown value, planted?, real others, what the page shows of the group, what /facts still shows of the group)."""
        store, out = review.ReviewStore(), []
        for n in seeds:
            sid = store.start("r", "u", cls.items, seed=f"forced-real-{n}")
            inner = store._sessions[sid]["items"]
            planted = set(store.challenge_items(sid))
            shown = {i["fact_id"]: Decimal(p["value"]) for i, p in zip(inner, store.public_items(sid, "r")) if p["value"] is not None and re.fullmatch(r"-?\d+(?:\.\d+)?", p["value"])}
            hidden = {Decimal(str(i["truth"])) for i in inner if re.fullmatch(r"-?\d+(?:\.\d+)?", str(i["truth"] or ""))} | set(shown.values())
            records = []
            for i in inner:
                fid = i["fact_id"]
                if fid not in shown or fid not in cls.info or len(cls.info[fid][1]) < cls.MIN_OTHERS:
                    continue
                g, others = cls.info[fid]
                page = [shown[f] for f in shown if f != fid and f in cls.info and cls.info[f][0][1] == g[1]]          # T-102: the page groups by UNIT (that is all a reader sees), not by the server's family grouping
                visible = [v for v, _where in cls.members[g] if v not in hidden]
                if len(page) >= 2 and visible:
                    records.append((shown[fid], i["item_id"] in planted, others, page, visible, fid))
            out.append(records)
        return out

    def rates(self, bot, which=0, runs=None):
        """(caught, planted, flagged, normal) of a bot that looks at the `which`-th knowledge (2 = real others, 3 = page, 4 = /facts)."""
        caught = planted_n = flagged = normal_n = 0
        for run in runs or self.runs:
            for rec in run:
                hit = bot(rec[0], rec[which])
                if rec[1]:
                    planted_n, caught = planted_n + 1, caught + hit
                else:
                    normal_n, flagged = normal_n + 1, flagged + hit
        return caught, planted_n, flagged, normal_n

    def check(self, name, caught, planted_n, flagged, normal_n, at_least=300):
        rc, rn = Decimal(caught) / planted_n, Decimal(flagged) / normal_n
        print(f"[T-100] real forced queue, bot '{name}': catches {caught}/{planted_n} planted = {rc:.3f}; flags {flagged}/{normal_n} normal = {rn:.3f}; difference {100 * (rc - rn):+.1f} points")
        self.assertGreater(planted_n, at_least)
        return None if rc <= rn + Decimal("0.05") else f"{name}: planted values stand out ({100 * (rc - rn):+.1f} points)"

    def test_the_forced_queue_is_all_thirty_chips_of_the_real_document(self):
        judged = sum(len(r) for r in self.runs) // self.SESSIONS
        print(f"\n[T-100] real forced queue: {len(self.items)} items, {len(self.info)} in a group of real results, {judged} judged per session")
        self.assertEqual(len(self.items), 30)
        self.assertGreaterEqual(judged, 12)

    def test_the_smallest_or_largest_result_of_a_group_has_no_sibling_from_its_own_source_row(self):
        """The item's true value is the group's smallest or largest: the facts of its own source row are not among its siblings (each real row counted once, the own one not at all)."""
        ends = 0
        for i in self.items:
            if i["fact_id"] not in self.info or not i["siblings"]:
                continue
            g, others = self.info[i["fact_id"]]
            truth = Decimal(str(i["truth"]))
            sibs = [Decimal(s) for s in i["siblings"]]
            if truth <= min(others) or truth >= max(others):
                ends += 1
                self.assertEqual(sibs.count(truth), others.count(truth), i["item_id"])
        self.assertGreaterEqual(ends, 6)

    def test_the_own_row_exclusion_matters_it_changes_the_siblings_of_an_end_item(self):
        """Independence check: without the exclusion at least one end item keeps its own row as a sibling (so the true value would look like a repeat)."""
        with mock.patch.object(review, "location_of", lambda row: {"file": "", "locator": "", "page": ""}):          # no place known: no row is "the same row"
            rebuilt = review.build_queue([{"id": "b", "content": [{"type": "chip", "fact_id": i["fact_id"], "label": i["label"], "unit": i["unit"], "value": i["value"], "state": "STALE", "reason": ""}
                                                                   for i in self.items if i["fact_id"]]}], self.snapshot, lambda f: None)
        by = {i["fact_id"]: i["siblings"] for i in rebuilt}
        self.assertTrue(any(len(by.get(i["fact_id"], [])) > len(i["siblings"]) for i in self.items))

    def test_measure_page_only_never_repeats_bot_no_gate(self):
        """T-104: MEASURED, not gated: a bot that sees only the values the page shows for the other items of the unit's page group. check() prints the rates; its answer is not asserted."""
        self.check("page-only never repeats", *self.rates(WHICH["page"], 3))

    def test_measure_only_rule_bots_and_facts_bot_that_use_the_servers_grouping_or_facts(self):
        """MEASURE ONLY, not a gate: these bots know the server's own grouping of the facts, or what /facts still shows (see docs/UI.md 'Known limits'). The page-only bots are measured
        in test_measure_page_only_never_repeats_bot_no_gate above and in tests/test_api_review_t101.py; the one gate is the planted bad generator there."""
        outcomes = {name: self.check(name, *self.rates(bot, 2)) for name, bot in BOTS.items()}          # check() asserts every bot judged > 300 planted values
        outcomes["past a result shown in /facts"] = self.check("past a result shown in /facts", *self.rates(WHICH["facts"], 4))
        print(f"[T-102] MEASURE ONLY (not a gate): {[m for m in outcomes.values() if m]}")
        self.assertEqual(len(outcomes), len(BOTS) + 1)

    @staticmethod
    def logistic_counts(train, test):
        """A logistic bot learns from `train` records (it is told which are planted), then judges `test` records. Its threshold is set on the test records' own normal scores (the most generous
        bot: it flags about the top fifth of the normal values). Returns (caught, planted, flagged, normal)."""
        model = train_logistic([features(r[0], r[2]) for r in train], [1 if r[1] else 0 for r in train])
        scores = [(score_logistic(model, features(r[0], r[2])), r[1]) for r in test]
        normal = sorted(s for s, planted in scores if not planted)
        cut = normal[int(len(normal) * 0.8)]
        caught = sum(1 for s, planted in scores if planted and s >= cut)
        flagged = sum(1 for s, planted in scores if not planted and s >= cut)
        return caught, sum(1 for _s, planted in scores if planted), flagged, len(normal)

    def item_halves(self, runs):
        """The records of `runs` split by ITEM: the bot learns on one half of the judged items and is tested on the other half (both ways round)."""
        records = [rec for run in runs for rec in run]
        facts = sorted({rec[5] for rec in records})
        odd = set(facts[1::2])
        return [([r for r in records if r[5] in odd], [r for r in records if r[5] not in odd]), ([r for r in records if r[5] not in odd], [r for r in records if r[5] in odd])]

    def test_measure_only_the_logistic_bot_trained_on_half_the_items_and_tested_on_the_other_half(self):
        """MEASURE ONLY, not a gate (it learns each item's fixed true value, see docs/UI.md 'Known limits'). Train on half of the judged items (all their sessions), test on the other half, then the other way round. (A split by SESSION lets the bot memorise the fixed true values: see below.)"""
        outcomes = [self.check(f"logistic (trained on half the items, tested on the other half, way {n})", *self.logistic_counts(train, test), at_least=100)
                    for n, (train, test) in enumerate(self.item_halves(self.runs), 1)]
        print(f"[T-102] MEASURE ONLY (not a gate): {[m for m in outcomes if m]}")
        self.assertEqual(len(outcomes), 2)

    def test_a_split_by_session_lets_a_bot_memorise_the_fixed_true_values_so_it_is_not_the_bar(self):
        """Evidence for the choice above: every judged item shows the SAME true value in all 300 sessions and only the planted values change, so a bot that trained on half the sessions has
        seen each item's true value many times. Any planted value differs from the true one, so it flags per item: all or nothing. (This is the cross-user pooling attack T-098 already
        conceded: the traps are fixed per user, so a single user cannot do this.)"""
        half = self.SESSIONS // 2
        train = [rec for run in self.runs[:half] for rec in run]
        test = [rec for run in self.runs[half:] for rec in run]
        model = train_logistic([features(r[0], r[2]) for r in train], [1 if r[1] else 0 for r in train])
        cut = sorted(score_logistic(model, features(r[0], r[2])) for r in train if not r[1])[int(0.8 * sum(1 for r in train if not r[1]))]
        by_item = defaultdict(list)
        for r in test:
            if not r[1]:
                by_item[r[5]].append(score_logistic(model, features(r[0], r[2])) >= cut)
        rates = [Decimal(sum(v)) / len(v) for v in by_item.values()]
        extreme = sum(1 for x in rates if x in (0, 1))
        print(f"[T-100] session split of the logistic bot: {extreme} of {len(rates)} judged items are flagged in all or none of their sessions (the bot has memorised them)")
        self.assertGreaterEqual(Decimal(extreme) / len(rates), Decimal("0.9"))
        caught, planted_n, flagged, normal_n = self.rates(lambda w, S: score_logistic(model, features(w, S)) >= cut, 2, self.runs[half:])
        print(f"[T-100] (for the record) session split: catches {caught}/{planted_n} = {Decimal(caught) / planted_n:.3f}, flags {flagged}/{normal_n} = {Decimal(flagged) / normal_n:.3f}")

    def test_the_facts_bot_can_fire_and_the_page_bot_can_fire(self):
        S = [Decimal(x) for x in ("98.2", "98.5", "98.9", "99.1")]
        self.assertTrue(bot_past_a_result_shown_in_facts(Decimal("99.4"), S) and not bot_past_a_result_shown_in_facts(Decimal("98.6"), S))
        self.assertTrue(bot_page_only_never_repeats(Decimal("98.6"), S) and not bot_page_only_never_repeats(Decimal("98.5"), S))

    def test_the_whole_test_can_fail_when_the_traps_ignore_the_structure(self):
        """Independence check: traps that are always a new value strictly inside the group's range are caught by the edge bots or the /facts bot well above the normal rate."""
        def inside_only(v, sibs, bounds, unit, digits, rng, *more):
            xs = sorted({d.quantize(unit) for d in sibs})
            for _ in range(200):
                c = rng.choice(xs) + rng.choice((1, -1)) * rng.randint(1, 9) * unit
                if xs[0] < c < xs[-1] and c not in xs and c != v:
                    return format(c, "f")
            return None
        with mock.patch.object(review, "_draw_like_siblings", inside_only):
            bad = self.sessions(range(120))
        gaps = {}
        for name, bot in BOTS.items():
            caught, planted_n, flagged, normal_n = self.rates(bot, 2, bad)
            gaps[name] = Decimal(caught) / planted_n - Decimal(flagged) / normal_n
        caught, planted_n, flagged, normal_n = self.rates(WHICH["facts"], 4, bad)
        gaps["past a result shown in /facts"] = Decimal(caught) / planted_n - Decimal(flagged) / normal_n
        for n, (train, test) in enumerate(self.item_halves(bad), 1):
            caught, planted_n, flagged, normal_n = self.logistic_counts(train, test)
            gaps[f"logistic, way {n}"] = Decimal(caught) / planted_n - Decimal(flagged) / normal_n
        worst = max(gaps, key=gaps.get)
        print(f"[T-100] planted error (traps always inside the range, never a repeat): the most telling bot is '{worst}' with {100 * gaps[worst]:+.1f} points")
        self.assertGreater(gaps[worst], Decimal("0.05"))


if __name__ == "__main__":
    unittest.main()
