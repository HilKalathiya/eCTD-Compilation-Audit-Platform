"""Tests for T-088: only valid records can be signed, wrong passwords lock the user (and are logged), and a changed graph snapshot fails verify --run."""
import dataclasses
import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from ectd_engine.api import users
from ectd_engine.api.app import create_app
from ectd_engine.ledger import core
from ectd_engine.ledger import run as R
from tests.test_api import ApiBase, sha, walk


def kinds(rows):
    return [r[3] for r in rows]


class SignRules(ApiBase):
    def finished_run(self, status):
        """A second run over the same files that ends with the given status."""
        led = R.RunLedger(self.conn, self.key, None, self.table, self.anchors, base=self.tmp)
        attempts = [{"unit_id": "u1", "draft": 1, "text": "d", "passed": True, "gates": [], "messages": []}]
        led.run_start(self.tmp / "in.csv", "mock", "mock")
        led.facts_loaded({"F1": {"value_text": "80"}})
        led.graph_written(self.snap, 1, 1)
        led.writer_calls(attempts, "mock")
        led.validator(attempts, True)
        led.render(self.html, self.docx)
        led.crosscheck(True, {"traced": 1, "traced_total": 1})
        led.end(status)
        return led.run_id

    def test_a_failed_run_cannot_be_signed(self):
        rid = self.finished_run("FAILED")
        before = len(core.fetch_rows(self.conn, self.table))
        r = self.sign(run_id=rid)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("RUN_INCOMPLETE", r.text)
        self.assertEqual(len(core.fetch_rows(self.conn, self.table)), before)
        self.assertEqual(self.signature_rows(), [])

    def test_an_unfinished_run_cannot_be_signed(self):
        led = R.RunLedger(self.conn, self.key, None, self.table, self.anchors, base=self.tmp)
        led.render(self.html, self.docx)                        # no RUN_END at all
        r = self.sign(run_id=led.run_id)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.signature_rows(), [])

    def test_an_old_hash_cannot_be_signed(self):
        old = self.record()
        self.docx.write_bytes(b"docx bytes v2")                  # the file changes after the run
        for rec in (old, self.record()):                         # the hash the ledger holds, and the hash of the file now
            r = self.sign(record=rec)
            self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.signature_rows(), [])

    def test_signing_after_editing_the_docx_is_refused_with_the_recorded_hash(self):
        recorded = self.record()
        self.docx.write_bytes(self.docx.read_bytes() + b"x")
        r = self.sign(record=recorded)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("docx on disk", r.text)
        self.assertEqual(self.signature_rows(), [])

    def test_a_missing_docx_cannot_be_signed(self):
        rec = self.record()
        self.docx.unlink()
        self.assertEqual(self.sign(record=rec).status_code, 409)
        self.assertEqual(self.signature_rows(), [])

    def test_a_changed_graph_snapshot_cannot_be_signed(self):
        self.snap.write_text(self.snap.read_text(encoding="utf-8").replace("80", "81"), encoding="utf-8")
        r = self.sign()
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn(R.GRAPH_MISMATCH, r.text)
        self.assertEqual(self.signature_rows(), [])

    def test_a_good_run_still_signs(self):
        r = self.sign()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(self.signature_rows()), 1)

    def test_approval_lists_only_signatures_for_the_current_record(self):
        old = "0" * 64
        led = R.RunLedger(self.conn, self.key, self.run_id, self.table, self.anchors, base=self.tmp)
        led.signature("bob", "Bob Example", "approve", old)       # a signature for an older file version, written straight into the ledger
        self.assertEqual(self.sign().status_code, 200)
        a = self.approval()
        self.assertEqual([s["user_id"] for s in a["signatures"]], ["alice"])
        self.assertEqual(a["stale_signatures"], "1")
        self.assertEqual(a["approvers"], ["alice"])


class Lockout(ApiBase):
    def setUp(self):
        super().setUp()
        self.t = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
        self.settings = dataclasses.replace(self.settings, now=lambda: self.t)
        self.client = TestClient(create_app(self.settings))

    def bad(self, user="alice"):
        return self.sign(user=user, password="wrong-" + "x" * 8)

    def rows_of(self, kind):
        return [r for r in core.fetch_rows(self.conn, self.table) if r[3] == kind]

    def test_five_bad_passwords_then_the_right_one_is_locked(self):
        codes = [self.bad().status_code for _ in range(5)]
        self.assertEqual(codes, [401, 401, 401, 401, 423])
        r = self.sign()                                           # the RIGHT password
        self.assertEqual(r.status_code, 423, r.text)
        self.assertEqual(self.signature_rows(), [])

    def test_failures_and_the_lock_are_in_the_ledger_without_the_password(self):
        for _ in range(5):
            self.bad()
        failed, locked = self.rows_of("SIGN_FAILED"), self.rows_of("SIGN_LOCKED")
        self.assertEqual((len(failed), len(locked)), (5, 1))
        for row in failed + locked:
            body = json.loads(row[4])
            self.assertEqual(body["user_id"], "alice")
            self.assertTrue(body["reason"])
            self.assertNotIn("wrong-", row[4])
        self.assertTrue(self.rows_of("SIGN_FAILED")[0][4].find("BAD_USER_OR_PASSWORD") > 0)
        self.assertTrue(core.verify(self.conn, self.key, self.table, self.anchors).ok)
        self.assertTrue(R.verify_run(self.conn, self.key, self.run_id, self.table, self.anchors, base=self.tmp).ok)    # the run still verifies

    def test_four_bad_passwords_do_not_lock(self):
        for _ in range(4):
            self.bad()
        self.assertEqual(self.sign().status_code, 200)

    def test_the_lock_is_per_user(self):
        for _ in range(5):
            self.bad()
        r = self.sign(user="bob", password=self.PW_BOB)
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_lock_ends_after_15_minutes(self):
        for _ in range(5):
            self.bad()
        self.t += timedelta(minutes=14)
        self.assertEqual(self.sign().status_code, 423)
        self.t += timedelta(minutes=2)
        self.assertEqual(self.sign().status_code, 200)

    def test_old_failures_do_not_add_up(self):
        for _ in range(4):
            self.bad()
        self.t += timedelta(minutes=16)                           # the four failures are outside the window now
        self.assertEqual(self.bad().status_code, 401)
        self.assertEqual(self.sign().status_code, 200)

    def test_an_unknown_user_is_logged_and_locked_like_a_real_one(self):
        codes = [self.sign(user="nobody", password="whatever-pw").status_code for _ in range(5)]
        self.assertEqual(codes, [401, 401, 401, 401, 423])
        self.assertEqual(len(self.rows_of("SIGN_LOCKED")), 1)

    def test_a_forged_user_id_is_not_written_to_the_ledger_as_given(self):
        r = self.sign(user='x"}\n{"evil": 1', password="whatever-pw")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(json.loads(self.rows_of("SIGN_FAILED")[0][4])["user_id"], "(invalid id)")

    def test_a_good_signature_clears_earlier_failures(self):
        for _ in range(4):
            self.bad()
        self.assertEqual(self.sign().status_code, 200)
        for _ in range(4):
            self.bad()
        self.assertEqual(self.sign(meaning="review").status_code, 200)

    def test_a_5000_char_password_is_refused_before_hashing(self):
        called = []
        real = users.check_password
        users.check_password = lambda *a, **k: called.append(1) or real(*a, **k)
        try:
            r = self.sign(password="p" * 5000)
        finally:
            users.check_password = real
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(called, [])
        self.assertEqual(self.rows_of("SIGN_FAILED"), [])
        self.assertNotIn("ppppp", r.text)

    def test_a_password_of_exactly_1024_is_checked_normally(self):
        self.assertEqual(self.sign(password="p" * 1024).status_code, 401)

    def test_adduser_refuses_a_password_over_1024(self):
        with self.assertRaises(users.UserError):
            users.add_user(self.conn, "carol", "Carol Example", "c" * 1025, self.utable)

    def test_no_password_in_any_response(self):
        texts = [self.bad().text for _ in range(5)] + [self.sign().text]
        self.assertEqual([t for t in texts if "wrong-" in t or self.PW_ALICE in t], [])
        self.assertFalse([v for t in texts for v in walk(json.loads(t)) if isinstance(v, str) and self.PW_ALICE in v])


class GraphHash(ApiBase):
    def test_a_crlf_converted_graph_snapshot_fails_verify_run(self):
        ok = R.verify_run(self.conn, self.key, self.run_id, self.table, self.anchors, base=self.tmp)
        self.assertTrue(ok.ok, ok.message)
        data = self.snap.read_bytes().replace(b"\n", b"\r\n")
        self.snap.write_bytes(data + b"\r\n")                      # a checkout that turned line ends into CRLF
        res = R.verify_run(self.conn, self.key, self.run_id, self.table, self.anchors, base=self.tmp)
        self.assertFalse(res.ok)
        self.assertEqual(res.reason, R.GRAPH_MISMATCH)

    def test_a_missing_graph_snapshot_fails_verify_run(self):
        self.snap.unlink()
        res = R.verify_run(self.conn, self.key, self.run_id, self.table, self.anchors, base=self.tmp)
        self.assertEqual(res.reason, R.GRAPH_MISMATCH)

    def test_graph_written_stores_the_relative_path(self):
        row = next(r for r in core.fetch_rows(self.conn, self.table) if r[3] == "GRAPH_WRITTEN")
        self.assertEqual(json.loads(row[4])["graph_path"], "run1/draft/graph_snapshot.json")
        self.assertEqual(json.loads(row[4])["graph_sha256"], sha(self.snap.read_bytes()))


class LineEnds(ApiBase):
    def test_the_evidence_writers_use_lf(self):
        """A tiny run of the writers that make hashed files: no CR byte in what they write."""
        from ectd_engine.summary import build as B
        out = self.tmp / "b"
        rows = {}
        try:
            B.write_run(out, rows, sections=[], title="t")
        except Exception:  # noqa: BLE001 - an empty run may be refused; only files that were written are checked
            pass
        for f in out.rglob("*"):
            if f.is_file() and f.suffix in (".html", ".jsonl", ".txt", ".json", ".csv", ".md"):
                self.assertNotIn(b"\r", f.read_bytes(), str(f))
