"""Tests for T-098: one open session per user and run, the same traps every session, opaque item refs, no blind item whose value can be read from anything shown, four detector bots, every number form masked."""
import json
import re
import unittest
from decimal import Decimal
from itertools import count
from unittest import mock

from ectd_engine.api import review
from tests.test_api_review import D24, D36, FID_A, FID_B, FID_L, ReviewBase, decimals


def mk(item_id, value, label="x", blind=False, siblings=(), unit="%", fact_id=None, risk=60, truth=None, locator="row=2"):
    """A queue item as review.build_queue makes it (only the keys the store reads)."""
    return {"item_id": item_id, "fact_id": item_id if fact_id is None else fact_id, "kind": "fact", "label": label, "unit": unit, "value": value, "reasons": ["HUMAN_REVIEW"], "risk": risk,
            "blind": blind, "location": {"file": "s.csv", "locator": locator, "page": ""}, "siblings": list(siblings), "truth": truth or value, "limit_text": ""}


def numbers_in(text):
    """The bots' own finder: every number in a text as a Decimal (no code of the mask)."""
    return {Decimal(t) for t in re.findall(r"\d+(?:\.\d+)?", str(text))}


class FixedTraps(ReviewBase):
    """T-098: one open session per user and run; a new session shows the same planted values, so comparing sessions teaches nothing."""

    def setUp(self):
        super().setUp()
        self.settings.review_seed = None                      # the real seed: an HMAC of user and run under the ledger key

    @staticmethod
    def page_key(item):
        """What the page shows of an item apart from its value: the only way to match items between sessions (the refs are new every time)."""
        return (item["label"], json.dumps(item["location"], sort_keys=True), item["unit"], item["kind"], tuple(item["reasons"]))

    def test_a_new_session_closes_the_older_one_of_the_same_user_and_run(self):
        first = self.raw_session()
        second = self.raw_session()
        ref = first["items"][0]["item_id"]
        r = self.client.post(f"/review/{self.run_id}/reject", json={"session_id": first["session_id"], "item_id": ref})
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (409, "SESSION_FINISHED"))
        self.assertEqual(self.client.post(f"/review/{self.run_id}/reject", json={"session_id": second["session_id"], "item_id": second["items"][0]["item_id"]}).status_code, 200)
        bob = self.raw_session("bob")                         # another user is another session: alice's stays open
        self.assertEqual(self.client.post(f"/review/{self.run_id}/reject", json={"session_id": second["session_id"], "item_id": second["items"][1]["item_id"]}).status_code, 200)
        self.assertEqual(self.client.post(f"/review/{self.run_id}/reject", json={"session_id": bob["session_id"], "item_id": bob["items"][0]["item_id"]}).status_code, 200)

    def test_the_same_user_is_shown_the_same_planted_values_in_every_session(self):
        seen = []
        for _ in range(5):
            sess = self.session()
            chal = set(self.store.challenge_items(sess["session_id"]))
            seen.append(({i["item_id"]: i["value"] for i in sess["items"]}, chal))
        self.assertTrue(all(s == seen[0] for s in seen), "the traps changed between sessions")
        self.assertEqual(len(seen[0][1]), 3)

    def bots_over_five_sessions(self, n=5):
        """The diff bot (an item whose value differs between sessions is a trap) and the majority-vote bot (a value that is not the one most sessions showed is a trap). Items are matched by what the
        page shows (label, place, unit): the refs are new in every session. Returns (diff flagged, majority flagged, decoded last session)."""
        sessions = [self.session() for _ in range(n)]
        by_key = {}
        for s in sessions:
            for key, i in self.keyed(s):
                by_key.setdefault(key, []).append(i["value"])
        diff = {k for k, v in by_key.items() if len(set(v)) > 1}
        last = sessions[-1]
        major = {key for key, i in self.keyed(last) if i["value"] is not None and max(set(by_key[key]), key=by_key[key].count) != i["value"]}
        return diff, major, last

    def keyed(self, sess):
        """(key, item) for every item of a session: what the page shows plus the place in the list (the list order is the same in every session)."""
        return [((n, *self.page_key(i)), i) for n, i in enumerate(sess["items"])]

    def play(self, last, flagged):
        """Reject what the bot flagged (and every blind item, which it cannot answer), accept the rest, finish. Returns the score."""
        sid = last["session_id"]
        for key, i in self.keyed(last):
            self.assertEqual(self.post("reject" if key in flagged or i["blind"] else "accept", session_id=sid, item_id=i["item_id"]).status_code, 200)
        return self.counts(self.post("finish", session_id=sid))

    def test_the_diff_bot_and_the_majority_vote_bot_both_fail_over_five_sessions(self):
        diff, major, last = self.bots_over_five_sessions()
        self.assertEqual((diff, major), (set(), set()), "something differs between sessions")
        done = self.play(last, diff)
        self.assertEqual((done["result"], done["caught"]), ("FAIL", "0"))

    def test_the_same_bots_do_work_when_the_traps_change_between_sessions(self):
        """Independence check: with a new seed in every session the diff bot finds the traps and the majority bot at least one, so the test above can fail."""
        turn = count(1)
        self.settings.review_seed = lambda user, run: next(turn)
        diff, major, last = self.bots_over_five_sessions(9)                   # with only 5 sessions a trap's value can repeat so often that the last one is the common one
        traps = {key for key, i in self.keyed(last) if i["item_id"] in set(self.store.challenge_items(last["session_id"]))}
        self.assertTrue(traps and traps <= diff, (traps, diff))
        self.assertTrue(major, "the majority bot found nothing even though the values changed")


class OpaqueRefs(ReviewBase):
    """T-098: the page and every review answer name an item by a per-session ref, never by a fact id."""

    def test_no_review_answer_holds_a_fact_id_or_an_internal_id(self):
        sess = self.raw_session()
        sid, items = sess["session_id"], sess["items"]
        texts = [json.dumps(sess)]
        self.assertEqual({tuple(sorted(i)) for i in items}, {tuple(sorted(["item_id", "kind", "label", "unit", "value", "reasons", "risk", "blind", "location", "decision"]))})
        for i in items:
            self.assertRegex(i["item_id"], r"^i-[0-9a-f]{12}$")
        texts.append(self.client.get(f"/review/{self.run_id}/queue?session_id={sid}").text)
        blind = next(i for i in items if i["blind"])
        texts.append(self.client.post(f"/review/{self.run_id}/blind", json={"session_id": sid, "item_id": blind["item_id"], "typed": "1"}).text)
        for i in items:
            texts.append(self.client.post(f"/review/{self.run_id}/reject", json={"session_id": sid, "item_id": i["item_id"]}).text)
        texts.append(self.client.post(f"/review/{self.run_id}/finish", json={"session_id": sid}).text)
        texts.append(self.client.get(f"/review/{self.run_id}/summary?session_id={sid}").text)
        everything = "\n".join(texts)
        self.assertGreater(len(everything), 1000)
        for name in (FID_A, FID_B, D36, D24, FID_L):
            self.assertNotIn(name, everything)

    def test_the_refs_are_new_in_every_session_and_an_internal_id_is_not_a_ref(self):
        a, b = self.raw_session(), self.raw_session()
        self.assertFalse({i["item_id"] for i in a["items"]} & {i["item_id"] for i in b["items"]})
        r = self.client.post(f"/review/{self.run_id}/reject", json={"session_id": b["session_id"], "item_id": FID_B})
        self.assertEqual((r.status_code, r.json()["detail"]["code"]), (404, "NO_SUCH_ITEM"))
        r = self.client.post(f"/review/{self.run_id}/reject", json={"session_id": b["session_id"], "item_id": a["items"][0]["item_id"]})
        self.assertEqual(r.status_code, 404)                                       # a ref of another session means nothing here


class BlindNeedsAnUnreadableValue(ReviewBase):
    """T-098: no item is blind if its value can be read from anything shown; a bot that copies any number it was shown fails."""

    def shown_numbers(self, sess):
        found = set()
        for i in sess["items"]:
            for text in (i["label"], i["unit"], json.dumps(i["location"]), i["value"] or "", *i["reasons"]):
                found |= numbers_in(text)
        return found

    def test_a_copy_number_from_any_shown_field_bot_cannot_answer_a_blind_item(self):
        sess = self.session()
        blind = [i for i in sess["items"] if i["blind"]]
        self.assertTrue(blind)
        offered = self.shown_numbers(sess)
        for i in blind:
            truth = Decimal(next(x["truth"] for x in self.store._sessions[sess["session_id"]]["items"] if x["item_id"] == i["item_id"]))
            self.assertNotIn(truth, offered, "a blind value can be read from something shown")
            for number in sorted(offered)[:3]:                                  # the bot's three tries on this item: none matches
                self.assertFalse(self.post("blind", session_id=sess["session_id"], item_id=i["item_id"], typed=str(number)).json()["match"])

    def test_an_item_whose_value_stands_in_its_own_label_is_not_blind(self):
        store = review.ReviewStore()
        sid = store.start("r", "u", [mk("A", "98.5", label="Assay 98.5 percent", blind=True, risk=100), mk("B", "50.5", siblings=["51.5", "52.5"])], seed=1)
        self.assertEqual([i["blind"] for i in store.public_items(sid, "r")], [False, False])

    def test_an_item_whose_value_is_shown_for_another_item_is_not_blind(self):
        store = review.ReviewStore()
        a, b = mk("A", "98.5", blind=True, risk=100), mk("B", "98.5", fact_id="")           # B is a number with no fact id: never planted, so it shows 98.5 as it is
        sid = store.start("r", "u", [a, b], seed=1)
        self.assertEqual([i["blind"] for i in store.public_items(sid, "r")], [False, False])
        sid = store.start("r2", "u", [mk("A", "98.5", blind=True, risk=100), mk("B", "47.1", fact_id="")], seed=1)
        self.assertEqual([i["blind"] for i in store.public_items(sid, "r2")], [True, False])             # nothing gives it away: it stays blind

    def test_an_item_whose_value_stands_in_its_fact_id_is_not_blind_either(self):
        store = review.ReviewStore()
        sid = store.start("r", "u", [mk("M23|25C|expiry|36", "36", blind=True, risk=100)], seed=1)
        self.assertEqual([i["blind"] for i in store.public_items(sid, "r")], [False])

    def test_the_bot_can_fire_when_the_rule_is_off(self):
        """Independence check: with the readability rule switched off the item stays blind and the number copied from its label matches. So the tests above can fail."""
        with mock.patch.object(review, "loose_numbers", return_value=set()):
            store = review.ReviewStore()
            sid = store.start("r", "u", [mk("A", "98.5", label="Assay 98.5 percent", blind=True, risk=100)], seed=1)
            item = store.public_items(sid, "r")[0]
        self.assertTrue(item["blind"])
        self.assertIn(Decimal("98.5"), numbers_in(item["label"]))                  # the copied number is the answer


# ---- the four detector bots (T-098) ----
SERIES = {                                                                           # the real-looking distribution of three attributes: repeats, spread, a centre
    "assay": ("% w/w", ["97.6", "98.5", "98.5", "99.2", "98.1", "98.9", "98.5", "97.9", "99.0", "98.3", "99.4", "98.5", "98.7", "98.1"]),
    "impurity": ("% area", ["0.12", "0.18", "0.18", "0.25", "0.11", "0.21", "0.18", "0.31", "0.15", "0.27", "0.14", "0.18"]),
    "dissolution": ("% dissolved", ["91.0", "93.0", "92.0", "95.0", "94.0", "92.0", "93.0", "96.0", "91.0", "94.0", "95.0", "93.0"]),
}


def median(values):
    s = sorted(values)
    return s[len(s) // 2]


def odd_decimals_and_mad(shown, dist, others):
    """Flags a value with other decimals than most of its series, or more than 3 x MAD from the series' median."""
    decs = sorted(decimals(t) for t in dist)
    med = median([Decimal(t) for t in dist])
    mad = median([abs(Decimal(t) - med) for t in dist])
    return decimals(shown) != decs[len(decs) // 2] or (mad > 0 and abs(Decimal(shown) - med) > 3 * mad)


def nearest_median(shown, dist, others):
    """Flags a value that is among the third of the series closest to its median (a generator that draws near the middle is caught)."""
    med = median([Decimal(t) for t in dist])
    reach = sorted(abs(Decimal(t) - med) for t in dist)[len(dist) // 3]
    return abs(Decimal(shown) - med) <= reach


def never_repeats(shown, dist, others):
    """Flags a value that no other fact of the series has (a generator that always invents a new number is caught)."""
    return Decimal(shown) not in {Decimal(t) for t in others}


def always_repeats(shown, dist, others):
    """Flags a value that another fact of the series already has (a generator that only copies existing numbers is caught)."""
    return Decimal(shown) in {Decimal(t) for t in others}


BOTS = {"odd decimals + 3xMAD": odd_decimals_and_mad, "nearest the median": nearest_median, "never repeats": never_repeats, "always repeats": always_repeats}


class DetectorBots(unittest.TestCase):
    """T-098: 30 sessions per bot. A bot that has the page and the distribution of every attribute (but not the source) must catch planted values no more often than it flags normal ones (+ 5 points)."""

    @classmethod
    def setUpClass(cls):
        items, cls.facts = [], {}
        for attr, (unit, values) in SERIES.items():
            for n, v in enumerate(values):                                        # every fact of the series is a queue item and the others are its siblings
                fid = f"{attr[0].upper()}{n}x"
                items.append(mk(fid, v, label=f"{attr} test {n}", unit=unit, siblings=values[:n] + values[n + 1:], locator=f"row={20 + len(items)}"))
                cls.facts[fid] = (attr, values, v)
        cls.items = items
        store = review.ReviewStore()

        def sessions(seeds):
            out = []                                                              # per session: [(item id, shown value, is a planted one)]
            for n in seeds:
                sid = store.start("r", "u", items, seed=n)
                inner = store._sessions[sid]["items"]
                chal = set(store.challenge_items(sid))
                out.append([(i["item_id"], p["value"], i["item_id"] in chal) for i, p in zip(inner, store.public_items(sid, "r"))])
            return out
        cls.runs = sessions(range(30))                                            # the card's 30 sessions
        cls.many = sessions(range(1000, 1600))                                    # the same test with 600 sessions: the 5-point margin is then larger than the sampling noise

    def rates(self, bot, runs=None):
        caught = chal_n = flagged = normal_n = 0
        for run in runs or self.runs:
            for fid, shown, planted in run:
                attr, dist, own = self.facts[fid]
                others = list(dist)
                others.remove(own)
                hit = bot(shown, dist, others)
                if planted:
                    chal_n, caught = chal_n + 1, caught + hit
                else:
                    normal_n, flagged = normal_n + 1, flagged + hit
        return caught, chal_n, flagged, normal_n

    def test_every_session_plants_three_values_and_never_the_true_one(self):
        self.assertEqual(len(self.runs), 30)
        for run in self.runs:
            planted = [(fid, shown) for fid, shown, p in run if p]
            self.assertEqual(len(planted), 3)
            for fid, shown in planted:
                self.assertNotEqual(Decimal(shown), Decimal(self.facts[fid][2]))
                self.assertEqual(decimals(shown), decimals(self.facts[fid][2]))

    def test_each_detector_catches_planted_values_no_better_than_it_flags_normal_ones(self):
        for name, bot in BOTS.items():
            caught, chal_n, flagged, normal_n = self.rates(bot)
            rate_c, rate_n = Decimal(caught) / chal_n, Decimal(flagged) / normal_n
            print(f"\n[T-098] bot '{name}' over 30 sessions: catches {caught}/{chal_n} planted = {rate_c:.3f}; flags {flagged}/{normal_n} normal = {rate_n:.3f}")
            # With only 90 planted values the catch rate has a sampling error of about 5 points (one standard error), as big as the margin itself, so the 30-session numbers are allowed
            # two standard errors on top of the 5 points. The strict test (5 points, nothing else) is the 600-session run below, where the noise is about 1 point.
            se = (rate_c * (1 - rate_c) / chal_n + rate_n * (1 - rate_n) / normal_n).sqrt()
            with self.subTest(bot=name):
                self.assertEqual(chal_n, 90)
                self.assertLessEqual(rate_c, rate_n + Decimal("0.05") + 2 * se, f"{name}: planted values stand out")
            caught, chal_n, flagged, normal_n = self.rates(bot, self.many)
            rate_c, rate_n = Decimal(caught) / chal_n, Decimal(flagged) / normal_n
            print(f"[T-098] bot '{name}' over 600 sessions: catches {caught}/{chal_n} = {rate_c:.3f}; flags {flagged}/{normal_n} = {rate_n:.3f}")
            with self.subTest(bot=name, sessions=600):
                self.assertLessEqual(rate_c, rate_n + Decimal("0.05"), f"{name}: planted values stand out (600 sessions)")

    def test_each_detector_can_fire(self):
        """Independence check: every bot flags what it is made to find, so a pass above is not an empty bot."""
        dist = SERIES["assay"][1]
        self.assertTrue(odd_decimals_and_mad("910.0", dist, dist))
        self.assertTrue(odd_decimals_and_mad("98.55", dist, dist))                    # other decimals
        self.assertTrue(nearest_median("98.5", dist, dist))
        self.assertFalse(nearest_median("99.1", dist, dist))
        self.assertTrue(never_repeats("97.7", dist, dist))
        self.assertFalse(never_repeats("98.5", dist, dist))
        self.assertTrue(always_repeats("98.5", dist, dist))
        self.assertFalse(always_repeats("97.7", dist, dist))

    def test_a_generator_that_always_invents_a_new_number_would_be_caught(self):
        """Independence check for the whole test: a bad generator (a number no fact of the series has) is caught well above the normal rate, so the rates above could have failed."""
        bad = []
        for run in self.runs:
            for fid, shown, planted in run:
                attr, dist, own = self.facts[fid]
                top = max(Decimal(t) for t in dist)
                bad.append((fid, format(top + Decimal(1).scaleb(-decimals(own)) * (len(bad) % 3 + 1), "f") if planted else shown, planted))
        caught = chal_n = flagged = normal_n = 0
        for fid, shown, planted in bad:
            attr, dist, own = self.facts[fid]
            others = list(dist)
            others.remove(own)
            hit = never_repeats(shown, dist, others)
            if planted:
                chal_n, caught = chal_n + 1, caught + hit
            else:
                normal_n, flagged = normal_n + 1, flagged + hit
        self.assertGreater(Decimal(caught) / chal_n, Decimal(flagged) / normal_n + Decimal("0.05"))


class MaskForms(unittest.TestCase):
    """T-098: the mask recognises a number in every form it can take, and leaves identifiers, dates and hashes alone."""
    IDS = {"F1", "M23-P8|25C/60%RH|assay|36"}

    def mask(self, data, values=("98.5", "36", "20"), path="/zz", secret=None):
        return review.mask_response(path, data, self.IDS, set(values), secret)

    def test_ranges_slashes_signs_and_other_zeros_are_masked(self):
        for text in ("95.0-98.5", "98.5-99.1", "-98.5", "98.5/99.1", "99.1/98.5", "±98.5", "+98.5", "0.4+-98.5", "98.50", "98.500", "98.5%", "about 98.5 percent", "20-25", "15-20", "20 - 25", "(36)"):
            self.assertEqual(self.mask({"x": text}), {"x": None}, text)
        for number in (98.5, 36, 20, 98.50):
            self.assertEqual(self.mask({"n": number}), {"n": None}, number)

    def test_identifiers_dates_hashes_and_other_numbers_are_left_alone(self):
        self.assertEqual(self.mask({"id": "M23-P8|25C/60%RH|assay|36"}), {"id": "M23-P8|25C/60%RH|assay|36"})              # a queue id is an identifier: left as it is
        keep = {"run": "run-1", "date": "2026-12-07T14:36:10.123+00:00", "hash": "ab" * 32 + "36", "count": "36", "p": "page 5", "n": 7, "word": "assay36", "other": "99.1"}
        self.assertEqual(self.mask(dict(keep)), keep)

    def test_a_bare_short_number_is_kept_outside_a_value_field_but_not_inside_one(self):
        self.assertEqual(self.mask({"count": "36"}), {"count": "36"})
        self.assertEqual(self.mask({"value": "36"}), {"value": None})
        self.assertEqual(self.mask({"fact_id": "F1", "label": "x", "other": "36"}), {"fact_id": "F1", "label": "x", "other": None})          # next to a queue id it is derived from the item

    def test_each_rule_has_a_switch_and_the_switch_matters(self):
        for rule, text in (("dash", "95.0-98.5"), ("slash", "99.1/98.5"), ("plus", "±98.5"), ("trailing_zero", "98.50")):
            self.assertEqual(self.mask({"x": text}), {"x": None})
            with mock.patch.dict(review.MASK_RULES, {rule: False}):
                self.assertEqual(self.mask({"x": text}), {"x": text}, rule)
        with mock.patch.dict(review.MASK_RULES, {"json_number": False}):
            self.assertEqual(self.mask({"n": 98.5}), {"n": 98.5})

    def test_a_text_body_has_its_numbers_replaced(self):
        out = review.mask_text("/zz", "assay 95.0-98.5 and 98.50, month 7, run-1", self.IDS, {"98.5"})
        self.assertEqual(out, f"assay 95.0-{review.HIDDEN_TEXT} and {review.HIDDEN_TEXT}, month 7, run-1")

    def test_the_review_page_keeps_only_the_shown_value_of_a_non_blind_item(self):
        page = {"items": [{"item_id": "i-1", "blind": False, "value": "95.53", "label": "Assay 98.5", "location": {"locator": "row=2"}},
                          {"item_id": "i-2", "blind": True, "value": None, "label": "Impurity", "location": {"locator": "row=9"}}]}
        out = self.mask(page, values=("98.5", "95.53", "0.41"), path="/review/r/session", secret={"98.5", "0.41"})
        self.assertEqual(out["items"][0]["value"], "95.53")                           # the page's own shown value stays (it is not in the secret set either)
        self.assertIsNone(out["items"][0]["label"])                                    # a secret number in any other field goes
        self.assertEqual(out["items"][1], page["items"][1])
        shown_true = self.mask({"items": [{"item_id": "i-1", "blind": False, "value": "98.5"}]}, values=("98.5",), path="/review/r/queue", secret={"98.5"})
        self.assertEqual(shown_true["items"][0]["value"], "98.5")                     # by field, not by number: the value shown for a non-blind item is the page's
        leaked = self.mask({"items": [{"item_id": "i-2", "blind": True, "value": "98.5"}]}, values=("98.5",), path="/review/r/queue", secret={"98.5"})
        self.assertIsNone(leaked["items"][0]["value"])                                # a blind item never shows one

    def test_the_allow_list_is_evidence_evidence_file_and_sources_only(self):
        self.assertEqual(review.SHOWS_VALUES, ("/evidence/", "/evidence-file/", "/sources/"))
        for path in ("/evidence/F1", "/evidence-file/x", "/sources/F1"):
            self.assertEqual(self.mask({"x": "98.5"}, path=path), {"x": "98.5"})
        for path in ("/review/r/queue", "/facts/F1", "/sections/r/doc", "/verdicts/r", "/runs/r"):
            self.assertEqual(self.mask({"x": "98.5"}, path=path, secret={"98.5"}), {"x": None}, path)


if __name__ == "__main__":
    unittest.main()
