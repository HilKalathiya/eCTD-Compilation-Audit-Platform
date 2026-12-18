"""Tests for T-106: /sign is refused with a named reason while any check fails, and a good sign writes a signed export package that `verify --export` can prove later."""
import contextlib
import hashlib
import io
import json
import os
import stat

from ectd_engine.ledger import core
from ectd_engine.ledger import export as X
from ectd_engine.ledger import run as R
from ectd_engine.ledger.__main__ import main as ledger_main
from tests.test_api import ApiBase, sha

FID = "M23-P8|25C/60%RH|assay|36"
HEAD = "condition,month,attribute,value,unit,limit,source\n"
ROW = "25C/60%RH,36,assay,98.5,%,,FDA ChemR 215341 p.5\n"
CLEAN = '<html><body><h1>Assay</h1><p>The assay was <span class="n" data-src="{fid}">98.5</span> % of label claim.</p></body></html>'
CROSS_OK = [("html", "98.5", FID, "MATCH")]


def page(body, shown="98.5"):
    return f'<html><body><h1>Assay</h1>{body.format(chip=f"""<span class="n" data-src="{FID}">{shown}</span>""")}</body></html>'


class SignBase(ApiBase):
    """A second, richer run ("bad" or "clean": one chip with a real source CSV row) next to the base run; helpers to sign it and to read what the API said."""

    def setUp(self):
        super().setUp()
        self.src = self.tmp / "stab.csv"
        self.settings.csv_path = self.src
        self.facts, self.current = None, None
        self.settings.current_facts = lambda: self.current if self.current is not None else self.facts
        self.rebuild()

    def rebuild(self):
        from fastapi.testclient import TestClient
        from ectd_engine.api.app import create_app
        self.client = TestClient(create_app(self.settings))

    def fact(self, **over):
        version = "sha256:" + hashlib.sha256(self.src.read_bytes()).hexdigest()[:12]
        row = {"fact_id": FID, "value_text": "98.5", "unit": "%", "doc_id": "finerenone_stability.csv", "doc_version": version, "locator": "row=2", "page": "5",
               "kind": "demo", "attribute": "assay", "condition": "25C/60%RH", "test": "assay", "family": "stability"}
        row.update(over)
        return {FID: row}

    def make_run(self, html=None, csv_text=HEAD + ROW, cross=CROSS_OK, status="COMPLETED", name="run2", fact_over=None, docx=b"docx bytes signoff"):
        """A finished run in <tmp>/<name>/draft/ with the chip FID. Everything that is hashed is written BEFORE the RENDER event."""
        self.src.write_text(csv_text, encoding="utf-8", newline="\n")
        base = self.tmp / name / "draft"
        render = base / "render_1"
        render.mkdir(parents=True)
        self.facts = self.fact(**(fact_over or {}))
        snap = base / "graph_snapshot.json"
        snap.write_text(json.dumps(self.facts), encoding="utf-8")
        html_path, docx_path = render / "M23.html", render / "M23.docx"
        html_path.write_text(CLEAN.format(fid=FID) if html is None else html, encoding="utf-8", newline="\n")
        docx_path.write_bytes(docx)
        (render / "crosscheck.csv").write_text("format,number,fact_id,verdict\n" + "".join(",".join(r) + "\n" for r in cross), encoding="utf-8", newline="\n")
        (base / "attempts.jsonl").write_text('{"unit_id": "u1", "draft": 1, "passed": true, "gates": [], "text": "t", "messages": []}\n', encoding="utf-8")
        attempts = [{"unit_id": "u1", "draft": 1, "text": "d", "passed": True, "gates": [], "messages": []}]
        led = R.RunLedger(self.conn, self.key, None, self.table, self.anchors, base=self.tmp)
        led.run_start(self.tmp / "in.csv", "mock", "mock")
        led.facts_loaded({FID: {"value_text": "98.5"}})
        led.graph_written(snap, 1, 1)
        led.writer_calls(attempts, "mock")
        led.validator(attempts, True)
        led.render(html_path, docx_path)
        led.crosscheck(True, {"traced": 1, "traced_total": 1})
        led.end(status)
        self.docx_of = {**getattr(self, "docx_of", {}), led.run_id: docx_path}
        self.render_of = {**getattr(self, "render_of", {}), led.run_id: render}
        return led.run_id

    def sign_run(self, rid, **kw):
        return self.sign(run_id=rid, record=sha(self.docx_of[rid].read_bytes()), **kw)

    def codes(self, rid):
        """The reasons /sign gives (409) as a sorted list of codes."""
        r = self.sign_run(rid)
        self.assertEqual(r.status_code, 409, r.text)
        detail = r.json()["detail"]
        self.assertEqual(detail["code"], "SIGN_BLOCKED")
        got = sorted(x["code"] for x in detail["reasons"])
        self.assertTrue(all(x["message"] for x in detail["reasons"]))
        return got

    def blockers_of(self, rid):
        r = self.client.get(f"/sign-blockers/{rid}")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def rows_of(self, kind, rid=None):
        out = [r for r in core.fetch_rows(self.conn, self.table) if r[3] == kind]
        return [r for r in out if rid is None or json.loads(r[4]).get("run_id") == rid]

    def cover(self, rid, result="PASS"):
        """A finished review of the run (what the review page writes)."""
        core.append(self.conn, self.key, "reviewer", "REVIEW_CHALLENGE_RESULT", {"run_id": rid, "result": result, "assignment": "a-" + rid + result, "session_id": "s",
                                                                              "caught": 0, "total": 0, "wrong": 0, "normal": 0, "misses": 0}, self.table)

    def assert_refused(self, rid, expected, logged=True):
        """Refused with exactly these reasons, nothing signed, nothing exported, the same list from GET /sign-blockers, and a SIGN_BLOCKED row (unless the run itself does not verify)."""
        before = len(self.rows_of("SIGN_BLOCKED", rid))
        self.assertEqual(self.codes(rid), sorted(expected))
        self.assertEqual(self.rows_of("SIGNATURE", rid), [])
        self.assertEqual(self.rows_of("EXPORT", rid), [])
        self.assertFalse((self.tmp / "export" / rid).exists())
        got = self.blockers_of(rid)
        self.assertFalse(got["can_sign"])
        self.assertEqual(sorted(b["code"] for b in got["blockers"]), sorted(expected))
        rows = self.rows_of("SIGN_BLOCKED", rid)
        if logged:
            self.assertEqual(len(rows), before + 1)
            body = json.loads(rows[-1][4])
            self.assertEqual(sorted(body["reasons"]), sorted(expected))
            self.assertEqual(body["user_id"], "alice")
            self.assertNotIn(self.PW_ALICE, rows[-1][4])
        else:
            self.assertEqual(rows, [])

    def cli(self, folder):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ledger_main(["--table", self.table, "--anchors", str(self.anchors), "--key-file", str(self.key_file), "verify", "--export", str(folder)])
        return code, out.getvalue()

    def signed_export(self, **kw):
        rid = self.make_run(**kw)
        r = self.sign_run(rid)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["export"]["created"], r.text)
        return rid, self.tmp / "export" / rid


class Allowed(SignBase):
    def test_a_clean_run_has_no_blockers_and_signs(self):
        rid = self.make_run()
        got = self.blockers_of(rid)
        self.assertEqual((got["can_sign"], got["blockers"]), (True, []))
        self.assertEqual(got["record_sha256"], sha(self.docx_of[rid].read_bytes()))
        r = self.sign_run(rid)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(self.rows_of("SIGNATURE", rid)), 1)
        self.assertEqual(self.rows_of("SIGN_BLOCKED", rid), [])
        self.assertNotIn(self.PW_ALICE, r.text)

    def test_the_export_holds_the_docx_and_a_manifest_that_names_everything(self):
        rid, folder = self.signed_export()
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["M23.docx", "manifest.json"])
        data = self.docx_of[rid].read_bytes()
        self.assertEqual((folder / "M23.docx").read_bytes(), data)
        m = json.loads((folder / "manifest.json").read_text(encoding="ascii"))
        sig = self.rows_of("SIGNATURE", rid)[0]
        self.assertEqual((m["run_id"], m["signer_id"], m["meaning"], m["record_sha256"]), (rid, "alice", "approve", sha(data)))
        self.assertEqual(m["files"], {"M23.docx": sha(data)})
        self.assertEqual(m["signed_at_utc"], json.loads(sig[4])["signed_at_utc"])
        self.assertRegex(m["signed_at_utc"], r"\+00:00$")                                    # UTC
        self.assertEqual(m["ledger"], {"signature_seq": sig[0], "signature_entry_hash": sig[6]})
        ex = self.rows_of("EXPORT", rid)
        self.assertEqual(len(ex), 1)
        body = json.loads(ex[0][4])
        self.assertEqual(body["manifest_sha256"], sha((folder / "manifest.json").read_bytes()))
        self.assertEqual((body["signature_seq"], body["export_path"]), (sig[0], f"export/{rid}"))
        self.assertNotIn(self.PW_ALICE, (folder / "manifest.json").read_text(encoding="ascii"))

    def test_the_run_still_verifies_after_a_refusal_a_signature_and_an_export(self):
        rid = self.make_run(fact_over={"extrapolated": "yes"})                               # a review is needed: refused, then covered, then signed
        self.assertEqual(self.codes(rid), ["REVIEW_OPEN"])
        self.assertTrue(R.verify_run(self.conn, self.key, rid, self.table, self.anchors, base=self.tmp).ok)
        self.cover(rid)
        self.assertEqual(self.sign_run(rid).status_code, 200)
        res = R.verify_run(self.conn, self.key, rid, self.table, self.anchors, base=self.tmp)
        self.assertTrue(res.ok, res.message)
        self.assertTrue(core.verify(self.conn, self.key, self.table, self.anchors).ok)

    def test_verify_export_passes_on_a_fresh_export(self):
        _rid, folder = self.signed_export()
        code, text = self.cli(folder)
        self.assertEqual(code, 0, text)
        self.assertIn("OK", text)

    def test_an_existing_export_folder_is_never_overwritten(self):
        rid = self.make_run()
        folder = self.tmp / "export" / rid
        folder.mkdir(parents=True)
        (folder / "mine.txt").write_text("keep me", encoding="utf-8")
        r = self.sign_run(rid)
        self.assertEqual(r.status_code, 200, r.text)                                         # the signature stands; the export is not made
        self.assertFalse(r.json()["export"]["created"])
        self.assertIn("EXPORT_EXISTS", r.json()["export"]["reason"])
        self.assertEqual([p.name for p in folder.iterdir()], ["mine.txt"])
        self.assertEqual((folder / "mine.txt").read_text(encoding="utf-8"), "keep me")
        self.assertEqual(len(self.rows_of("SIGNATURE", rid)), 1)
        self.assertEqual(self.rows_of("EXPORT", rid), [])

    def test_a_second_signature_leaves_the_first_export_untouched(self):
        rid, folder = self.signed_export()
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        r = self.sign_run(rid, meaning="review", user="bob", password=self.PW_BOB)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["export"]["created"])
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
        self.assertEqual(len(self.rows_of("SIGNATURE", rid)), 2)
        self.assertEqual(len(self.rows_of("EXPORT", rid)), 1)
        self.assertEqual(self.cli(folder)[0], 0)

    def test_a_review_that_passed_covers_the_queue(self):
        rid = self.make_run(fact_over={"extrapolated": "yes"})
        self.assertEqual(self.codes(rid), ["REVIEW_OPEN"])
        self.cover(rid, "FAIL")                                                              # a FAIL never covers a run
        self.assertEqual(self.codes(rid), ["REVIEW_OPEN"])
        self.cover(rid, "PASS")
        self.assertEqual(self.blockers_of(rid)["blockers"], [])
        self.assertEqual(self.sign_run(rid).status_code, 200)


class Blocked(SignBase):
    """One planted case per reason. Each has the same run as the clean one with ONE thing changed, so the reason list is exactly that thing."""

    def test_verify_run_fails(self):
        rid = self.make_run(status="FAILED")
        self.assert_refused(rid, ["RUN_VERIFY_FAILED"], logged=False)                        # a run that does not verify gets no new ledger row (T-088)
        self.assertIn("RUN_INCOMPLETE", self.sign_run(rid).text)

    def test_the_graph_snapshot_changed_after_the_run(self):
        rid = self.make_run()
        snap = self.tmp / "run2" / "draft" / "graph_snapshot.json"
        snap.write_text(snap.read_text(encoding="utf-8") + " ", encoding="utf-8")
        got = self.codes(rid)
        self.assertIn("RUN_VERIFY_FAILED", got)
        self.assertIn(R.GRAPH_MISMATCH, self.sign_run(rid).text)
        self.assertEqual(self.rows_of("SIGNATURE", rid), [])

    def test_the_docx_on_disk_differs(self):
        rid = self.make_run()
        recorded = sha(self.docx_of[rid].read_bytes())
        self.docx_of[rid].write_bytes(b"docx bytes signoff, edited")
        r = self.sign(run_id=rid, record=recorded)                                           # the client sends the hash the ledger holds
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(sorted(x["code"] for x in r.json()["detail"]["reasons"]), ["DOCX_CHANGED", "RUN_VERIFY_FAILED"])   # verify --run sees the same file change
        self.assertIn("docx on disk", r.text)
        self.assertEqual(self.rows_of("SIGNATURE", rid), [])
        self.assertFalse((self.tmp / "export" / rid).exists())

    def test_a_chip_is_mismatch(self):
        rid = self.make_run(html=page("<p>The assay was {chip} % of label claim.</p>", shown="98.4"), cross=[("html", "98.4", FID, "FAIL")])
        self.cover(rid)                                                                      # so only the chip reason is left
        self.assert_refused(rid, ["CHIP_MISMATCH"])

    def test_a_chip_is_untraced(self):
        rid = self.make_run(html=page("<p>The assay was {chip} % and 12.5 percent of label claim.</p>"))
        self.cover(rid)
        self.assert_refused(rid, ["CHIP_UNTRACED"])

    def test_a_chip_is_stale(self):
        rid = self.make_run()
        self.current = self.fact(value_text="98.6")                                           # the fact store of NOW holds another value
        self.cover(rid)
        self.assert_refused(rid, ["CHIP_STALE"])

    def test_a_chip_is_human_review(self):
        rid = self.make_run(html=page("<p>HUMAN REVIEW REQUIRED: the assay was {chip} % of label claim.</p>"))
        self.cover(rid)
        self.assert_refused(rid, ["CHIP_HUMAN_REVIEW"])

    def test_a_chip_of_the_newest_draft_is_draft_unchecked(self):
        rid = self.make_run()
        self.save_draft(rid)
        (self.render_of[rid] / "crosscheck.csv").write_text("format,number,fact_id,verdict\n", encoding="utf-8", newline="\n")      # the cross-check no longer traces the fact
        self.cover(rid)
        self.assert_refused(rid, ["DRAFT_NEWER_THAN_DOCX", "CHIP_DRAFT_UNCHECKED", "CHIP_MISMATCH"])

    def test_the_highlight_check_fails(self):
        rid = self.make_run(csv_text=HEAD + "25C/60%RH,36,assay,98.7,%,,FDA ChemR 215341 p.5\n")      # the cell says 98.7, the fact says 98.5
        self.cover(rid)                                                                      # the failed check also puts the chip in the queue; a review covers that, not this
        self.assert_refused(rid, ["HIGHLIGHT_CHECK_FAILED"])

    def test_the_source_file_changed_after_the_run(self):
        rid = self.make_run()
        self.assertEqual(self.blockers_of(rid)["blockers"], [])                              # the same run was clean a moment ago
        self.src.write_text(HEAD + ROW.replace("98.5", "98.7"), encoding="utf-8", newline="\n")
        self.cover(rid)
        self.assert_refused(rid, ["HIGHLIGHT_CHECK_FAILED"])

    def test_the_review_queue_is_not_empty_and_not_covered(self):
        rid = self.make_run(fact_over={"extrapolated": "yes"})                               # the chip is VERIFIED and its highlight passes; only a review is missing
        self.assert_refused(rid, ["REVIEW_OPEN"])

    def test_the_run_is_retired(self):
        rid = self.make_run()
        core.append(self.conn, self.key, "admin", "REVIEW_RETIRED", {"run_id": rid}, self.table)
        self.assert_refused(rid, ["RUN_RETIRED"])

    def save_draft(self, rid):
        """Save the run's own text as a new draft (what the Save button does)."""
        doc = self.client.get(f"/sections/{rid}/doc").json()
        blocks = [{"id": b["id"], "type": b["type"], "parts": [{"t": "text", "text": c["text"]} if c["type"] == "text" else {"t": "chip", "fact_id": c["fact_id"]} for c in b["content"]]} for b in doc["blocks"]]
        r = self.client.post(f"/sections/{rid}/draft-text", json={"blocks": blocks, "dry_run": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["saved_folder"])

    def test_a_draft_is_newer_than_the_docx(self):
        rid = self.make_run()
        self.assertEqual(self.blockers_of(rid)["blockers"], [])
        self.save_draft(rid)
        self.assert_refused(rid, ["DRAFT_NEWER_THAN_DOCX"])

    def draft_folder(self, rid):
        rows = self.rows_of("DRAFT_SAVED", rid)
        return self.tmp / json.loads(rows[-1][4])["draft_path"]

    def test_t107_a_saved_draft_is_a_ledger_row_with_its_sha256_and_a_dry_run_is_not(self):
        rid = self.make_run()
        doc = self.client.get(f"/sections/{rid}/doc").json()
        blocks = [{"id": b["id"], "type": b["type"], "parts": [{"t": "text", "text": c["text"]} if c["type"] == "text" else {"t": "chip", "fact_id": c["fact_id"]} for c in b["content"]]} for b in doc["blocks"]]
        self.assertEqual(self.client.post(f"/sections/{rid}/draft-text", json={"blocks": blocks, "dry_run": True}).status_code, 200)
        self.assertEqual(self.rows_of("DRAFT_SAVED", rid), [])
        self.save_draft(rid)
        rows = self.rows_of("DRAFT_SAVED", rid)
        self.assertEqual(len(rows), 1)
        body = json.loads(rows[0][4])
        folder = self.tmp / body["draft_path"]
        self.assertEqual(body["draft_sha256"], hashlib.sha256((folder / "draft_text.txt").read_bytes()).hexdigest())
        self.assertEqual(body["blocks_sha256"], hashlib.sha256((folder / "draft_text.json").read_bytes()).hexdigest())
        self.assertEqual(self.rows_of("SIGNATURE", rid), [])
        self.assertTrue(core.verify(self.conn, self.key, self.table, self.anchors).ok)       # the chain stays clean with the new row in it

    def test_t107_a_draft_restored_with_an_old_modified_time_is_still_caught(self):
        rid = self.make_run()
        self.save_draft(rid)
        folder = self.draft_folder(rid)
        for p in (folder / "draft_text.json", folder / "draft_text.txt", folder):
            os.utime(p, (946684800, 946684800))                                              # 2000-01-01: far older than the render
        self.assert_refused(rid, ["DRAFT_NEWER_THAN_DOCX"])

    def test_t107_a_draft_folder_with_no_ledger_row_blocks(self):
        rid = self.make_run()
        loose = self.tmp / "drafts" / rid / "edit_7"
        loose.mkdir(parents=True)
        (loose / "draft_text.json").write_text("{}", encoding="utf-8")
        self.assert_refused(rid, ["DRAFT_NOT_IN_LEDGER"])
        loose.joinpath("draft_text.json").unlink()
        loose.rmdir()
        self.assertTrue(self.blockers_of(rid)["can_sign"])                                    # the same run is clean again when the loose folder is gone

    def test_t107_a_draft_file_changed_after_its_row_is_not_trusted(self):
        rid = self.make_run()
        self.save_draft(rid)
        p = self.draft_folder(rid) / "draft_text.json"
        p.write_text(p.read_text(encoding="utf-8") + " ", encoding="utf-8", newline="\n")
        self.cover(rid)
        self.assert_refused(rid, ["DRAFT_NEWER_THAN_DOCX", "CHECKS_UNREADABLE"])

    def test_t107_a_refusal_for_a_run_that_does_not_verify_writes_no_row_but_is_logged(self):
        rid = self.make_run(status="FAILED")
        with self.assertLogs("ectd_engine.api", level="WARNING") as cm:
            r = self.sign_run(rid)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.rows_of("SIGN_BLOCKED", rid), [])
        text = "\n".join(cm.output)
        self.assertIn("NO ledger row", text)
        self.assertIn("RUN_VERIFY_FAILED", text)
        self.assertIn(rid, text)
        self.assertNotIn(self.PW_ALICE, text)

    def test_two_problems_are_both_listed(self):
        rid = self.make_run(html=page("<p>The assay was {chip} % and 12.5 percent of label claim.</p>", shown="98.4"), cross=[("html", "98.4", FID, "FAIL")])
        self.cover(rid)
        self.assert_refused(rid, ["CHIP_MISMATCH", "CHIP_UNTRACED"])

    def test_a_run_with_no_such_events_is_a_404_and_a_bad_id_a_400(self):
        self.assertEqual(self.client.get("/sign-blockers/run-nope").status_code, 404)
        self.assertEqual(self.client.get("/sign-blockers/bad%20id").status_code, 400)
        self.assertEqual(self.sign(run_id="../x").status_code, 400)

    def test_the_gate_can_fail_and_pass_on_the_same_files(self):
        """The independence check: the very same run is blocked with a check turned red and clean when it is turned back."""
        rid = self.make_run()
        self.assertTrue(self.blockers_of(rid)["can_sign"])
        self.current = self.fact(value_text="98.6")
        self.assertFalse(self.blockers_of(rid)["can_sign"])
        self.current = None
        self.assertTrue(self.blockers_of(rid)["can_sign"])


class ServerDecides(SignBase):
    def test_a_client_that_says_all_clear_is_ignored(self):
        rid = self.make_run(html=page("<p>The assay was {chip} % of label claim.</p>", shown="98.4"), cross=[("html", "98.4", FID, "FAIL")])
        self.cover(rid)
        body = {"run_id": rid, "record_sha256": sha(self.docx_of[rid].read_bytes()), "meaning": "approve", "user_id": "alice", "password": self.PW_ALICE,
                "blockers": [], "can_sign": True, "all_clear": True, "reasons": [], "force": True, "skip_checks": True}
        r = self.client.post("/sign", json=body)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual([x["code"] for x in r.json()["detail"]["reasons"]], ["CHIP_MISMATCH"])
        self.assertEqual(self.rows_of("SIGNATURE", rid), [])
        self.assertFalse((self.tmp / "export" / rid).exists())

    def test_a_query_that_says_can_sign_is_ignored_by_the_blocker_route(self):
        rid = self.make_run(status="FAILED")
        r = self.client.get(f"/sign-blockers/{rid}?can_sign=true&blockers=")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["can_sign"])

    def test_only_one_new_get_route_and_no_new_post_route(self):
        from ectd_engine.api.app import create_app
        paths = {(m, r.path) for r in create_app(self.settings).routes for m in getattr(r, "methods", set())}
        self.assertIn(("GET", "/sign-blockers/{run_id}"), paths)
        self.assertEqual(len([p for p in paths if p[0] == "POST" and "sign" in p[1]]), 1)

    def test_a_wrong_password_is_still_refused_before_any_check(self):
        rid = self.make_run(status="FAILED")
        r = self.sign_run(rid, password="wrong-" + "x" * 8)
        self.assertEqual(r.status_code, 401, r.text)
        self.assertEqual(self.rows_of("SIGN_BLOCKED", rid), [])


class VerifyExport(SignBase):
    def test_one_changed_byte_in_the_docx(self):
        _rid, folder = self.signed_export()
        data = bytearray((folder / "M23.docx").read_bytes())
        data[-1] ^= 1
        (folder / "M23.docx").write_bytes(bytes(data))
        code, text = self.cli(folder)
        self.assertEqual(code, 1, text)
        self.assertIn(X.FILE_CHANGED, text)

    def test_the_manifest_is_edited(self):
        _rid, folder = self.signed_export()
        p = folder / "manifest.json"
        text = p.read_text(encoding="ascii")
        self.assertIn('"signer_id": "alice"', text)
        p.write_text(text.replace('"signer_id": "alice"', '"signer_id": "bob"'), encoding="ascii", newline="\n")
        code, out = self.cli(folder)
        self.assertEqual(code, 1, out)
        self.assertIn(X.MANIFEST_CHANGED, out)

    def test_the_docx_is_replaced_and_the_manifest_rewritten_to_match(self):
        _rid, folder = self.signed_export()
        fake = b"another docx"
        (folder / "M23.docx").write_bytes(fake)
        m = json.loads((folder / "manifest.json").read_text(encoding="ascii"))
        m["files"]["M23.docx"] = sha(fake)
        (folder / "manifest.json").write_bytes(X.manifest_bytes(m))
        code, out = self.cli(folder)
        self.assertEqual(code, 1, out)
        self.assertIn(X.MANIFEST_CHANGED, out)                                               # the ledger row names the sha256 of the ORIGINAL manifest

    def test_the_ledger_row_is_missing(self):
        rid, folder = self.signed_export()
        self.dba("DELETE FROM {} WHERE event_type = 'EXPORT'")                               # the append-only trigger is switched off by the test only
        code, out = self.cli(folder)
        self.assertEqual(code, 1, out)
        self.assertRegex(out, "ANCHOR_ROW_MISSING|EXPORT_ROW_MISSING")                       # the anchor of that row still pins it

    def test_the_ledger_row_and_its_anchor_are_both_gone(self):
        rid, folder = self.signed_export()
        seq = self.rows_of("EXPORT", rid)[0][0]
        self.dba("DELETE FROM {} WHERE event_type = 'EXPORT'")
        anchor = self.anchors / f"{seq}.json"
        os.chmod(anchor, stat.S_IREAD | stat.S_IWRITE)
        anchor.unlink()
        code, out = self.cli(folder)
        self.assertEqual(code, 1, out)
        self.assertIn(X.ROW_MISSING, out)

    def test_a_manifest_for_a_run_that_was_never_exported(self):
        _rid, folder = self.signed_export()
        m = json.loads((folder / "manifest.json").read_text(encoding="ascii"))
        m["run_id"] = "run-never-exported"
        (folder / "manifest.json").write_bytes(X.manifest_bytes(m))
        code, out = self.cli(folder)
        self.assertEqual(code, 1, out)
        self.assertIn(X.ROW_MISSING, out)

    def test_an_extra_file_a_missing_file_and_a_missing_or_broken_manifest(self):
        _rid, folder = self.signed_export()
        (folder / "note.txt").write_text("added", encoding="utf-8")
        self.assertIn(X.EXTRA_FILE, self.cli(folder)[1])
        (folder / "note.txt").unlink()
        self.assertEqual(self.cli(folder)[0], 0)
        keep = (folder / "M23.docx").read_bytes()
        (folder / "M23.docx").unlink()
        self.assertIn(X.FILE_MISSING, self.cli(folder)[1])
        (folder / "M23.docx").write_bytes(keep)
        good = (folder / "manifest.json").read_bytes()
        (folder / "manifest.json").write_text("{not json", encoding="ascii")
        self.assertIn(X.MANIFEST_BAD, self.cli(folder)[1])
        (folder / "manifest.json").unlink()
        self.assertIn(X.NO_MANIFEST, self.cli(folder)[1])
        (folder / "manifest.json").write_bytes(good)
        self.assertEqual(self.cli(folder)[0], 0)                                             # put back exactly: clean again (the check can pass as well as fail)

    def direct_export(self, rid, folder_run=None, row_path=None, row_sig=0):
        """An export built by hand from clean ledger rows (two real SIGNATURE rows, then one EXPORT row), so only the thing a test bends is wrong; the chain stays valid."""
        docx = self.docx_of[rid].read_bytes()
        led = R.RunLedger(self.conn, self.key, run_id=rid, table=self.table, anchors_dir=self.anchors, base=self.tmp)
        sigs = [led.signature("alice", "Alice", "approve", sha(docx)), led.signature("alice", "Alice", "approve", sha(docx))]
        manifest = X.build_manifest(rid, sigs[0], {"M23.docx": docx})
        folder, msha = X.write_export(self.tmp / "direct", folder_run or rid, {"M23.docx": docx}, manifest)
        led.export("alice", row_path or f"export/{rid}", msha, sigs[row_sig])
        return folder

    def test_t107_a_clean_hand_built_export_passes(self):
        rid = self.make_run()
        code, out = self.cli(self.direct_export(rid))
        self.assertEqual(code, 0, out)

    def test_t107_a_package_filed_under_another_runs_folder_name(self):
        rid = self.make_run()
        folder = self.direct_export(rid, folder_run="run-other")
        code, out = self.cli(folder)
        self.assertEqual(code, 1, out)
        self.assertIn(X.RUN_MISMATCH, out)

    def test_t107_a_real_export_copied_under_another_name(self):
        import shutil
        _rid, folder = self.signed_export()
        copy = folder.parent / "run-someone-else"
        shutil.copytree(folder, copy)
        self.assertEqual(self.cli(folder)[0], 0)
        code, out = self.cli(copy)
        self.assertEqual(code, 1, out)
        self.assertIn(X.RUN_MISMATCH, out)

    def test_t107_the_export_row_names_another_folder(self):
        rid = self.make_run()
        code, out = self.cli(self.direct_export(rid, row_path="export/run-other"))
        self.assertEqual(code, 1, out)
        self.assertIn(X.RUN_MISMATCH, out)

    def test_t107_the_export_row_and_the_manifest_name_different_signature_rows(self):
        rid = self.make_run()
        code, out = self.cli(self.direct_export(rid, row_sig=1))                              # the manifest names the first SIGNATURE row, the EXPORT row the second
        self.assertEqual(code, 1, out)
        self.assertIn(X.SIGNATURE_MISMATCH, out)

    def test_t107_the_manifest_names_a_row_that_is_not_a_signature(self):
        rid = self.make_run()
        docx = self.docx_of[rid].read_bytes()
        led = R.RunLedger(self.conn, self.key, run_id=rid, table=self.table, anchors_dir=self.anchors, base=self.tmp)
        sig = led.signature("alice", "Alice", "approve", sha(docx))
        wrong = list(self.rows_of("RENDER", rid)[0])
        manifest = X.build_manifest(rid, sig, {"M23.docx": docx})
        manifest["ledger"] = {"signature_seq": wrong[0], "signature_entry_hash": wrong[6]}   # points at the RENDER row
        folder, msha = X.write_export(self.tmp / "direct", rid, {"M23.docx": docx}, manifest)
        led.export("alice", f"export/{rid}", msha, wrong)
        code, out = self.cli(folder)
        self.assertEqual(code, 1, out)
        self.assertIn(X.SIGNATURE_MISMATCH, out)

    def test_t107_when_several_things_are_wrong_the_first_check_is_reported(self):
        import shutil
        _rid, folder = self.signed_export()
        copy = folder.parent / "run-someone-else"
        shutil.copytree(folder, copy)
        (copy / "M23.docx").write_bytes(b"changed")                                          # wrong folder name AND a changed file: the file check comes first
        self.assertIn(X.FILE_CHANGED, self.cli(copy)[1])
        (copy / "M23.docx").write_bytes((folder / "M23.docx").read_bytes())
        p = copy / "manifest.json"
        p.write_text(p.read_text(encoding="ascii").replace('"signer_id": "alice"', '"signer_id": "bob"'), encoding="ascii", newline="\n")   # wrong folder name AND an edited manifest
        self.assertIn(X.RUN_MISMATCH, self.cli(copy)[1])                                    # the run binding comes before the manifest hash

    def test_a_manifest_that_points_outside_its_folder_is_refused(self):
        _rid, folder = self.signed_export()
        m = json.loads((folder / "manifest.json").read_text(encoding="ascii"))
        m["files"] = {"../x.docx": "0" * 64}
        (folder / "manifest.json").write_bytes(X.manifest_bytes(m))
        self.assertIn(X.MANIFEST_BAD, self.cli(folder)[1])

    def test_a_ledger_that_does_not_verify_fails_the_export_check(self):
        _rid, folder = self.signed_export()
        self.dba("UPDATE {} SET actor = 'mallory' WHERE event_type = 'EXPORT'")
        code, out = self.cli(folder)
        self.assertEqual(code, 1, out)
        self.assertIn(core.HASH_MISMATCH, out)

    def test_run_and_export_together_are_refused(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = ledger_main(["--table", self.table, "--anchors", str(self.anchors), "--key-file", str(self.key_file), "verify", "--run", "r", "--export", "x"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    import unittest
    unittest.main()
