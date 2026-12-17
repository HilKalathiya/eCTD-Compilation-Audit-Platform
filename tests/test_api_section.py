"""Tests for T-090: GET /sections/{run}/doc gives chips with five states (each planted), POST draft-text checks and saves edited prose, UNMAPPED dossier rows."""
import hashlib
import json
import unittest

from ectd_engine.api import review, section_doc
from tests.test_api import ApiBase
from tests.test_api_dossier import DossierBase, find

F1, F2, F3 = "M23-P8|20-25C CRT|expiry_period_proposed|36", "M23-P8|20-25C CRT|storage_low|36", "M23-P8|20-25C CRT|storage_high|36"


def fact(fid, value, unit):
    return {"fact_id": fid, "value_text": value, "unit": unit, "kind": "public", "attribute": "x", "condition": "c", "test": "t"}


FACTS = {F1: fact(F1, "36", "months"), F2: fact(F2, "20", "C"), F3: fact(F3, "25", "C")}
HTML = ('<!DOCTYPE html><html><head><title>t</title></head><body><h1>Quality overall summary</h1>'
        f'<p data-section="public">The proposed shelf life is <span class="n" data-src="{F1}">36</span> months when stored at '
        f'<span class="n" data-src="{F2}">20</span>°C to <span class="n" data-src="{F3}">25</span>°C.</p></body></html>')
TRACE_OK = [("html", "36", F1, "MATCH"), ("html", "20", F2, "MATCH"), ("html", "25", F3, "MATCH")]
PLACEMENTS = [{"id": F1, "label": "shelf", "text": "36"}, {"id": F2, "label": "st_low", "text": "20"}, {"id": F3, "label": "st_high", "text": "25"}]


def chips(doc):
    return [c for b in doc["blocks"] for c in b["content"] if c["type"] == "chip"]


class SectionBase(ApiBase):
    def put(self, html=HTML, trace=TRACE_OK, facts=FACTS):
        """Write the run's html, cross-check rows, placements and fact snapshot (the files the doc endpoint reads)."""
        self.html.write_text(html, encoding="utf-8")
        rows = ["format,number,fact_id,v23,v32_graph,v32_saved,unit,verdict,reason"] + [f'{f},{n},"{i}",{n},{n},{n},,{v},' for f, n, i, v in trace]
        (self.render / "crosscheck.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        (self.render / "placements.jsonl").write_text("".join(json.dumps(p) + "\n" for p in PLACEMENTS), encoding="utf-8")
        self.snap.write_text(json.dumps(facts), encoding="utf-8")
        self.settings.current_facts = lambda: facts
        if self.retire_run and not getattr(self, "_retired", False):          # T-103: these tests are about chip states, not hiding: the run is given up for review so its flagged chips show their values
            review.retire(self.conn, self.key, self.run_id, self.table)
            self._retired = True

    retire_run = True

    def doc(self):
        r = self.client.get(f"/sections/{self.run_id}/doc")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def states(self):
        return [c["state"] for c in chips(self.doc())]


class ChipStates(SectionBase):
    def test_verified_when_text_store_and_crosscheck_agree(self):
        self.put()
        d = self.doc()
        self.assertEqual([c["state"] for c in chips(d)], ["VERIFIED"] * 3)
        self.assertEqual([(c["fact_id"], c["value"], c["unit"], c["label"]) for c in chips(d)],
                         [(F1, "36", "months", "shelf"), (F2, "20", "C", "st_low"), (F3, "25", "C", "st_high")])
        self.assertEqual(d["checklist"]["chips"], {"VERIFIED": "3", "MISMATCH": "0", "UNTRACED": "0", "STALE": "0", "HUMAN_REVIEW": "0", "DRAFT_UNCHECKED": "0"})

    def test_mismatch_when_the_text_differs_from_the_fact_store(self):
        self.put(HTML.replace(f'data-src="{F1}">36', f'data-src="{F1}">35'), trace=[("html", "35", F1, "MATCH")] + TRACE_OK[1:])
        c = chips(self.doc())
        self.assertEqual([x["state"] for x in c], ["MISMATCH", "VERIFIED", "VERIFIED"])
        self.assertIn("35", c[0]["reason"])
        self.assertIn("36", c[0]["reason"])

    def test_mismatch_when_the_crosscheck_failed_that_number(self):
        self.put(trace=[("html", "36", F1, "FAIL")] + TRACE_OK[1:])
        self.assertEqual(self.states(), ["MISMATCH", "VERIFIED", "VERIFIED"])

    def test_never_green_without_a_crosscheck_row(self):
        """Planted: the value equals the store but the cross-check never saw it -> not VERIFIED."""
        self.put(trace=TRACE_OK[1:])
        self.assertEqual(self.states(), ["MISMATCH", "VERIFIED", "VERIFIED"])

    def test_mismatch_when_the_fact_id_is_not_in_the_store(self):
        self.put(facts={k: v for k, v in FACTS.items() if k != F2})
        self.assertEqual(self.states(), ["VERIFIED", "MISMATCH", "VERIFIED"])

    def test_untraced_when_a_number_has_no_fact_id(self):
        self.put(HTML.replace(f' data-src="{F2}"', ""))
        c = chips(self.doc())
        self.assertEqual([x["state"] for x in c], ["VERIFIED", "UNTRACED", "VERIFIED"])
        self.assertIsNone(c[1]["fact_id"])

    def test_untraced_when_a_number_is_plain_text(self):
        self.put(HTML.replace("when stored at", "when stored at 12.5 or"))
        d = self.doc()
        loose = [c for c in chips(d) if c["fact_id"] is None]
        self.assertEqual([(c["value"], c["state"]) for c in loose], [("12.5", "UNTRACED")])
        self.assertEqual(d["checklist"]["chips"]["UNTRACED"], "1")

    def test_stale_when_the_fact_changed_after_the_run(self):
        self.put()
        self.settings.current_facts = lambda: {**FACTS, F1: fact(F1, "24", "months")}
        c = chips(self.doc())
        self.assertEqual([x["state"] for x in c], ["STALE", "VERIFIED", "VERIFIED"])
        self.assertIn("24", c[0]["reason"])

    def test_a_fact_missing_from_the_current_store_is_not_called_stale(self):
        self.put()
        self.settings.current_facts = lambda: {}
        self.assertEqual(self.states(), ["VERIFIED"] * 3)

    def test_current_store_unreadable_means_no_stale(self):
        self.put()

        def boom():
            raise RuntimeError("no db")
        self.settings.current_facts = boom
        self.assertEqual(self.states(), ["VERIFIED"] * 3)

    def test_human_review_inside_the_review_route(self):
        html = HTML.replace("<p data-section=\"public\">The proposed", "<p data-section=\"public\">HUMAN REVIEW REQUIRED: a result is outside its limit. The proposed")
        self.put(html)
        d = self.doc()
        self.assertEqual([c["state"] for c in chips(d)], ["HUMAN_REVIEW"] * 3)
        self.assertTrue(d["blocks"][1]["human_review"])
        self.assertFalse(d["blocks"][0]["human_review"])

    def test_a_worse_state_is_not_hidden_by_human_review(self):
        html = HTML.replace("<p data-section=\"public\">The proposed", "<p data-section=\"public\">HUMAN REVIEW REQUIRED: x. The proposed").replace(f'data-src="{F1}">36', f'data-src="{F1}">35')
        self.put(html, trace=[("html", "35", F1, "MATCH")] + TRACE_OK[1:])
        self.assertEqual(self.states(), ["MISMATCH", "HUMAN_REVIEW", "HUMAN_REVIEW"])

    def test_headings_and_text_come_through_and_all_values_are_strings(self):
        self.put()
        d = self.doc()
        self.assertEqual((d["blocks"][0]["type"], d["blocks"][0]["level"]), ("heading", "1"))
        self.assertEqual(d["blocks"][0]["content"], [{"type": "text", "text": "Quality overall summary"}])
        self.assertEqual("".join(c.get("text", c.get("value", "")) for c in d["blocks"][1]["content"]),
                         "The proposed shelf life is 36 months when stored at 20°C to 25°C.")

        def no_floats(o):
            if isinstance(o, dict):
                return all(no_floats(v) for v in o.values())
            if isinstance(o, list):
                return all(no_floats(v) for v in o)
            return not isinstance(o, float)
        self.assertTrue(no_floats(d))

    def test_table_rows_become_tab_separated_blocks(self):
        html = HTML.replace("</body>", f'<table data-section="t"><tr><th>Test</th><th>Limit</th></tr><tr><td>Dissolution</td><td>NLT <span class="n" data-src="{F2}">20</span>%</td></tr></table></body>')
        self.put(html)
        rows = [b for b in self.doc()["blocks"] if b["type"] == "row"]
        self.assertEqual(len(rows), 2)
        self.assertEqual("".join(c.get("text", c.get("value", "")) for c in rows[1]["content"]), "Dissolution\tNLT 20%")

    def test_unknown_run_is_404_and_missing_html_is_404(self):
        self.put()
        self.assertEqual(self.client.get("/sections/run-nope/doc").status_code, 404)
        self.html.unlink()
        self.assertEqual(self.client.get(f"/sections/{self.run_id}/doc").status_code, 404)

    def test_the_old_sections_route_still_works(self):
        self.put()
        self.assertEqual(self.client.get(f"/sections/{self.run_id}").status_code, 200)

    def test_chip_state_function_can_fail(self):
        snap, trace = FACTS, {(F1, "36"): {"MATCH"}}
        self.assertEqual(section_doc.chip_state(F1, "36", snap, trace, None, False)[0], "VERIFIED")
        self.assertEqual(section_doc.chip_state(F1, "37", snap, trace, None, False)[0], "MISMATCH")
        self.assertEqual(section_doc.chip_state(None, "36", snap, trace, None, False)[0], "UNTRACED")
        self.assertEqual(section_doc.chip_state(F1, "36", snap, {}, None, False)[0], "MISMATCH")
        self.assertEqual(section_doc.chip_state(F1, "36", snap, trace, {F1: fact(F1, "99", "months")}, False)[0], "STALE")
        self.assertEqual(section_doc.chip_state(F1, "36", snap, trace, None, True)[0], "HUMAN_REVIEW")


def parts(*items):
    """Block parts: a str is text, a (fact_id,) tuple is a chip (a pointer: fact_id only, T-091)."""
    out = []
    for it in items:
        if isinstance(it, str):
            out.append({"t": "text", "text": it})
        else:
            out.append({"t": "chip", "fact_id": it[0]})
    return out


GOOD = [{"id": "b0", "type": "heading", "parts": parts("Quality overall summary")},
        {"id": "b1", "type": "paragraph", "parts": parts("The proposed shelf life is ", (F1,), " when stored at ", (F2,), " to ", (F3,), ".")}]


class UnretiredRunHidesFlaggedChips(SectionBase):
    """T-103: the same flagged chips DO lose their value while the run is not retired and no review passed (T-100 hiding); this shows the retire in SectionBase.put is what changes it."""
    retire_run = False

    def test_flagged_chip_value_is_hidden_without_retire_and_shown_with_it(self):
        self.put(HTML.replace("when stored at", "when stored at 12.5 or"))
        loose = [c for c in chips(self.doc()) if c["fact_id"] is None]
        self.assertEqual([c["value"] for c in loose], [None])                              # not retired, no passing review: hidden
        self.assertEqual([c["state"] for c in loose], ["UNTRACED"])
        review.retire(self.conn, self.key, self.run_id, self.table)
        loose = [c for c in chips(self.doc()) if c["fact_id"] is None]
        self.assertEqual([c["value"] for c in loose], ["12.5"])                            # retired: the value comes back


class DraftText(SectionBase):
    def setUp(self):
        super().setUp()
        self.put()

    def post(self, blocks, dry_run=False, run_id=None):
        return self.client.post(f"/sections/{run_id or self.run_id}/draft-text", json={"blocks": blocks, "dry_run": dry_run})

    def run_files(self):
        return {str(p.relative_to(self.tmp)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((self.tmp / "run1").rglob("*")) if p.is_file()}

    def test_clean_edit_passes_and_is_saved_in_a_new_folder(self):
        r = self.post(GOOD)
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual((j["verdict"], j["problems"], j["untraced"], j["chip_removed"]), ("PASS", [], [], False))
        self.assertEqual(j["saved_folder"], f"drafts/{self.run_id}/edit_1")
        folder = self.tmp / j["saved_folder"]
        self.assertEqual((folder / "draft_text.txt").read_text(encoding="utf-8"),
                         f"Quality overall summary\nThe proposed shelf life is [[{F1}]] when stored at [[{F2}]] to [[{F3}]].\n")
        saved = json.loads((folder / "draft_text.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["verdict"], "PASS")
        for b in saved["blocks"]:                                                     # a saved chip holds the fact id and nothing else
            for p in b["parts"]:
                self.assertEqual(set(p), {"t", "text"} if p["t"] == "text" else {"t", "fact_id"})
        self.assertEqual(section_doc.fill_values((folder / "draft_text.txt").read_text(encoding="utf-8"), json.loads(self.snap.read_text(encoding="utf-8"))),
                         "Quality overall summary\nThe proposed shelf life is 36 when stored at 20 to 25.\n")   # values come from the store when read
        self.assertNotIn(b"\r\n", (folder / "draft_text.txt").read_bytes())

    def test_each_save_is_a_new_folder_and_the_run_is_untouched(self):
        before, rows_before = self.run_files(), len(self.signature_rows())
        from ectd_engine.ledger import core
        ledger_before = len(core.fetch_rows(self.conn, self.table))
        a, b = self.post(GOOD).json()["saved_folder"], self.post(GOOD).json()["saved_folder"]
        self.assertEqual((a.rsplit("/", 1)[1], b.rsplit("/", 1)[1]), ("edit_1", "edit_2"))
        self.assertEqual(self.run_files(), before)                                   # no run file changed or was added
        self.assertEqual(len(core.fetch_rows(self.conn, self.table)), ledger_before)  # no ledger row
        self.assertEqual(len(self.signature_rows()), rows_before)
        self.assertEqual(self.approval()["signatures"], [])

    def test_dry_run_saves_nothing(self):
        j = self.post(GOOD, dry_run=True).json()
        self.assertEqual((j["verdict"], j["saved_folder"], j["dry_run"]), ("PASS", None, True))
        self.assertFalse((self.tmp / "drafts").exists())

    def test_typed_digits_fail_with_their_position(self):
        blocks = [GOOD[0], {"id": "b1", "type": "paragraph", "parts": parts("Shelf life is ", (F1,), " or 12.5 maybe")}]
        j = self.post(blocks, dry_run=True).json()
        self.assertEqual(j["verdict"], "FAIL")
        self.assertEqual(j["untraced"], [{"block": "b1", "start": "19", "end": "23", "text": "12.5"}])   # chip counts as ONE position
        self.assertIn("UNTRACED_NUMBER", [p["code"] for p in j["problems"]])

    def test_number_words_fail_too(self):
        j = self.post([{"id": "b0", "type": "paragraph", "parts": parts("The shelf life is twice as long.")}], dry_run=True).json()
        self.assertEqual([u["text"] for u in j["untraced"]], ["twice"])

    def test_a_number_sent_as_text_fails_and_a_chip_without_fact_id_is_refused(self):
        blocks = [{"id": "b0", "type": "paragraph", "parts": parts("Stored at 20 degrees")}]
        j = self.post(blocks, dry_run=True).json()
        self.assertEqual([u["text"] for u in j["untraced"]], ["20"])
        for chip in ({"t": "chip"}, {"t": "chip", "fact_id": None}, {"t": "chip", "fact_id": ""}):
            r = self.post([{"id": "b0", "type": "paragraph", "parts": [chip]}], dry_run=True)
            self.assertEqual(r.status_code, 400, chip)

    def test_removing_a_chip_is_a_blocker(self):
        blocks = [GOOD[0], {"id": "b1", "type": "paragraph", "parts": parts("The proposed shelf life is ", (F1,), " when stored at ", (F2,), ".")}]
        j = self.post(blocks).json()
        self.assertEqual(j["verdict"], "FAIL")
        self.assertTrue(j["chip_removed"])
        self.assertEqual(j["removed"], [F3])
        self.assertIn("CHIP_REMOVED", [p["code"] for p in j["problems"]])
        self.assertIsNotNone(j["saved_folder"])                                       # still saved as a draft, with the blocker recorded
        saved = json.loads((self.tmp / j["saved_folder"] / "draft_text.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["chip_removed"])

    def codes(self, blocks):
        r = self.post(blocks, dry_run=True)
        self.assertEqual(r.status_code, 200, r.text)
        return [p["code"] for p in r.json()["problems"]]

    def test_a_duplicated_chip_fails(self):
        copy = [GOOD[0], {"id": "b1", "type": "paragraph", "parts": GOOD[1]["parts"] + parts(" Again ", (F1,))}]
        self.assertEqual(self.codes(copy), ["CHIP_DUPLICATED"])
        self.assertEqual(self.post(copy, dry_run=True).json()["verdict"], "FAIL")

    def test_two_chips_swapped_fail_with_chip_order_changed(self):
        swapped = [GOOD[0], {"id": "b1", "type": "paragraph", "parts": parts("The proposed shelf life is ", (F2,), " when stored at ", (F1,), " to ", (F3,), ".")}]
        self.assertEqual(self.codes(swapped), ["CHIP_ORDER_CHANGED"])
        self.assertEqual(self.codes(GOOD), [])                                           # control: the run's own order passes

    def test_an_unknown_fact_id_fails(self):
        bad = [GOOD[0], {"id": "b1", "type": "paragraph", "parts": GOOD[1]["parts"] + parts(("M23-NOT-A-FACT",))}]
        self.assertIn("UNKNOWN_FACT", self.codes(bad))

    def test_a_forged_value_or_any_extra_chip_field_is_refused_with_400_and_nothing_saved(self):
        for extra in ({"value": "999"}, {"state": "VERIFIED"}, {"unit": "months"}, {"label": "shelf"}):
            chip = {"t": "chip", "fact_id": F1, **extra}
            blocks = [GOOD[0], {"id": "b1", "type": "paragraph", "parts": [chip] + GOOD[1]["parts"][1:]}]
            for dry in (True, False):
                r = self.post(blocks, dry_run=dry)
                self.assertEqual(r.status_code, 400, (extra, r.text))
                self.assertNotIn("999", r.text)
        self.assertFalse((self.tmp / "drafts").exists())
        r = self.post([{"id": "b0", "type": "paragraph", "parts": [{"t": "text", "text": "x", "fact_id": F1}]}])    # a text part must not carry a pointer either
        self.assertEqual(r.status_code, 400)

    def test_the_forged_value_is_never_saved_even_in_a_chip_the_api_accepts(self):
        j = self.post(GOOD).json()                                                      # control: a clean chip saves only its id
        self.assertNotIn('"value"', (self.tmp / j["saved_folder"] / "draft_text.json").read_text(encoding="utf-8"))

    def raw(self, body, **kw):
        return self.client.post(f"/sections/{self.run_id}/draft-text", content=body, headers={"Content-Type": "application/json"}, **kw)

    def test_a_body_over_200_kb_is_413_before_anything_is_read(self):
        def body(n):                                                                    # n text parts of 14700 characters (each part is under its own 20000 limit)
            return json.dumps({"blocks": [{"id": "b0", "type": "paragraph", "parts": [{"t": "text", "text": "x" * 14700}] * n}], "dry_run": True})
        big, ok = body(14), body(13)
        self.assertGreater(len(big), 200 * 1024)
        self.assertLess(len(big), 200 * 1024 + 2000)                                    # about 201 KB, so only the size rule can refuse it
        self.assertLess(len(ok), 200 * 1024)
        self.assertEqual(self.raw(big).status_code, 413)
        self.assertEqual(self.raw(ok).status_code, 200)                                 # control: just under the limit
        self.assertEqual(self.raw("{not json" + " " * (200 * 1024)).status_code, 413)   # size is checked before the JSON is even parsed
        self.assertFalse((self.tmp / "drafts").exists())

    def test_501_parts_is_413_and_500_is_not(self):
        def body(n):
            return {"blocks": [{"id": "b0", "type": "paragraph", "parts": [{"t": "text", "text": "a"}] * n}], "dry_run": True}
        self.assertEqual(self.client.post(f"/sections/{self.run_id}/draft-text", json=body(501)).status_code, 413)
        self.assertEqual(self.client.post(f"/sections/{self.run_id}/draft-text", json=body(500)).status_code, 200)
        two = {"blocks": [{"id": f"b{i}", "type": "paragraph", "parts": [{"t": "text", "text": "a"}] * 251} for i in range(2)], "dry_run": True}    # parts counted over all blocks
        self.assertEqual(self.client.post(f"/sections/{self.run_id}/draft-text", json=two).status_code, 413)

    def test_a_body_that_is_not_json_is_400(self):
        self.assertEqual(self.raw("{not json").status_code, 400)

    def test_forbidden_form_uses_the_existing_validator_rule(self):
        blocks = GOOD + [{"id": "b2", "type": "paragraph", "parts": parts("- a bullet")}]
        self.assertIn("FORBIDDEN_FORM", [p["code"] for p in self.post(blocks, dry_run=True).json()["problems"]])

    def test_exempt_section_names_are_not_flagged(self):
        blocks = [{"id": "b0", "type": "heading", "parts": parts("2.3.P.8 Stability")}] + GOOD[1:]
        self.assertEqual(self.post(blocks, dry_run=True).json()["verdict"], "PASS")

    def test_bad_run_ids_and_bodies(self):
        self.assertEqual(self.post(GOOD, run_id="run-nope").status_code, 404)
        self.assertEqual(self.post(GOOD, run_id="a b").status_code, 400)
        self.assertFalse((self.tmp / "drafts").exists())
        r = self.client.post(f"/sections/{self.run_id}/draft-text", json={"blocks": [{"id": "x", "type": "paragraph", "parts": [{"t": "text", "text": "SECRET-INPUT" * 5000}]}]})
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("SECRET-INPUT", r.text)
        self.assertEqual(self.client.post(f"/sections/{self.run_id}/draft-text", json={"blocks": [{"id": "x", "type": "evil", "parts": []}]}).status_code, 422)

    def test_cors_allows_post_from_the_dev_page_only(self):
        ok = self.client.options(f"/sections/{self.run_id}/draft-text", headers={"Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "POST",
                                                                                "Access-Control-Request-Headers": "content-type"})
        self.assertEqual(ok.headers.get("access-control-allow-origin"), "http://127.0.0.1:5173")
        bad = self.client.options(f"/sections/{self.run_id}/draft-text", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
        self.assertIsNone(bad.headers.get("access-control-allow-origin"))

    def test_check_draft_can_fail(self):
        clean = [{"id": "a", "type": "paragraph", "parts": parts("x ", (F1,))}]
        self.assertEqual(section_doc.check_draft([F1], clean)["verdict"], "PASS")
        self.assertEqual(section_doc.check_draft([F1], [{"id": "a", "type": "paragraph", "parts": parts("x 7 ", (F1,))}])["verdict"], "FAIL")
        self.assertEqual(section_doc.check_draft([F1, F2], clean)["verdict"], "FAIL")
        two = [{"id": "a", "type": "paragraph", "parts": parts((F2,), (F1,))}]
        self.assertEqual(section_doc.check_draft([F1, F2], two)["problems"][0]["code"], "CHIP_ORDER_CHANGED")
        self.assertEqual(section_doc.check_draft([F1, F1], [{"id": "a", "type": "paragraph", "parts": parts((F1,))}])["problems"][0]["code"], "CHIP_REMOVED")
        self.assertEqual(section_doc.check_draft([F1], [{"id": "a", "type": "paragraph", "parts": parts((F1,), (F1,))}])["problems"][0]["code"], "CHIP_DUPLICATED")


class FixAndFoldIns(SectionBase):
    """T-092: the one-click fix (same chip list, fact ids only, saved as a NEW draft, values read from the store) and the two fold-ins."""

    def setUp(self):
        super().setUp()
        self.put()

    def post_raw(self, raw, run_id=None):
        return self.client.post(f"/sections/{run_id or self.run_id}/draft-text", content=raw, headers={"Content-Type": "application/json"})

    def test_fix_click_saves_a_new_draft_where_the_mismatch_chip_is_unchecked_not_green(self):
        self.put(HTML.replace(f'data-src="{F1}">36', f'data-src="{F1}">35'), trace=[("html", "35", F1, "MATCH")] + TRACE_OK[1:])
        self.assertEqual(self.states(), ["MISMATCH", "VERIFIED", "VERIFIED"])             # the run shows 35, the store holds 36
        sent = {"blocks": GOOD, "dry_run": False}                                          # the click sends the same chips: fact ids only
        for b in sent["blocks"]:
            for p in b["parts"]:
                self.assertEqual(set(p), {"t", "text"} if p["t"] == "text" else {"t", "fact_id"})
        j = self.client.post(f"/sections/{self.run_id}/draft-text", json=sent).json()
        self.assertEqual([(c["fact_id"], c["value"], c["state"]) for c in j["chips"]], [(F1, "36", "DRAFT_UNCHECKED"), (F2, "20", "VERIFIED"), (F3, "25", "VERIFIED")])   # T-093: the run's cross-check saw 35, never 36
        folder = self.tmp / j["saved_folder"]
        text = (folder / "draft_text.txt").read_text(encoding="utf-8")
        self.assertIn(f"[[{F1}]]", text)
        self.assertNotIn("35", text)                                                       # the wrong value is nowhere in the new draft
        self.assertEqual(section_doc.fill_values(text, json.loads(self.snap.read_text(encoding="utf-8"))).count("36"), 1)

    def test_fix_chip_state_can_fail(self):
        """Planted: an unknown fact, a changed store and a review block must not come out VERIFIED."""
        snap = FACTS
        blocks = [{"id": "a", "type": "paragraph", "parts": parts((F1,), (F2,), ("nope",))}]
        got = {c["fact_id"]: c["state"] for c in section_doc.draft_chips(blocks, snap, {**FACTS, F1: fact(F1, "24", "months")}, {F2})}
        self.assertEqual(got, {F1: "STALE", F2: "HUMAN_REVIEW", "nope": "MISMATCH"})
        trace = section_doc.read_trace(self.render)
        self.assertEqual([c["state"] for c in section_doc.draft_chips(blocks[:1], snap, None, set(), trace)][:2], ["VERIFIED", "VERIFIED"])

    def draft_states(self, trace):
        self.put(trace=trace)
        blocks = [{"id": "a", "type": "paragraph", "parts": parts((F1,))}]
        return [c["state"] for c in section_doc.draft_chips(blocks, FACTS, FACTS, set(), section_doc.read_trace(self.render))]

    def test_t093_a_fixed_chip_is_verified_only_with_a_crosscheck_pass_row(self):
        """Planted (each can fail): FAIL row -> MISMATCH; no row -> DRAFT_UNCHECKED; PASS (MATCH) row -> VERIFIED; a row for another number is no row."""
        self.assertEqual(self.draft_states([("html", "36", F1, "FAIL")]), ["MISMATCH"])
        self.assertEqual(self.draft_states([("html", "20", F2, "MATCH")]), ["DRAFT_UNCHECKED"])
        self.assertEqual(self.draft_states([("html", "36", F1, "MATCH")]), ["VERIFIED"])
        self.assertEqual(self.draft_states([("html", "35", F1, "MATCH")]), ["DRAFT_UNCHECKED"])
        self.assertEqual(self.draft_states([("html", "35", F1, "FAIL"), ("html", "36", F1, "MATCH")]), ["MISMATCH"])
        self.assertEqual(section_doc.draft_chips([{"id": "a", "type": "paragraph", "parts": parts((F1,))}], FACTS, None, set())[0]["state"], "DRAFT_UNCHECKED")   # no trace at all

    def test_t093_over_the_api_unchecked_is_amber_and_listed_in_the_checklist(self):
        self.put(trace=TRACE_OK[1:])
        j = self.client.post(f"/sections/{self.run_id}/draft-text", json={"blocks": GOOD, "dry_run": True}).json()
        self.assertEqual([c["state"] for c in j["chips"]], ["DRAFT_UNCHECKED", "VERIFIED", "VERIFIED"])
        self.assertIn("DRAFT_UNCHECKED", section_doc.STATES)
        self.put(trace=[("html", "36", F1, "MATCH"), ("html", "20", F2, "FAIL"), ("html", "25", F3, "MATCH")])
        j = self.client.post(f"/sections/{self.run_id}/draft-text", json={"blocks": GOOD, "dry_run": True}).json()
        self.assertEqual([c["state"] for c in j["chips"]], ["VERIFIED", "MISMATCH", "VERIFIED"])

    def test_typed_chip_token_is_400(self):
        for text in ("see [[SECRETWORD]] here", "SECRETWORD ]]", "[["):
            r = self.client.post(f"/sections/{self.run_id}/draft-text", json={"blocks": [{"id": "a", "type": "paragraph", "parts": [{"t": "text", "text": text}]}]})
            self.assertEqual(r.status_code, 400, text)
            self.assertIn("TOKEN_IN_TEXT", r.text)
            self.assertNotIn("SECRETWORD", r.text)                                       # the input is never echoed
        r = self.client.post(f"/sections/{self.run_id}/draft-text", json={"blocks": [{"id": "a", "type": "paragraph", "parts": [{"t": "chip", "fact_id": "a]]b"}]}]})
        self.assertEqual(r.status_code, 400)
        self.assertFalse((self.tmp / "drafts").exists())
        ok = self.client.post(f"/sections/{self.run_id}/draft-text", json={"blocks": GOOD, "dry_run": True})
        self.assertEqual(ok.status_code, 200)                                              # normal text and chips are still fine

    def test_too_deep_json_is_400_never_500(self):
        for raw in (b"[" * 100000, b'{"a":' * 30000 + b"1", b'{"blocks": [' + b"[" * 100000):
            r = self.post_raw(raw)
            self.assertEqual(r.status_code, 400, r.text[:100])
        r = self.post_raw(b'{"blocks": ' + b"[" * 3000 + b"]" * 3000 + b"}")
        self.assertIn(r.status_code, (400, 422))
        self.assertFalse((self.tmp / "drafts").exists())


class Unmapped(DossierBase):
    def test_unknown_docx_stem_is_unmapped_and_blocked_never_2_3(self):
        rid = self.another_run(stem="ZZ99")
        tree = self.dossier()
        sec = find(tree, "UNMAPPED")
        self.assertIsNotNone(sec)
        self.assertEqual((sec["status"], sec["run_id"]), ("BLOCKED", rid))
        self.assertIn("UNMAPPED_SECTION", sec["blockers"])
        self.assertIn("UNMAPPED_SECTION", find(tree, "MUNMAPPED")["blockers"])
        self.assertEqual(find(tree, "2.3")["run_id"], self.run_id)                    # the real 2.3 run is not replaced
        self.assertNotIn(rid, [c["run_id"] for c in find(tree, "2.3")["children"]])

    def test_a_known_stem_is_still_mapped(self):
        self.another_run(stem="M23")
        self.assertIsNone(find(self.dossier(), "UNMAPPED"))


if __name__ == "__main__":
    unittest.main()
