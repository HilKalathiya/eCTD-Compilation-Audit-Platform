"""Tests for T-081: one run writes every step into the ledger, ends with an anchor, and `verify --run` catches 6 planted problems."""
import contextlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from psycopg import sql

from ectd_engine.db import postgres
from ectd_engine.ledger import core
from ectd_engine.ledger import run as R

REPO = Path(__file__).resolve().parents[1]


def _rmtree(path):
    """Anchors are read-only; make them writable first so the temp folder can go."""
    for p in Path(path).rglob("*"):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


class RunBase(unittest.TestCase):
    """A throw-away table, key and anchor folder per test, with a genesis row and its anchor (never the real ledger)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ledger_run_t_"))
        self.addCleanup(_rmtree, self.tmp)
        self.anchors = self.tmp / "anchors"
        self.key = os.urandom(32)
        self.key_file = self.tmp / "ledger.key"
        self.key_file.write_text(self.key.hex(), encoding="ascii")
        self.table = "ledger_r_" + os.urandom(5).hex()
        self.conn = postgres.connect()
        self.addCleanup(self.conn.close)
        self.addCleanup(core.drop_table, self.conn, self.table)
        core.ensure_table(self.conn, self.table)
        core.write_anchor(core.append(self.conn, self.key, "system", "genesis", {"note": "start"}, self.table), self.key, self.anchors)
        self.html, self.docx, self.snap, self.csv = (self.tmp / n for n in ("M23.html", "M23.docx", "snap.json", "in.csv"))
        for p, text in ((self.html, "<p>html</p>"), (self.docx, "docx bytes"), (self.snap, "{}"), (self.csv, "a,b\n1,2\n")):
            p.write_text(text, encoding="utf-8")

    def ledger(self, run_id=None):
        return R.RunLedger(self.conn, self.key, run_id, self.table, self.anchors, base=self.tmp)

    def make_run(self, skip=(), end="COMPLETED", fail_after=None, run_id=None):
        """Write a whole run through the real RunLedger. skip = event names left out; end=None = no RUN_END (killed hard)."""
        led = self.ledger(run_id)
        attempts = [{"unit_id": "u1", "draft": 1, "text": "draft one [[a]]", "passed": True, "gates": [], "messages": [{"role": "user", "content": "x"}]}]
        steps = [("RUN_START", lambda: led.run_start(self.csv, "mock", "mock")),
                 ("FACTS_LOADED", lambda: led.facts_loaded({"f1": {"value_text": "5"}})),
                 ("GRAPH_WRITTEN", lambda: led.graph_written(self.snap, 1, 1)),
                 ("WRITER_CALL", lambda: led.writer_calls(attempts, "mock")),
                 ("VALIDATOR", lambda: led.validator(attempts, True)),
                 ("RENDER", lambda: led.render(self.html, self.docx)),
                 ("CROSSCHECK", lambda: led.crosscheck(True, {"traced": 2, "traced_total": 2}))]
        try:
            for name, step in steps:
                if name == fail_after:
                    raise RuntimeError("killed midway")
                if name not in skip:
                    step()
        finally:
            if end:
                led.end(end if fail_after is None else "FAILED")
        return led

    def check(self, led, prompt_file=None):
        return R.verify_run(self.conn, self.key, led.run_id, self.table, self.anchors, prompt_file, base=self.tmp)

    def dba(self, statement, params=()):
        t = sql.Identifier(self.table)
        self.conn.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER USER").format(t))
        try:
            self.conn.execute(sql.SQL(statement).format(t), params)
        finally:
            self.conn.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER USER").format(t))
            self.conn.commit()

    def seq_of(self, run_id, event_type):
        for r in core.fetch_rows(self.conn, self.table):
            if r[3] == event_type and json.loads(r[4]).get("run_id") == run_id:
                return r[0]

    def assertReason(self, res, reason, text=""):
        self.assertFalse(res.ok, "verify should have failed")
        self.assertEqual(res.reason, reason, res.message)
        self.assertIn(text, res.message)


class CleanRun(RunBase):
    def test_a_clean_run_passes(self):
        res = self.check(self.make_run())
        self.assertTrue(res.ok, res.message)

    def test_payloads_hold_hashes_and_counts_not_document_text(self):
        led = self.make_run()
        text = " ".join(r[4] for r in core.fetch_rows(self.conn, self.table))
        self.assertNotIn("draft one", text)
        self.assertNotIn("[[a]]", text)
        self.assertIn(R.sha_text("draft one [[a]]"), text)
        self.assertIn(led.run_id, text)

    def test_run_end_is_always_followed_by_an_anchor(self):
        led = self.make_run()
        end = self.seq_of(led.run_id, "RUN_END")
        self.assertTrue((self.anchors / f"{end}.json").is_file())

    def test_a_human_action_after_the_run_keeps_it_valid_and_names_the_person(self):
        led = self.make_run()
        led.human_action("Hil", "check-docx", self.docx, "0 of 3 numbers rejected")
        self.assertTrue(self.check(led).ok)
        self.assertEqual(core.fetch_rows(self.conn, self.table)[-1][2], "Hil")

    def test_two_runs_do_not_mix(self):
        a, b = self.make_run(), self.make_run()
        self.assertNotEqual(a.run_id, b.run_id)
        self.assertTrue(self.check(a).ok)
        self.assertTrue(self.check(b).ok)

    def test_unknown_run_id_fails(self):
        self.make_run()
        self.assertReason(R.verify_run(self.conn, self.key, "run-nope", self.table, self.anchors), R.RUN_NOT_FOUND)


class PlantedRunCases(RunBase):
    """The six planted cases of the card; each fails with its own reason."""

    def test_a_crosscheck_row_missing(self):
        res = self.check(self.make_run(skip=("CROSSCHECK",)))
        self.assertReason(res, R.RUN_EVENT_MISSING, "CROSSCHECK")

    def test_a_crosscheck_row_deleted_behind_the_back_breaks_the_chain(self):
        led = self.make_run()
        self.dba("DELETE FROM {} WHERE seq = %s", (self.seq_of(led.run_id, "CROSSCHECK"),))
        self.assertReason(self.check(led), core.SEQ_GAP)

    def test_b_run_end_and_its_anchor_deleted(self):
        led = self.make_run()
        end = self.seq_of(led.run_id, "RUN_END")
        self.dba("DELETE FROM {} WHERE seq = %s", (end,))
        anchor = self.anchors / f"{end}.json"
        os.chmod(anchor, stat.S_IWRITE | stat.S_IREAD)
        anchor.unlink()
        self.assertReason(self.check(led), R.RUN_NOT_ENDED)

    def test_b_run_end_deleted_but_anchor_kept_is_caught_by_the_anchor(self):
        led = self.make_run()
        self.dba("DELETE FROM {} WHERE seq = %s", (self.seq_of(led.run_id, "RUN_END"),))
        self.assertReason(self.check(led), core.ANCHOR_ROW_MISSING)

    def test_b_run_with_no_run_end_at_all(self):
        self.assertReason(self.check(self.make_run(end=None)), R.RUN_NOT_ENDED)

    def test_b_run_end_there_but_its_anchor_removed(self):
        led = self.make_run()
        anchor = self.anchors / f"{self.seq_of(led.run_id, 'RUN_END')}.json"
        os.chmod(anchor, stat.S_IWRITE | stat.S_IREAD)
        anchor.unlink()
        self.assertReason(self.check(led), R.RUN_NOT_ANCHORED)

    def test_c_wrong_prompt_hash(self):
        other = self.tmp / "other_prompt.py"
        other.write_text("not the frozen prompt", encoding="utf-8")
        old = R.PROMPT_FILE
        R.PROMPT_FILE = other
        try:
            led = self.make_run()
        finally:
            R.PROMPT_FILE = old
        self.assertReason(self.check(led), R.PROMPT_HASH_MISMATCH, "frozen prompt")

    def test_d_docx_edited_after_the_run(self):
        led = self.make_run()
        self.docx.write_text("docx bytes, edited by hand", encoding="utf-8")
        self.assertReason(self.check(led), R.RENDER_MISMATCH, "RENDER docx")

    def test_d_docx_deleted_after_the_run(self):
        led = self.make_run()
        self.docx.unlink()
        self.assertReason(self.check(led), R.RENDER_MISMATCH, "missing")

    def test_e_run_killed_midway_ends_failed_and_verify_says_incomplete(self):
        with self.assertRaises(RuntimeError):
            self.make_run(fail_after="VALIDATOR")
        run_id = json.loads(core.fetch_rows(self.conn, self.table)[-2][4])["run_id"]
        end = core.fetch_rows(self.conn, self.table)[-1]
        self.assertEqual((end[3], json.loads(end[4])["status"]), ("RUN_END", "FAILED"))
        res = R.verify_run(self.conn, self.key, run_id, self.table, self.anchors, base=self.tmp)
        self.assertReason(res, R.RUN_INCOMPLETE, "FAILED")
        self.assertTrue((self.anchors / f"{end[0]}.json").is_file(), "a failed run is anchored too")

    def test_f_second_run_end_injected(self):
        led = self.make_run()
        led.event("RUN_END", {"status": "COMPLETED"})
        self.assertReason(self.check(led), R.RUN_END_DUPLICATE)

    def test_events_out_of_order_fail(self):
        led = self.ledger()
        led.run_start(self.csv, "mock", "mock")
        led.crosscheck(True, {})
        led.facts_loaded({"f1": {"value_text": "5"}})
        led.graph_written(self.snap, 1, 1)
        led.writer_calls([{"unit_id": "u", "draft": 1, "text": "t", "passed": True}], "mock")
        led.validator([], True)
        led.render(self.html, self.docx)
        led.end("COMPLETED")
        self.assertReason(self.check(led), R.RUN_ORDER)

    def test_each_case_has_its_own_reason(self):
        reasons = {R.RUN_EVENT_MISSING, R.RUN_NOT_ENDED, R.PROMPT_HASH_MISMATCH, R.RENDER_MISMATCH, R.RUN_INCOMPLETE, R.RUN_END_DUPLICATE}
        self.assertEqual(len(reasons), 6)


class DemoWithLedger(RunBase):
    """A mock demo run end to end with the ledger on (throw-away table), then the CLI."""

    def run_demo(self, extra=()):
        from tools import demo_checkpoint_a as D
        out = self.tmp / "demo_out"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = D.main(["--out", str(out), "--mock", "--ledger", "--ledger-table", self.table, "--ledger-anchors", str(self.anchors),
                           "--ledger-key-file", str(self.key_file), *extra])
        return code, buf.getvalue(), out

    def cli(self, *args):
        p = subprocess.run([sys.executable, "-m", "ectd_engine.ledger", "--table", self.table, "--anchors", str(self.anchors),
                            "--key-file", str(self.key_file), *args, *(["--root", str(self.tmp)] if args[:1] == ("verify",) and "--run" in args else [])], cwd=REPO, capture_output=True, text=True, timeout=300)
        return p.returncode, p.stdout + p.stderr

    def test_mock_run_end_to_end_then_verify_then_a_hand_edit(self):
        code, text, out = self.run_demo()
        self.assertEqual(code, 0, text)
        info = json.loads((out / "demo_result.json").read_text(encoding="utf-8"))
        run_id = info["ledger_run_id"]
        self.assertIn(run_id, text)
        kinds = [r[3] for r in core.fetch_rows(self.conn, self.table) if json.loads(r[4]).get("run_id") == run_id]
        self.assertEqual(kinds[0], "RUN_START")
        self.assertEqual(kinds[-1], "RUN_END")
        for name in R.REQUIRED:
            self.assertIn(name, kinds)
        code, said = self.cli("verify", "--run", run_id)
        self.assertEqual(code, 0, said)
        docx = out / "draft" / "render_1" / "M23.docx"
        docx.write_bytes(docx.read_bytes() + b"x")
        code, said = self.cli("verify", "--run", run_id)
        self.assertEqual(code, 1, said)
        self.assertIn("RENDER", said)

    def test_a_run_that_stops_midway_still_ends_failed(self):
        from tools import demo_checkpoint_a as D

        def broken_world():
            raise RuntimeError("stop in the middle")
        out = self.tmp / "demo_fail"
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                D.main(["--out", str(out), "--mock", "--ledger", "--ledger-table", self.table, "--ledger-anchors", str(self.anchors),
                        "--ledger-key-file", str(self.key_file)], world=broken_world)
        rows = core.fetch_rows(self.conn, self.table)
        self.assertEqual((rows[-1][3], json.loads(rows[-1][4])["status"]), ("RUN_END", "FAILED"))
        run_id = json.loads(rows[-1][4])["run_id"]
        self.assertEqual(R.verify_run(self.conn, self.key, run_id, self.table, self.anchors, base=self.tmp).reason, R.RUN_INCOMPLETE)

    def test_a_missing_csv_writes_run_start_missing_then_failed_with_one_plain_line(self):
        from tools import demo_checkpoint_a as D
        out, err = self.tmp / "demo_nocsv", io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = D.main(["--out", str(out), "--mock", "--csv", str(self.tmp / "nosuch.csv"), "--ledger", "--ledger-table", self.table,
                           "--ledger-anchors", str(self.anchors), "--ledger-key-file", str(self.key_file)])
        self.assertEqual(code, 1)
        lines = err.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1, err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        rows = core.fetch_rows(self.conn, self.table)
        self.assertEqual([r[3] for r in rows[-2:]], ["RUN_START", "RUN_END"])
        self.assertEqual(json.loads(rows[-2][4])["input_csv_sha256"], "MISSING")
        self.assertEqual(json.loads(rows[-1][4])["status"], "FAILED")

    def test_missing_csv_from_the_command_line_exits_1_without_a_traceback(self):
        p = subprocess.run([sys.executable, "tools/demo_checkpoint_a.py", "--out", str(self.tmp / "cli_nocsv"), "--mock", "--csv", "nosuch.csv"],
                           cwd=REPO, capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertEqual(len(p.stderr.strip().splitlines()), 1, p.stderr)

    def test_new_rows_hold_no_drive_letter_and_no_user_folder(self):
        code, text, out = self.run_demo()
        self.assertEqual(code, 0, text)
        run_id = json.loads((out / "demo_result.json").read_text(encoding="utf-8"))["ledger_run_id"]
        payloads = [r[4] for r in core.fetch_rows(self.conn, self.table) if json.loads(r[4]).get("run_id") == run_id]
        render = json.loads(next(p for p in payloads if '"html_path"' in p))
        self.assertEqual(render["html_path"], "demo_out/draft/render_1/M23.html")
        blob = "\n".join(payloads)
        self.assertIsNone(re.search(r"[A-Za-z]:[\\/]", blob.replace("\\\\", "\\")), blob)
        self.assertNotIn("\\", blob.replace("\\\\", "\\").replace("\\n", ""))
        for part in {os.path.expanduser("~"), os.environ.get("USERPROFILE", ""), os.environ.get("USERNAME", "")} - {""}:
            self.assertNotIn(part.replace("\\", "\\\\"), blob)
            self.assertNotIn(part, blob)

    def test_old_rows_with_absolute_paths_are_still_read(self):
        led = self.ledger()
        attempts = [{"unit_id": "u1", "draft": 1, "text": "t", "passed": True, "gates": []}]
        led.run_start(self.csv, "mock", "mock")
        led.facts_loaded({"f1": {"value_text": "5"}})
        led.graph_written(self.snap, 1, 1)
        led.writer_calls(attempts, "mock")
        led.validator(attempts, True)
        led.event("RENDER", {"html_path": str(self.html.resolve()), "html_sha256": R.sha_file(self.html),
                             "docx_path": str(self.docx.resolve()), "docx_sha256": R.sha_file(self.docx)})
        led.crosscheck(True, {})
        led.end("COMPLETED")
        self.assertTrue(self.check(led).ok)

    def test_render_outside_the_base_folder_is_refused(self):
        led = self.ledger()
        with self.assertRaises(core.LedgerError):
            led.render(self.html, REPO / "STATE.md")

    def test_check_docx_with_ledger_needs_run_and_actor(self):
        from tools import demo_checkpoint_a as D
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                D.main(["--check-docx", "x.docx", "--kit", "k", "--ledger"])


if __name__ == "__main__":
    unittest.main()
