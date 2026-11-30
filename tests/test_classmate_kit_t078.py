"""Tests for the T-078 wording fix: the clean T-077 document gives no wording finding, the real classmate edits (saved in evidence/checkpoint_a) still do."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from ectd_engine.review import shapes as S
from ectd_engine.summary import crosscheck as X
from tools import classmate_kit as K

ROOT = Path(__file__).resolve().parents[1]
EVID = ROOT / "evidence" / "checkpoint_a" / "classmate"
KIT = EVID / "kit1"
CLEAN_DOCX = ROOT / "evidence" / "T-077" / "run1" / "draft" / "render_4" / "M23.docx"
CLEAN_HTML = ROOT / "evidence" / "T-077" / "run1" / "draft" / "render_4" / "M23.html"


class WordingOnTheCleanDocument(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.task, cls.rows, _ = K._trusted(KIT / "trusted")

    def test_clean_t077_document_gives_zero_wording_findings_in_both_formats(self):
        self.assertEqual(K.wording_checks("docx", X.read_docx(CLEAN_DOCX), self.task, self.rows), [])
        self.assertEqual(K.wording_checks("html", X.read_html(CLEAN_HTML)[0], self.task, self.rows), [])

    def test_kit_document_is_the_clean_t077_document(self):
        self.assertEqual((KIT / "for_classmate" / "M23.docx").read_bytes(), CLEAN_DOCX.read_bytes())

    def test_clean_document_gives_no_finding_at_all(self):
        res = K.run_checks(KIT / "for_classmate", KIT / "trusted")
        self.assertEqual(res["findings"], [])


class TheFixDidNotLoosenTheCheck(unittest.TestCase):
    """Planted errors: only the exact labelled study sentence was added. Everything near it is still refused."""

    names = {"test": [], "kind": ["NLT", "NMT"], "attr": [], "cond": []}
    ok = "In illustrative demonstration data, stability was demonstrated for 36 months at long-term conditions and 6 months at accelerated conditions."

    def test_the_exact_current_sentence_is_allowed(self):
        c = K.classify_sentence(self.ok, self.names)
        self.assertIsNotNone(c)
        self.assertEqual(c[0], "study")

    def test_without_the_label_in_lower_case_it_is_refused(self):
        self.assertIsNone(K.classify_sentence(self.ok[len(S.M23_LABEL):], self.names))

    def test_a_capital_after_the_label_is_refused(self):
        self.assertIsNone(K.classify_sentence(S.M23_LABEL + "Stability was demonstrated for 36 months at long-term conditions and 6 months at accelerated conditions.", self.names))

    def test_a_changed_label_is_refused(self):
        self.assertIsNone(K.classify_sentence(self.ok.replace("demonstration ", ""), self.names))

    def test_a_claim_word_swapped_in_is_refused(self):
        self.assertIsNone(K.classify_sentence(self.ok.replace("was demonstrated", "was proven"), self.names))

    def test_another_kind_of_sentence_behind_the_label_is_refused(self):
        self.assertIsNone(K.classify_sentence(S.M23_LABEL + "the proposed shelf life is 36 months when stored at 20°C to 25°C.", self.names))

    def test_an_unlabelled_plain_sentence_still_works_as_before(self):
        plain = "Stability was demonstrated for 36 months at long-term conditions and 6 months at accelerated conditions."
        self.assertEqual(K.classify_sentence(plain, self.names), S.m23d_classify(plain, self.names))


class TheRealClassmateEdits(unittest.TestCase):
    """The edits a person really made (saved in evidence/checkpoint_a/classmate) against the clean T-077 kit."""

    @classmethod
    def setUpClass(cls):
        cls.task, cls.rows, _ = K._trusted(KIT / "trusted")

    def run_with(self, name):
        tmp = Path(tempfile.mkdtemp(prefix="t078_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        shutil.copytree(KIT / "for_classmate", tmp / "for")
        shutil.copyfile(EVID / name, tmp / "for" / "M23.docx")
        return K.run_checks(tmp / "for", KIT / "trusted")["findings"]

    def test_edit10_sentence_deleted_is_found_by_name(self):
        wording = [f["text"] for f in self.run_with("Edit10.docx") if f["check"] == "wording"]
        self.assertIn("an expected sentence is missing or empty: claim|long-term|Degradation product", wording)

    def test_edit02_36_to_1_months_gives_a_number_finding(self):
        found = self.run_with("Edit02.docx")
        number = [f for f in found if f["check"] in ("crosscheck", "wording") and f["file"] in ("docx", "doc")]
        self.assertTrue(number, found)
        self.assertTrue(any("study_duration_demonstrated" in f["text"] or "number 1 " in f["text"] for f in number), [f["text"] for f in number])

    def test_every_saved_edit_gives_at_least_one_content_finding(self):
        for i in range(1, 11):
            found = self.run_with(f"Edit{i:02d}.docx")
            content = [f for f in found if f["check"] != K.FINGERPRINT]
            self.assertTrue(content, f"Edit{i:02d}: only the fingerprint changed")


class SavedResultFiles(unittest.TestCase):
    def test_original_result_says_zero_rejected(self):
        self.assertIn("rejected: 0", (EVID / "original_result.txt").read_text(encoding="utf-8", errors="replace"))

    def test_all_ten_result_files_say_rejected(self):
        for i in range(1, 11):
            text = (EVID / f"Edit{i:02d}_result.txt").read_text(encoding="utf-8", errors="replace")      # saved by PowerShell, not UTF-8
            self.assertIn("RESULT: REJECTED", text, f"Edit{i:02d}")


if __name__ == "__main__":
    unittest.main()
