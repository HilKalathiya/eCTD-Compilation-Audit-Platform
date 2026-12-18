"""Tests for T-092: GET /evidence/{fact_id} shows the exact CSV row or PDF page of a fact, refuses a changed source or any path, and every chip of the latest real run opens a source."""
import hashlib
import json
import re
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ectd_engine.api import evidence, section_doc
from ectd_engine.api.app import Settings, create_app
from tests.test_api import ApiBase

REPO = Path(__file__).resolve().parent.parent
HEAD = "condition,month,attribute,value,unit,limit,source\n"
ROWS = ["25C/60%RH,36,assay,98.5,%,,FDA ChemR 215341 p.5\n", "20-25C CRT,36,expiry_period_proposed,36,months,,FDA ChemR 215341 p.5\n",
        "25C/60%RH,36,dissolution,96.00,% dissolved,NLT 80,DEMO p.5\n", "25C/60%RH,24,dissolution,91.00,% dissolved,NLT 80,DEMO p.5\n"]
FID_L, FID_S = "M23-SPEC-LEK-dissolution_av", "M23-STAT|25C/60%RH|dissolution|min"
FID_A, FID_B, FID_D = "M23-P8|25C/60%RH|assay|36", "M23-P8|25C/60%RH|expiry_period_proposed|36", "M23-P8|25C/60%RH|storage_low|36"
FID_H = "M23-P8|25C/60%RH|storage_high|36"


def tiny_pdf():
    """A one-page PDF made by hand (bytes only), so no real PDF is ever opened."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>", "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n".encode("ascii")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii") + b"".join(f"{o:010d} 00000 n \n".encode("ascii") for o in offsets)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")


def check_opens_source(test, client, fact_id, run_id=None):
    """The check used for every chip: the source opens, and for a CSV row the highlighted cell holds the value of the fact. Raises AssertionError if not."""
    r = client.get(f"/evidence/{fact_id}" + (f"?run_id={run_id}" if run_id else ""))
    test.assertEqual(r.status_code, 200, f"{fact_id}: {r.text[:200]}")
    j = r.json()
    test.assertIn(j["kind"], ("csv_row", "pdf"), f"{fact_id}: {j}")
    test.assertIsNotNone(j.get("check"), f"{fact_id}: a highlight must carry a check result, never null")      # T-093
    test.assertEqual(j["check"], "PASS", f"{fact_id}: {j.get('check_reason')} (cell {j.get('cell_text')!r})")
    if j["kind"] == "csv_row":
        test.assertEqual(j["cells"][int(j["highlight_index"])], j["cell_text"])
        if j["highlight"] in ("value", "limit"):
            test.assertEqual(j["cell_equals_fact"], "true", f"{fact_id}: the cell {j['cell_text']!r} is not the fact's value")
    else:
        test.assertTrue(j["page"].isdigit())
    return j


class EvidenceBase(ApiBase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "stab.csv"
        self.src.write_text(HEAD + "".join(ROWS), encoding="utf-8", newline="\n")
        self.pdf = self.tmp / "t.pdf"
        self.pdf.write_bytes(tiny_pdf())
        self.pdf_sha = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        self.settings.csv_path = self.src
        self.settings.evidence_pdfs = {"TESTPDF": (self.pdf, self.pdf_sha)}
        self.client = TestClient(create_app(self.settings))
        self.write_snapshot()

    def write_snapshot(self, **over):
        version = "sha256:" + hashlib.sha256(self.src.read_bytes()).hexdigest()[:12]
        base = {"doc_id": "finerenone_stability.csv", "doc_version": version}
        facts = {
            FID_A: {**base, "fact_id": FID_A, "value_text": "98.5", "unit": "%", "locator": "row=2", "page": "5"},
            FID_B: {**base, "fact_id": FID_B, "value_text": "36", "unit": "months", "locator": "row=3", "page": "5"},
            FID_D: {**base, "fact_id": FID_D, "value_text": "20", "unit": "C", "locator": "typed=page=5", "page": "5", "derived": "yes", "condition": "20-25C CRT"},
            FID_H: {**base, "fact_id": FID_H, "value_text": "25", "unit": "C", "locator": "typed=page=5", "page": "5", "derived": "yes", "condition": "20-25C CRT"},
            "PDFF": {"fact_id": "PDFF", "value_text": "0.15", "unit": "%", "doc_id": "TESTPDF", "doc_version": "Step 4 2006-06-02", "locator": "typed=page=1", "page": "1"},
            "PDFB": {"fact_id": "PDFB", "value_text": "0.15", "unit": "%", "doc_id": "TESTPDF", "doc_version": "x", "locator": "typed=page=1", "bbox": "10,20,30.5,40"},
            FID_L: {**base, "fact_id": FID_L, "value_text": "80", "unit": "% dissolved", "locator": "row=4", "family": "spec", "basis": "csv limit column", "limit_kind": "NLT", "attribute": "dissolution"},
            "D36": {**base, "fact_id": "D36", "value_text": "96.00", "unit": "% dissolved", "locator": "row=4", "family": "stability", "kind": "demo", "condition": "25C/60%RH", "attribute": "dissolution"},
            "D24": {**base, "fact_id": "D24", "value_text": "91.00", "unit": "% dissolved", "locator": "row=5", "family": "stability", "kind": "demo", "condition": "25C/60%RH", "attribute": "dissolution"},
            "NOSRC": {"fact_id": "NOSRC", "value_text": "1", "unit": "", "doc_id": "elsewhere.docx", "doc_version": "v", "locator": "para=1"},
        }
        for k, v in over.items():
            facts[k] = {**facts[k], **v}
        self.snap.write_text(json.dumps(facts), encoding="utf-8")

    def get(self, fact_id, run=True):
        return self.client.get(f"/evidence/{fact_id}" + (f"?run_id={self.run_id}" if run else ""))


class CsvSource(EvidenceBase):
    def test_a_csv_fact_shows_its_exact_row_with_the_value_cell_highlighted(self):
        j = check_opens_source(self, self.client, FID_A, self.run_id)
        self.assertEqual((j["kind"], j["row"], j["highlight"], j["cell_text"]), ("csv_row", "2", "value", "98.5"))
        self.assertEqual(j["header"], HEAD.strip().split(","))
        self.assertEqual(j["cells"][:4], ["25C/60%RH", "36", "assay", "98.5"])
        self.assertEqual(j["highlight_index"], "3")

    def test_a_derived_fact_shows_the_row_it_was_read_from_and_marks_the_condition(self):
        j = check_opens_source(self, self.client, FID_D, self.run_id)
        self.assertEqual((j["row"], j["highlight"], j["derived_from"]), ("3", "condition", FID_B))

    def test_a_limit_read_from_the_limit_column_highlights_that_column(self):
        j = check_opens_source(self, self.client, FID_L, self.run_id)
        self.assertEqual((j["highlight"], j["cell_text"], j["cell_equals_fact"]), ("limit", "NLT 80", "true"))
        self.write_snapshot(**{FID_L: {"value_text": "85"}})                               # planted: the fact says 85, the cell says 80
        with self.assertRaises(AssertionError):
            check_opens_source(self, self.client, FID_L, self.run_id)

    def test_a_stat_fact_shows_the_row_it_was_picked_from(self):
        j = check_opens_source(self, self.client, FID_S, self.run_id)
        self.assertEqual((j["row"], j["cell_text"], j["derived_from"]), ("5", "91.00", "D24"))
        self.assertEqual(check_opens_source(self, self.client, FID_S.replace("min", "max"), self.run_id)["row"], "4")
        self.assertEqual(self.get("M23-STAT|25C/60%RH|nothing|max").status_code, 404)

    def check_of(self, fid, run=True):
        j = self.get(fid, run).json()
        self.assertIn(j["check"], ("PASS", "CHECK_FAILED"), j)            # never null
        return j["check"], j

    def edit_row(self, n, old, new):
        lines = self.src.read_text(encoding="utf-8").split("\n")
        lines[n - 1] = lines[n - 1].replace(old, new)
        self.src.write_text("\n".join(lines), encoding="utf-8", newline="\n")
        self.write_snapshot()                                              # the new file hash goes into the facts: only the cell text differs

    def test_t093_every_highlight_kind_has_a_check_that_passes_on_good_data(self):
        for fid in (FID_A, FID_D, FID_H, FID_L, FID_S, "PDFF"):
            self.assertEqual(self.check_of(fid)[0], "PASS", fid)
        self.assertEqual(self.check_of(FID_D)[1]["highlight"], "condition")
        self.assertEqual(self.check_of(FID_B)[0], "PASS")

    def test_t107_the_condition_and_attribute_cells_must_name_the_facts_own_labels(self):
        own = {"condition": "25C/60%RH", "attribute": "assay"}
        self.write_snapshot(**{FID_A: own})
        self.assertEqual(self.check_of(FID_A)[0], "PASS")                                   # the same file passes with the right labels
        self.write_snapshot(**{FID_A: {"condition": "30C/65%RH", "attribute": "assay"}})   # planted: the number is right, the storage condition is not
        got = self.check_of(FID_A)
        self.assertEqual((got[0], got[1]["check_reason"][:9]), ("CHECK_FAILED", "CONDITION"))
        self.assertEqual(got[1]["cell_equals_fact"], "false")
        self.write_snapshot(**{FID_A: {"condition": "25C/60%RH", "attribute": "impurity"}})   # planted: right number, another test
        got = self.check_of(FID_A)
        self.assertEqual((got[0], got[1]["check_reason"][:9]), ("CHECK_FAILED", "ATTRIBUTE"))
        self.write_snapshot(**{FID_A: own})
        self.assertEqual(self.check_of(FID_A)[0], "PASS")                                   # and back to clean on the very same file

    def test_t107_spaces_case_and_the_degree_sign_do_not_matter_but_a_substring_does_not_pass(self):
        own = {"condition": "25C/60%RH", "attribute": "assay"}
        self.edit_row(2, "25C/60%RH,36,assay", "25 \u00b0C/60% RH,36,Assay")
        self.write_snapshot(**{FID_A: own})
        self.assertEqual(self.check_of(FID_A)[0], "PASS")
        for cell in ("125C/60%RH", "25C/60%RH extra", "5C/60%RH", "25C/60%"):            # the fact's label is inside the cell, or the cell inside the fact's: never equal
            self.src.write_text(HEAD + "".join(ROWS), encoding="utf-8", newline="\n")
            self.edit_row(2, "25C/60%RH,36,assay", f"{cell},36,assay")
            self.write_snapshot(**{FID_A: own})
            self.assertEqual(self.check_of(FID_A)[0], "CHECK_FAILED", cell)
        self.assertEqual(evidence.check_labels(["condition", "attribute"], ["25C", "assay"], {"condition": "25C/60%RH", "attribute": "assay"})[0], "CHECK_FAILED")
        self.assertEqual(evidence.check_labels(["value"], ["1"], {"condition": "25C/60%RH"})[0], "PASS")          # a column the file does not have is not compared

    def test_t093_condition_cell_parse_can_fail(self):
        """The cell parser itself: whole-cell match, yields exactly the chip's end of the range."""
        c = evidence.check_highlight
        self.assertEqual(c("condition", "20-25C CRT", "20", "M23-P8|20-25C CRT|storage_low|36")[0], "PASS")
        self.assertEqual(c("condition", "20-25C CRT", "25", "M23-P8|20-25C CRT|storage_high|36")[0], "PASS")
        self.assertEqual(c("condition", "20-30C CRT", "25", "M23-P8|20-25C CRT|storage_high|36")[0], "CHECK_FAILED")
        self.assertEqual(c("condition", "20-30C CRT", "20", "M23-P8|20-25C CRT|storage_low|36")[0], "PASS")
        for odd in ("", "room temperature", "20-25C CRT and more words 5", "x20-25C CRT", "20-25C CRT; 20-25C CRT", "20-25 CRT"):
            self.assertEqual(c("condition", odd, "20", "M23-P8|x|storage_low|36")[0], "CHECK_FAILED", odd)
        self.assertEqual(c("condition", "20-25C CRT", "20", "M23-P8|x|expiry_period_proposed|36")[0], "CHECK_FAILED")     # not a low/high fact: unparseable, never null
        self.assertEqual(c("attribute", "Dissolution (15 min)", "15", "M23-STAT|25C/60%RH|Dissolution (15 min)|timepoint")[0], "PASS")
        self.assertEqual(c("attribute", "Dissolution (30 min)", "15", "x")[0], "CHECK_FAILED")
        self.assertEqual(c("attribute", "Dissolution", "15", "x")[0], "CHECK_FAILED")
        self.assertEqual(c("attribute", "Dissolution (15 min) extra", "15", "x")[0], "CHECK_FAILED")
        self.assertEqual(c("nope", "1", "1", "x")[0], "CHECK_FAILED")

    def test_t093_planted_limit_cells(self):
        """'NLT 81' vs chip 80 fails; the unseen word 'min. 80' fails (allowlist); the pinned words pass."""
        c = evidence.check_highlight
        for cell in ("NLT 80", "NMT 80", "NLT. 80", "NMT. 80", "not less than 80", "Not More Than 80", "80"):
            self.assertEqual(c("limit", cell, "80", "x")[0], "PASS", cell)
        for cell in ("NLT 81", "min. 80", "minimum 80", "at least 80", "NLT 80.0", "NLTT 80", "NLT 80 %", ""):
            self.assertEqual(c("limit", cell, "80", "x")[0], "CHECK_FAILED", cell)
        self.assertEqual(c("value", " 98.5 ", "98.5", "x")[0], "PASS")
        self.assertEqual(c("value", "98.50", "98.5", "x")[0], "CHECK_FAILED")                      # string-equal, not number-equal
        self.assertEqual(c("value", "98.5", "", "x")[0], "CHECK_FAILED")

    def reason_code(self, got):
        self.assertEqual(got[0], "CHECK_FAILED", got)
        return got[1].split(":")[0]

    def test_t094_planted_meaning_checks_each_fails_with_its_own_reason(self):
        """Same number, wrong meaning: the facts are fixed, only the cell is edited. Each planted cell fails with its OWN reason; the good cells pass."""
        c = evidence.check_highlight
        nlt, nmt = {"limit_kind": "NLT"}, {"limit_kind": "NMT"}
        self.assertEqual(self.reason_code(c("limit", "NMT 80", "80", "x", nlt)), "LIMIT_DIRECTION")           # a flipped limit shares the number
        self.assertEqual(self.reason_code(c("limit", "not more than 80", "80", "x", nlt)), "LIMIT_DIRECTION")
        self.assertEqual(self.reason_code(c("limit", "NLT 80", "80", "x", nmt)), "LIMIT_DIRECTION")
        self.assertEqual(self.reason_code(c("limit", "80", "80", "x", nlt)), "LIMIT_DIRECTION")               # no direction word at all, the fact has one
        self.assertEqual(self.reason_code(c("limit", "NLT 80", "80", "x", {"limit_kind": "ABOUT"})), "LIMIT_DIRECTION")   # an unknown kind never passes
        for cell in ("NLT 80", "NLT. 80", "not less than 80", "Not Less Than 80"):
            self.assertEqual(c("limit", cell, "80", "x", nlt)[0], "PASS", cell)
        for cell in ("NMT 80", "NMT. 80", "not more than 80"):
            self.assertEqual(c("limit", cell, "80", "x", nmt)[0], "PASS", cell)
        self.assertEqual(self.reason_code(c("limit", "NLT 81", "80", "x", nlt)), "the cell says something other than the fact's value")   # the number is still checked
        dis = {"attribute": "Dissolution (15 min)"}
        self.assertEqual(c("attribute", "Dissolution (15 min)", "15", "x", dis)[0], "PASS")
        self.assertEqual(self.reason_code(c("attribute", "Assay (15 min)", "15", "x", dis)), "ATTRIBUTE")      # same minutes, another test
        self.assertEqual(self.reason_code(c("attribute", "dissolution (15 min)", "15", "x", dis)), "ATTRIBUTE")   # the case as stored
        crt, fid_lo, fid_hi = {"condition": "20-25C CRT"}, "M23-P8|20-25C CRT|storage_low|36", "M23-P8|20-25C CRT|storage_high|36"
        self.assertEqual((c("condition", "20-25C CRT", "20", fid_lo, crt)[0], c("condition", "20-25C CRT", "25", fid_hi, crt)[0]), ("PASS", "PASS"))
        self.assertEqual(self.reason_code(c("condition", "20-25C XYZ", "20", fid_lo, crt)), "CONDITION")        # another condition word
        self.assertEqual(self.reason_code(c("condition", "20-25C", "20", fid_lo, crt)), "CONDITION")           # the word is missing but the fact has one
        self.assertEqual(self.reason_code(c("condition", "25-20C CRT", "25", fid_lo, crt)), "CONDITION_ORDER")   # low above high
        self.assertEqual(c("condition", "20-25C", "20", fid_lo, {"condition": "20-25C"})[0], "PASS")           # the fact has no word: none is required

    def test_t094_over_the_api_a_flipped_limit_cell_fails(self):
        self.write_snapshot(**{FID_L: {"limit_kind": "NMT"}})                 # the fact says NMT, the cell (NLT 80) keeps the number 80
        j = self.get(FID_L).json()
        self.assertEqual(j["check"], "CHECK_FAILED")
        self.assertTrue(j["check_reason"].startswith("LIMIT_DIRECTION"), j["check_reason"])
        self.write_snapshot()
        self.assertEqual(self.check_of(FID_L)[0], "PASS")

    def test_t093_over_the_api_a_changed_limit_cell_and_condition_cell_fail(self):
        self.edit_row(4, "NLT 80", "NLT 81")
        self.assertEqual(self.check_of(FID_L)[0], "CHECK_FAILED")
        self.edit_row(4, "NLT 81", "min. 80")
        self.assertEqual(self.check_of(FID_L)[0], "CHECK_FAILED")
        self.edit_row(4, "min. 80", "NLT 80")
        self.assertEqual(self.check_of(FID_L)[0], "PASS")
        self.assertEqual((self.check_of(FID_D)[0], self.check_of(FID_H)[0]), ("PASS", "PASS"))
        self.edit_row(3, "20-25C CRT,36,expiry", "20-30C CRT,36,expiry")                             # the chip says 25, the cell now says 20-30C
        self.assertEqual(self.check_of(FID_H)[0], "CHECK_FAILED")
        self.assertEqual(self.check_of(FID_D)[0], "PASS")                                            # the low end is still 20: only the changed end fails
        self.edit_row(3, "20-30C CRT,36,expiry", "twenty to thirty,36,expiry")                       # unparseable: CHECK_FAILED, never null
        self.assertEqual((self.check_of(FID_D)[0], self.check_of(FID_H)[0]), ("CHECK_FAILED", "CHECK_FAILED"))

    def test_t093_an_unknown_fact_id_is_echoed_for_at_most_64_characters(self):
        long = "X" * 300
        r = self.get(long)
        self.assertEqual(r.status_code, 404)
        self.assertIn("X" * 64, r.text)
        self.assertNotIn("X" * 65, r.text)
        self.assertNotIn("X" * 65, self.client.get(f"/facts/{long}?run_id={self.run_id}").text)

    def test_planted_wrong_row_number_makes_the_check_fail(self):
        """The same check that every chip passes must fire when a fact points at the wrong row."""
        self.write_snapshot(**{FID_A: {"locator": "row=3"}})
        with self.assertRaises(AssertionError):
            check_opens_source(self, self.client, FID_A, self.run_id)
        self.write_snapshot(**{FID_A: {"locator": "row=9"}})
        self.assertEqual(self.get(FID_A).status_code, 404)

    def test_a_source_file_edited_after_the_run_is_source_changed(self):
        self.assertEqual(self.get(FID_A).status_code, 200)
        self.src.write_text(HEAD + ROWS[0].replace("98.5", "97.0") + ROWS[1], encoding="utf-8", newline="\n")
        r = self.get(FID_A)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["code"], "SOURCE_CHANGED")
        self.assertNotIn("97.0", r.text)

    def test_a_fact_without_a_file_row_says_so_and_an_unknown_fact_is_404(self):
        j = self.get("NOSRC").json()
        self.assertEqual(j["kind"], "none")
        self.assertEqual(self.get("no-such-fact").status_code, 404)

    def test_every_value_is_a_string_or_null(self):
        def ok(o):
            if isinstance(o, dict):
                return all(ok(v) for v in o.values())
            if isinstance(o, list):
                return all(ok(v) for v in o)
            return o is None or isinstance(o, str)
        for fid in (FID_A, FID_D, "PDFB", "NOSRC"):
            self.assertTrue(ok(self.get(fid).json()), fid)


class PdfSource(EvidenceBase):
    def test_a_pdf_fact_gives_file_id_and_page_and_no_invented_box(self):
        j = self.get("PDFF").json()
        self.assertEqual((j["kind"], j["file_id"], j["page"], j["box"]), ("pdf", "TESTPDF", "1", None))

    def test_a_stored_box_is_returned_and_a_bad_one_is_ignored(self):
        self.assertEqual(self.get("PDFB").json()["box"], {"x0": "10", "y0": "20", "x1": "30.5", "y1": "40"})
        for bad in ("1,2,3", "a,b,c,d", "", "1,2,3,nan"):
            self.assertIsNone(evidence.parse_box(bad), bad)

    def test_the_pdf_is_served_by_id_and_a_changed_pdf_is_source_changed(self):
        r = self.client.get("/evidence-file/TESTPDF")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "application/pdf"))
        self.assertEqual(r.content, self.pdf.read_bytes())
        self.pdf.write_bytes(self.pdf.read_bytes() + b"% edited\n")
        for r in (self.client.get("/evidence-file/TESTPDF"), self.get("PDFF")):
            self.assertEqual(r.status_code, 409)
            self.assertEqual(r.json()["detail"]["code"], "SOURCE_CHANGED")

    def test_an_id_not_on_the_list_is_404(self):
        self.assertEqual(self.client.get("/evidence-file/OTHER").status_code, 404)


class NoPathsFromTheClient(EvidenceBase):
    def test_a_path_in_the_request_is_400(self):
        secret = str(self.src).replace("\\", "/")
        for url in (f"/evidence/{FID_A}?path={secret}", f"/evidence/{FID_A}?file=..", f"/evidence/{FID_A}?run_id={self.run_id}&csv_path=x",
                    f"/evidence/{FID_A}?run_id=..%5C..%5Cx", "/evidence-file/..%5Cwin.ini", "/evidence-file/C:", "/evidence-file/a.pdf", "/evidence-file/TEST%20PDF"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 400, url)
            self.assertNotIn(secret, r.text)

    def test_nothing_outside_the_allowlist_is_ever_opened(self):
        outside = self.tmp / "secret.pdf"
        outside.write_bytes(tiny_pdf())
        self.write_snapshot(PDFF={"doc_id": str(outside), "locator": "typed=page=1"})
        self.assertEqual(self.get("PDFF").json()["kind"], "none")
        self.write_snapshot(**{FID_A: {"doc_id": "..\\..\\stab.csv"}})
        self.assertEqual(self.get(FID_A).json()["kind"], "none")


class EveryChipOpens(unittest.TestCase):
    def latest_run(self):
        runs = [p for p in (REPO / "evidence").glob("T-*/*/draft/render_*") if (p / "M23.html").is_file() and (p.parent / "graph_snapshot.json").is_file()]
        key = lambda p: [int(x) for x in re.findall(r"\d+", p.parts[-4])] + [int(x) for x in re.findall(r"\d+", p.parts[-3])]
        return max(runs, key=key)

    def test_every_chip_of_the_latest_real_run_opens_its_source(self):
        render = self.latest_run()
        ids = sorted({p[1] for b in section_doc.read_blocks(render / "M23.html") for p in b["pieces"] if p[0] == "chip" and p[1]})
        self.assertGreater(len(ids), 10, "the real run should have many chips")
        run_id = json.loads((render.parent.parent / "demo_result.json").read_text(encoding="utf-8"))["ledger_run_id"]
        client = TestClient(create_app(Settings()))            # the real ledger table and the real files: the run's own saved facts are used
        failures = []
        for fid in ids:
            try:
                check_opens_source(self, client, fid, run_id)
            except AssertionError as e:
                failures.append(f"{fid}: {str(e)[:160]}")
        print(f"\nevery chip opens its source {len(ids) - len(failures)}/{len(ids)} (run folder {render.relative_to(REPO).parts[1]})")
        print(f"highlight checks {len(ids) - len(failures)}/{len(ids)} PASS, {sum('a highlight must carry' in f for f in failures)} null")
        self.assertEqual(failures, [], f"{len(failures)} chip(s) did not open a source")

    def test_an_untraced_chip_has_no_source_to_ask_for(self):
        client = TestClient(create_app(Settings()))
        self.assertEqual(client.get("/evidence/").status_code, 404)


if __name__ == "__main__":
    unittest.main()
