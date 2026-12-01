"""Tests for the hash-chain ledger: a clean chain passes, and 8 planted tampering cases each fail with their own reason."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import sql

from ectd_engine.db import postgres
from ectd_engine.ledger import core

REPO = Path(__file__).resolve().parents[1]


def _rmtree(path):
    """Anchors are read-only; make them writable first so the temp folder can go."""
    for p in Path(path).rglob("*"):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


# The 8 planted cases: (first bad seq, reason). Each planted test below asserts exactly its own entry.
CASES = {
    "a": (3, core.HASH_MISMATCH), "b": (3, core.SIG_MISMATCH), "c": (4, core.SEQ_GAP),
    "d": (6, core.ANCHOR_ROW_MISSING), "e": (3, core.LINK_BROKEN), "f": (1, core.WRONG_KEY),
    "g": (1, core.ANCHOR_MISMATCH), "h": (7, core.BAD_PAYLOAD),
}


class LedgerBase(unittest.TestCase):
    """Each test gets its own throw-away table, key and anchor folder (never the real ledger)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger_t_")
        self.addCleanup(_rmtree, self.tmp)
        self.anchors = Path(self.tmp) / "anchors"
        self.key = os.urandom(32)
        self.table = "ledger_t_" + os.urandom(5).hex()
        self.conn = postgres.connect()
        self.addCleanup(self.conn.close)
        self.addCleanup(core.drop_table, self.conn, self.table)
        core.ensure_table(self.conn, self.table)

    def build(self, n):
        """Genesis row (anchored) plus n-1 more events, so the chain has n rows."""
        row = core.append(self.conn, self.key, "system", "genesis", {"note": "start"}, self.table)
        core.write_anchor(row, self.key, self.anchors)
        for i in range(2, n + 1):
            core.append(self.conn, self.key, "tester", "event", {"i": i, "amount": Decimal("1.50")}, self.table)

    def dba(self, statement, params=()):
        """What a database admin could do: switch the trigger off, edit, switch it on again."""
        t = sql.Identifier(self.table)
        self.conn.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER USER").format(t))
        try:
            self.conn.execute(sql.SQL(statement).format(t), params)
        finally:
            self.conn.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER USER").format(t))
            self.conn.commit()

    def check(self, key=None):
        return core.verify(self.conn, key or self.key, self.table, self.anchors)

    def assertBad(self, res, seq, reason):
        self.assertFalse(res.ok, "verify should have failed")
        self.assertEqual((res.seq, res.reason), (seq, reason), res.message)


class CleanChain(LedgerBase):
    def test_clean_chain_of_1000_rows_passes(self):
        self.build(1000)
        res = self.check()
        self.assertTrue(res.ok, res.message)
        self.assertEqual(res.rows, 1000)

    def test_clean_chain_with_a_later_anchor_passes(self):
        self.build(5)
        rows = core.fetch_rows(self.conn, self.table)
        core.write_anchor(rows[-1], self.key, self.anchors)
        res = self.check()
        self.assertTrue(res.ok, res.message)
        self.assertEqual(res.anchors, 2)

    def test_database_trigger_refuses_update_delete_and_truncate(self):
        self.build(3)
        for statement in ("UPDATE {} SET actor = 'x' WHERE seq = 2", "DELETE FROM {} WHERE seq = 2", "TRUNCATE {}"):
            with self.assertRaises(psycopg.errors.RaiseException):
                self.conn.execute(sql.SQL(statement).format(sql.Identifier(self.table)))
            self.conn.rollback()
        self.assertTrue(self.check().ok)

    def test_empty_ledger_fails(self):
        self.assertBad(self.check(), None, core.EMPTY)

    def test_no_anchor_files_fails(self):
        self.build(3)
        _rmtree(self.anchors)
        self.assertBad(self.check(), None, core.NO_ANCHOR)


class PlantedErrors(LedgerBase):
    """The 8 cases from the card. Each one must fail verify, with its own reason and the right seq."""

    def setUp(self):
        super().setUp()
        self.build(6)
        self.assertTrue(self.check().ok, "the chain must be clean before it is damaged")

    def test_a_edit_one_payload(self):
        self.dba("UPDATE {} SET payload = %s WHERE seq = 3", ('{"i":99}',))
        self.assertBad(self.check(), *CASES["a"])

    def test_b_edit_payload_and_recompute_hash_without_the_key(self):
        row = [r for r in core.fetch_rows(self.conn, self.table) if r[0] == 3][0]
        new_payload = '{"i":99}'
        new_hash = core.compute_hash(row[5], 3, row[1], row[2], row[3], new_payload)
        self.dba("UPDATE {} SET payload = %s, entry_hash = %s WHERE seq = 3", (new_payload, new_hash))
        self.assertBad(self.check(), *CASES["b"])

    def test_c_delete_a_middle_row(self):
        self.dba("DELETE FROM {} WHERE seq = 3")
        self.assertBad(self.check(), *CASES["c"])

    def test_d_delete_the_tail_past_an_anchor(self):
        core.write_anchor(core.fetch_rows(self.conn, self.table)[-1], self.key, self.anchors)  # pins seq 6
        self.dba("DELETE FROM {} WHERE seq >= 5")
        self.assertBad(self.check(), *CASES["d"])

    def test_e_swap_two_rows(self):
        self.dba("UPDATE {} SET seq = 1000000 WHERE seq = 3")
        self.dba("UPDATE {} SET seq = 3 WHERE seq = 4")
        self.dba("UPDATE {} SET seq = 4 WHERE seq = 1000000")
        self.assertBad(self.check(), *CASES["e"])

    def test_f_wrong_key(self):
        self.assertBad(self.check(key=os.urandom(32)), *CASES["f"])

    def test_g_overwrite_an_anchor(self):
        rows = core.fetch_rows(self.conn, self.table)
        with self.assertRaises(core.LedgerError):  # the program refuses to overwrite
            core.write_anchor(rows[0], self.key, self.anchors)
        path = self.anchors / "1.json"
        with self.assertRaises(PermissionError):  # the file is read-only
            open(path, "w").close()
        self.assertTrue(self.check().ok, "the refused overwrite must change nothing")
        # an admin who forces the file open and edits it is caught by verify
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        data = json.loads(path.read_text())
        data["entry_hash"] = "f" * 64
        path.write_text(json.dumps(data))
        self.assertBad(self.check(), *CASES["g"])

    def test_h_float_in_payload(self):
        with self.assertRaises(core.LedgerError):  # the program refuses to write it
            core.append(self.conn, self.key, "tester", "event", {"x": 1.5}, self.table)
        self.assertEqual(len(core.fetch_rows(self.conn, self.table)), 6)
        # a row with a float written behind its back (valid hash and key here) is still caught
        last = core.fetch_rows(self.conn, self.table)[-1]
        bad = core.make_row(self.key, 7, last[1], "tester", "event", '{"x":1.5}', last[6])
        self.conn.execute(sql.SQL("INSERT INTO {} VALUES (%s,%s,%s,%s,%s,%s,%s,%s)").format(sql.Identifier(self.table)), bad)
        self.conn.commit()
        self.assertBad(self.check(), *CASES["h"])

    def test_each_case_has_its_own_reason(self):
        reasons = [reason for _seq, reason in CASES.values()]
        self.assertEqual(len(reasons), 8)
        self.assertEqual(len(set(reasons)), 8, "two planted cases share one reason")
        self.assertTrue(set(reasons) <= set(core.ALL_REASONS))


class SmallPieces(unittest.TestCase):
    def test_canonical_json_is_stable_and_turns_decimal_into_text(self):
        self.assertEqual(core.canonical_json({"b": Decimal("2.50"), "a": [1, "x", None, True]}),
                         '{"a":[1,"x",null,true],"b":"2.50"}')

    def test_floats_are_refused_anywhere(self):
        for bad in (1.5, {"a": 1.0}, [[0.1]], {"a": {"b": [2.5]}}):
            with self.assertRaises(core.LedgerError):
                core.canonical_json(bad)

    def test_strict_parse_refuses_float_text_and_noncanonical_layout(self):
        for text in ('{"a":1.5}', '{"a":1e3}', '{"a":NaN}', '{"b":1,"a":2}', '{ "a":1}', "not json"):
            with self.assertRaises(core.LedgerError):
                core.parse_payload_strict(text)
        self.assertEqual(core.parse_payload_strict('{"a":1}'), {"a": 1})

    def test_key_is_created_once_and_never_replaced(self):
        tmp = tempfile.mkdtemp(prefix="ledger_k_")
        self.addCleanup(_rmtree, tmp)
        path = Path(tmp) / "k" / "ledger.key"
        with self.assertRaises(core.LedgerError):
            core.load_key(path)  # not created unless asked
        k1 = core.load_key(path, create=True)
        self.assertEqual(core.load_key(path, create=True), k1)
        self.assertEqual(len(k1), 32)
        self.assertNotIn(k1.hex(), core.key_fingerprint(k1))

    def test_key_inside_the_repo_is_refused(self):
        with self.assertRaises(core.LedgerError):
            core.load_key(REPO / "ledger.key", create=True)
        self.assertFalse((REPO / "ledger.key").exists())

    def test_default_key_path_uses_env_var_then_userprofile(self):
        old = os.environ.get(core.KEY_ENV)
        self.addCleanup(lambda: os.environ.__setitem__(core.KEY_ENV, old) if old else os.environ.pop(core.KEY_ENV, None))
        os.environ[core.KEY_ENV] = "C:/somewhere/else.key"
        self.assertEqual(core.key_path(), Path("C:/somewhere/else.key"))
        os.environ.pop(core.KEY_ENV)
        self.assertEqual(core.key_path().name, "ledger.key")
        self.assertEqual(core.key_path().parent.name, ".ectd_keys")

    def test_bad_table_name_is_refused(self):
        for name in ("x; drop table y", "A", "1abc", ""):
            with self.assertRaises(core.LedgerError):
                core.ensure_table(None, name)


class CommandLine(LedgerBase):
    """The real command: init, append, verify -> 0; one hand SQL edit -> non-zero naming the seq."""

    def run_cli(self, *args):
        cmd = [sys.executable, "-m", "ectd_engine.ledger", "--table", self.table, "--anchors", str(self.anchors),
               "--key-file", str(Path(self.tmp) / "ledger.key"), *args]
        return subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=120)

    def test_demo_chain_then_hand_edit(self):
        r = self.run_cli("init")
        self.assertEqual(r.returncode, 0, r.stderr)
        for i in range(4):
            r = self.run_cli("append", "--actor", "demo", "--type", "note", "--payload", json.dumps({"n": i}))
            self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("anchor")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("verify")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        key_hex = (Path(self.tmp) / "ledger.key").read_text().strip()
        self.assertNotIn(key_hex, r.stdout + r.stderr)
        r = self.run_cli("append", "--actor", "demo", "--type", "note", "--payload", '{"x": 1.5}')
        self.assertEqual(r.returncode, 2, "a float payload must be refused")
        self.dba("UPDATE {} SET actor = 'mallory' WHERE seq = 3")
        r = self.run_cli("verify")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("seq 3", r.stdout)
        self.assertIn(core.HASH_MISMATCH, r.stdout)

    def test_anchor_refuses_a_damaged_chain(self):
        self.assertEqual(self.run_cli("init").returncode, 0)
        self.assertEqual(self.run_cli("append", "--actor", "d", "--type", "n").returncode, 0)
        self.dba("UPDATE {} SET actor = 'mallory' WHERE seq = 2")
        r = self.run_cli("anchor")
        self.assertEqual(r.returncode, 2)
        self.assertFalse((self.anchors / "2.json").exists())


if __name__ == "__main__":
    unittest.main()
