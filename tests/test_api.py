"""Tests for T-087: the local API reads runs/sections/facts/sources/verdicts, records Part 11 style e-signatures, and refuses 8 planted bad approvals."""
import hashlib
import logging
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from fastapi.testclient import TestClient
from psycopg import sql

from ectd_engine.api import __main__ as api_cli
from ectd_engine.api import users
from ectd_engine.api.app import Settings, create_app
from ectd_engine.db import postgres
from ectd_engine.ledger import core
from ectd_engine.ledger import run as R


def _rmtree(path):
    for p in Path(path).rglob("*"):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


def sha(b):
    return hashlib.sha256(b).hexdigest()


class ApiBase(unittest.TestCase):
    """Throw-away ledger table, users table, key, anchors and run folder; one finished run; two users. Never the real ledger."""
    PW_ALICE = "alice-pw-" + os.urandom(6).hex()
    PW_BOB = "bob-pw-" + os.urandom(6).hex()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="api_t_"))
        self.addCleanup(_rmtree, self.tmp)
        self.anchors = self.tmp / "anchors"
        self.key = os.urandom(32)
        self.key_file = self.tmp / "ledger.key"
        self.key_file.write_text(self.key.hex(), encoding="ascii")
        self.table = "ledger_a_" + os.urandom(5).hex()
        self.utable = "users_a_" + os.urandom(5).hex()
        self.conn = postgres.connect()
        self.addCleanup(self.conn.close)
        self.addCleanup(core.drop_table, self.conn, self.table)
        self.addCleanup(users.drop_table, self.conn, self.utable)
        core.ensure_table(self.conn, self.table)
        core.write_anchor(core.append(self.conn, self.key, "system", "genesis", {"note": "start"}, self.table), self.key, self.anchors)
        users.add_user(self.conn, "alice", "Alice Example", self.PW_ALICE, self.utable)
        users.add_user(self.conn, "bob", "Bob Example", self.PW_BOB, self.utable)
        # a finished run: <tmp>/run1/draft/{attempts.jsonl, graph_snapshot.json, render_1/{M23.html, M23.docx, crosscheck.csv}}
        self.render = self.tmp / "run1" / "draft" / "render_1"
        self.render.mkdir(parents=True)
        self.html, self.docx = self.render / "M23.html", self.render / "M23.docx"
        self.html.write_text("<p>html</p>", encoding="utf-8")
        self.docx.write_bytes(b"docx bytes v1")
        self.snap = self.tmp / "run1" / "draft" / "graph_snapshot.json"
        self.snap.write_text('{"F1": {"fact_id": "F1", "value_text": "80", "unit": "%", "doc_id": "x.csv", "locator": "row=2", "page": "3"}}', encoding="utf-8")
        (self.tmp / "run1" / "draft" / "attempts.jsonl").write_text(
            '{"unit_id": "u1", "draft": 1, "passed": false, "gates": ["b"], "text": "t", "messages": []}\n'
            '{"unit_id": "u1", "draft": 2, "passed": true, "gates": [], "text": "t", "messages": []}\n'
            '{"unit_id": "u2", "draft": 1, "passed": false, "gates": ["c"], "text": "t", "messages": []}\n', encoding="utf-8")
        (self.render / "crosscheck.csv").write_text("format,number,fact_id,verdict\nhtml,80,F1,MATCH\n", encoding="utf-8")
        csv_in = self.tmp / "in.csv"
        csv_in.write_text("a,b\n1,2\n", encoding="utf-8")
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
        self.run_id = led.run_id
        self.settings = Settings(conn_factory=postgres.connect, table=self.table, users_table=self.utable, anchors_dir=self.anchors,
                                 key_file=str(self.key_file), root=self.tmp)
        self.client = TestClient(create_app(self.settings))

    # -- helpers --
    def record(self):
        return sha(self.docx.read_bytes())

    def sign(self, meaning="approve", user="alice", password=None, record=None, run_id=None):
        return self.client.post("/sign", json={"run_id": run_id or self.run_id, "record_sha256": self.record() if record is None else record, "meaning": meaning,
                                               "user_id": user, "password": password or self.PW_ALICE})

    def approval(self):
        r = self.client.get(f"/approval/{self.run_id}")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def signature_rows(self):
        return [r for r in core.fetch_rows(self.conn, self.table) if r[3] == "SIGNATURE"]

    def dba(self, statement, params=()):
        t = sql.Identifier(self.table)
        self.conn.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER USER").format(t))
        try:
            self.conn.execute(sql.SQL(statement).format(t), params)
        finally:
            self.conn.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER USER").format(t))
            self.conn.commit()


def leaks(password, texts):
    """The texts (responses, log lines, stored rows) that contain the password."""
    return [t for t in texts if password in t]


def walk(obj):
    """Every value in a JSON structure."""
    if isinstance(obj, dict):
        for v in obj.values():
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)
    else:
        yield obj


class ReadEndpoints(ApiBase):
    def test_runs_lists_the_run(self):
        runs = self.client.get("/runs").json()["runs"]
        mine = [r for r in runs if r["run_id"] == self.run_id]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["status"], "COMPLETED")
        self.assertEqual(mine[0]["mode"], "mock")

    def test_run_has_events_and_verify_result(self):
        r = self.client.get(f"/runs/{self.run_id}").json()
        self.assertEqual([e["event_type"] for e in r["events"]][0], "RUN_START")
        self.assertEqual(r["events"][-1]["event_type"], "RUN_END")
        self.assertTrue(r["verify"]["ok"], r["verify"])

    def test_unknown_run_is_404(self):
        for path in ("/runs/nope", "/sections/nope", "/verdicts/nope", "/approval/nope"):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_sections_split_accepted_and_rejected(self):
        r = self.client.get(f"/sections/{self.run_id}").json()
        status = {u["unit_id"]: u["status"] for u in r["units"]}
        self.assertEqual(status, {"u1": "accepted", "u2": "rejected"})
        self.assertEqual((r["accepted"], r["rejected"]), ("1", "1"))

    def test_verdicts_hold_validator_crosscheck_and_numbers(self):
        r = self.client.get(f"/verdicts/{self.run_id}").json()
        self.assertEqual(r["crosscheck"]["result"], "PASS")
        self.assertIn("gates", r["validator"])
        self.assertEqual(r["numbers"][0]["verdict"], "MATCH")

    def test_fact_and_source_from_a_run_snapshot(self):
        f = self.client.get(f"/facts/F1?run_id={self.run_id}").json()
        self.assertEqual(f["fact"]["value_text"], "80")
        src = self.client.get(f"/sources/F1?run_id={self.run_id}").json()
        self.assertEqual((src["file"], src["locator"]), ("x.csv", "row=2"))

    def test_real_fact_source_is_a_csv_row_with_cells(self):
        from ectd_engine.graph import summary_graph as G
        from ectd_engine.stability import facts as SF
        rows = G.collect_stability(SF.DEFAULT_CSV)
        fid = next(k for k, v in rows.items() if str(v.get("locator", "")).startswith("row="))
        f = self.client.get("/facts/" + quote(fid, safe="")).json()
        self.assertEqual(f["fact_id"], fid)
        src = self.client.get("/sources/" + quote(fid, safe="")).json()
        self.assertEqual(src["kind"], "csv_row")
        self.assertEqual(src["row"], rows[fid]["locator"][4:])
        self.assertIn("value", src["cells"])

    def test_unknown_fact_is_404(self):
        self.assertEqual(self.client.get("/facts/no-such-fact").status_code, 404)
        self.assertEqual(self.client.get("/sources/no-such-fact").status_code, 404)

    def test_no_float_anywhere_in_any_answer(self):
        for path in ("/runs", f"/runs/{self.run_id}", f"/sections/{self.run_id}", f"/verdicts/{self.run_id}", f"/facts/F1?run_id={self.run_id}",
                     f"/approval/{self.run_id}"):
            for v in walk(self.client.get(path).json()):
                self.assertNotIsInstance(v, float, path)


class PlantedApprovals(ApiBase):
    """Eight bad approvals; each must end 'not approved' (or a refused signature) with its own reason."""

    def test_clean_signature_is_approved(self):
        r = self.sign()
        self.assertEqual(r.status_code, 200, r.text)
        a = self.approval()
        self.assertTrue(a["approved"], a)
        self.assertEqual(a["approvers"], ["alice"])
        row = self.signature_rows()[0]
        body = core.parse_payload_strict(row[4])
        self.assertEqual((row[2], body["user_id"], body["printed_name"], body["meaning"], body["record_sha256"]),
                         ("alice", "alice", "Alice Example", "approve", self.record()))
        self.assertRegex(body["signed_at_utc"], r"^\d{4}-\d\d-\d\dT.*\+00:00$")

    def test_a_no_signature_is_not_approved(self):
        a = self.approval()
        self.assertFalse(a["approved"])
        self.assertEqual(a["reason"], "NO_APPROVE_SIGNATURE")

    def test_a2_only_author_or_review_is_not_approval(self):
        self.assertEqual(self.sign("author").status_code, 200)
        self.assertEqual(self.sign("review").status_code, 200)
        a = self.approval()
        self.assertFalse(a["approved"])
        self.assertEqual(a["reason"], "NO_APPROVE_SIGNATURE")

    def test_b_wrong_password_is_refused(self):
        r = self.sign(password="not-the-password")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.signature_rows(), [])
        self.assertFalse(self.approval()["approved"])

    def test_b2_unknown_user_is_refused_the_same_way(self):
        r = self.sign(user="mallory")
        self.assertEqual((r.status_code, r.json()["detail"]), (401, "user id or password is wrong"))

    def test_b3_password_is_checked_on_every_signature(self):
        self.assertEqual(self.sign().status_code, 200)
        self.assertEqual(self.sign(password="wrong-second-time").status_code, 401)
        self.assertEqual(len(self.signature_rows()), 1)

    def test_c_unknown_meaning_is_refused(self):
        for meaning in ("sign", "APPROVE", "", "approve "):
            self.assertEqual(self.sign(meaning).status_code, 400, meaning)
        self.assertEqual(self.signature_rows(), [])
        self.assertFalse(self.approval()["approved"])

    def test_d_record_hash_of_an_older_or_edited_docx_is_refused(self):
        older = sha(b"docx bytes v0")
        r = self.sign(record=older)
        self.assertEqual(r.status_code, 409)
        self.assertIn("not the current docx", r.json()["detail"])
        edited = sha(b"docx bytes v1 edited")
        self.assertEqual(self.sign(record=edited).status_code, 409)
        self.assertEqual(self.sign(record="").status_code, 409)
        self.assertEqual(self.signature_rows(), [])
        self.assertFalse(self.approval()["approved"])

    def test_e_docx_edited_after_signing_flips_approval_to_refused(self):
        self.assertEqual(self.sign().status_code, 200)
        self.assertTrue(self.approval()["approved"])                    # proves the check can say yes
        self.docx.write_bytes(b"docx bytes v1 but somebody edited it")
        a = self.approval()
        self.assertFalse(a["approved"])
        self.assertEqual(a["verify"]["reason"], "RENDER_MISMATCH")
        self.docx.write_bytes(b"docx bytes v1")                         # put it back: approved again (the flip is caused by the edit, nothing else)
        self.assertTrue(self.approval()["approved"])

    def test_f_a_signature_row_edited_in_the_database_is_refused(self):
        self.assertEqual(self.sign().status_code, 200)
        self.assertTrue(self.approval()["approved"])
        self.dba("UPDATE {} SET payload = replace(payload, '\"user_id\":\"alice\"', '\"user_id\":\"zed\"') WHERE event_type = 'SIGNATURE'")
        a = self.approval()
        self.assertFalse(a["approved"])
        self.assertEqual(a["verify"]["reason"], core.HASH_MISMATCH)
        self.assertTrue(a["reason"].startswith("RUN_VERIFY_FAILED"))

    def test_g_same_user_signing_approve_twice_is_one_approval(self):
        self.assertEqual(self.sign().status_code, 200)
        self.assertEqual(self.sign().status_code, 200)
        self.assertEqual(len(self.signature_rows()), 2)                 # both are in the logbook
        a = self.approval()
        self.assertTrue(a["approved"])
        self.assertEqual((a["approval_count"], a["approvers"]), ("1", ["alice"]))
        self.assertEqual(self.sign(user="bob", password=self.PW_BOB).status_code, 200)   # a second PERSON does count
        self.assertEqual(self.approval()["approval_count"], "2")

    def test_h_no_password_in_any_response_log_ledger_or_user_table(self):
        records = []

        class Grab(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage() + " " + str(record.args))
        h, root = Grab(level=logging.DEBUG), logging.getLogger()
        old = root.level
        root.addHandler(h)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, h)
        self.addCleanup(root.setLevel, old)
        texts = [self.sign().text, self.sign(password="wrong-" + self.PW_ALICE).text, self.sign("bogus").text,
                 self.client.post("/sign", json={"run_id": self.run_id, "meaning": "approve", "user_id": "alice", "password": self.PW_ALICE}).text,   # 422: record_sha256 missing
                 self.client.post("/sign", json={"run_id": 5, "record_sha256": "x", "meaning": "approve", "user_id": "alice", "password": self.PW_ALICE}).text,
                 self.client.get(f"/approval/{self.run_id}").text, self.client.get(f"/runs/{self.run_id}").text]
        stored = [" ".join(str(x) for x in r) for r in core.fetch_rows(self.conn, self.table)]
        stored += [" ".join(str(x) for x in r) for r in self.conn.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(self.utable))).fetchall()]
        for pw in (self.PW_ALICE, self.PW_BOB, "wrong-" + self.PW_ALICE):
            self.assertEqual(leaks(pw, texts + records + stored), [], pw)
        self.assertTrue(any("signed:" in x for x in records), "the log should still say who signed")
        for r in core.fetch_rows(self.conn, self.table):
            self.assertNotIn("pw_hash", r[4])
            self.assertNotIn("password", r[4])

    def test_h2_the_leak_check_can_fail(self):
        """A guard that cannot fail proves nothing: with a deliberately leaking answer the same check trips."""
        self.assertEqual(leaks(self.PW_ALICE, ["all fine", "log: signed alice"]), [])
        self.assertEqual(leaks(self.PW_ALICE, ["fine", "log: user alice tried " + self.PW_ALICE]), ["log: user alice tried " + self.PW_ALICE])


class UsersAndServer(ApiBase):
    def test_hash_is_scrypt_with_a_salt_and_not_the_password(self):
        row = self.conn.execute(sql.SQL("SELECT salt, n, pw_hash FROM {} WHERE user_id = 'alice'").format(sql.Identifier(self.utable))).fetchone()
        self.assertEqual(len(row[0]), 32)
        self.assertEqual(len(row[2]), 64)
        self.assertNotIn(self.PW_ALICE, row[2])
        users.add_user(self.conn, "carol", "Carol", self.PW_ALICE, self.utable)          # same password, other salt -> other hash
        other = self.conn.execute(sql.SQL("SELECT pw_hash FROM {} WHERE user_id = 'carol'").format(sql.Identifier(self.utable))).fetchone()[0]
        self.assertNotEqual(other, row[2])

    def test_user_rules(self):
        with self.assertRaises(users.UserError):
            users.add_user(self.conn, "dave", "Dave", "short", self.utable)
        with self.assertRaises(users.UserError):
            users.add_user(self.conn, "alice", "Again", "long-enough-pw", self.utable)
        with self.assertRaises(users.UserError):
            users.add_user(self.conn, "bad id!", "X", "long-enough-pw", self.utable)

    def test_no_endpoint_creates_users(self):
        paths = {(m, r.path) for r in create_app(self.settings).routes for m in getattr(r, "methods", set())}
        self.assertFalse([p for p in paths if "user" in p[1].lower()])
        self.assertEqual({p for p in paths if p[0] == "POST"}, {("POST", "/sign"), ("POST", "/sections/{run_id}/draft-text"), ("POST", "/review/{run_id}/session"), ("POST", "/review/{run_id}/blind"),
                                                      ("POST", "/review/{run_id}/accept"), ("POST", "/review/{run_id}/reject"), ("POST", "/review/{run_id}/finish")})     # T-090 added the draft check, T-095 the review calls; still an exact list

    def test_cli_has_no_password_option_and_serve_binds_to_localhost_only(self):
        with self.assertRaises(SystemExit):
            api_cli.build_parser().parse_args(["adduser", "--user-id", "x", "--name", "X", "--password", "secret123"])
        with self.assertRaises(SystemExit):
            api_cli.build_parser().parse_args(["serve", "--host", "0.0.0.0"])
        with mock.patch("uvicorn.run") as run:
            api_cli.main(["serve"])
        self.assertEqual(run.call_args.kwargs["host"], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
