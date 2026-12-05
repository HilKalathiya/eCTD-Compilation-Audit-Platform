"""The tamper-evident logbook: chained SHA-256 rows, HMAC signatures, a key outside the repo, write-once anchors."""
import hashlib
import hmac
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from psycopg import sql

GENESIS_PREV = "0" * 64
DEFAULT_TABLE = "ledger_entries"
KEY_ENV = "ECTD_LEDGER_KEY_FILE"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ANCHORS = REPO_ROOT / "ledger_anchors"
_TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")

# Reason codes: each planted error fails with its own one.
BAD_PAYLOAD = "BAD_PAYLOAD"
SEQ_GAP = "SEQ_GAP_OR_ORDER"
LINK_BROKEN = "PREV_HASH_BROKEN"
HASH_MISMATCH = "HASH_MISMATCH"
SIG_MISMATCH = "SIGNATURE_MISMATCH"
EMPTY = "EMPTY_LEDGER"
NO_ANCHOR = "NO_ANCHOR"
ANCHOR_BAD = "ANCHOR_UNREADABLE"
ANCHOR_ROW_MISSING = "ANCHOR_ROW_MISSING"
ANCHOR_MISMATCH = "ANCHOR_MISMATCH"
WRONG_KEY = "WRONG_KEY"
ALL_REASONS = (BAD_PAYLOAD, SEQ_GAP, LINK_BROKEN, HASH_MISMATCH, SIG_MISMATCH, EMPTY, NO_ANCHOR, ANCHOR_BAD,
               ANCHOR_ROW_MISSING, ANCHOR_MISMATCH, WRONG_KEY)


class LedgerError(Exception):
    """Something the ledger refuses to do (float in payload, overwrite an anchor, bad table name)."""


@dataclass
class Result:
    """Outcome of verify: ok, or the first bad seq with a reason code and plain text."""
    ok: bool
    seq: object = None
    reason: str = ""
    message: str = ""
    rows: int = 0
    anchors: int = 0


# ---------- canonical JSON (no floats) ----------

def _clean(value, path="payload"):
    """Return value with Decimal turned into a string; refuse floats and unknown types."""
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        raise LedgerError(f"float not allowed at {path}: write numbers as strings or ints")
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_clean(v, f"{path}[{i}]") for i, v in enumerate(value)]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise LedgerError(f"payload key at {path} is not a string")
            out[k] = _clean(v, f"{path}.{k}")
        return out
    raise LedgerError(f"type {type(value).__name__} not allowed at {path}")


def canonical_json(value):
    """Same data -> same bytes: sorted keys, no spaces, ASCII only."""
    return json.dumps(_clean(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _reject_decimal_point(text):
    raise LedgerError(f"decimal point or constant in payload text: {text}")


def parse_payload_strict(text):
    """Read stored payload text; a float or NaN anywhere, or a non-canonical layout, is an error."""
    try:
        obj = json.loads(text, parse_float=_reject_decimal_point, parse_constant=_reject_decimal_point)
    except (ValueError, LedgerError) as e:
        raise LedgerError(str(e)) from e
    if canonical_json(obj) != text:
        raise LedgerError("payload text is not in canonical form")
    return obj


# ---------- key ----------

def key_path(path=None):
    """Where the key lives: given path, else env var, else %USERPROFILE%/.ectd_keys/ledger.key."""
    if path:
        return Path(path)
    env = os.environ.get(KEY_ENV)
    if env:
        return Path(env)
    return Path(os.environ.get("USERPROFILE") or Path.home()) / ".ectd_keys" / "ledger.key"


def _inside_repo(p):
    try:
        Path(p).resolve().relative_to(REPO_ROOT)
        return True
    except ValueError:
        return False


def load_key(path=None, create=False):
    """Read the key (32 random bytes as hex). create=True makes it once; never printed, never in the repo."""
    p = key_path(path)
    if _inside_repo(p):
        raise LedgerError("the key file must live outside the repository")
    if not p.exists():
        if not create:
            raise LedgerError(f"ledger key not found at {p}; run 'init' first (it creates the key once)")
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "x", encoding="ascii") as f:
            f.write(os.urandom(32).hex())
        try:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
    raw = p.read_text(encoding="ascii").strip()
    try:
        key = bytes.fromhex(raw)
    except ValueError as e:
        raise LedgerError(f"ledger key file {p} is not valid") from e
    if len(key) < 16:
        raise LedgerError(f"ledger key file {p} is too short")
    return key


def key_fingerprint(key):
    """Short id of the key (safe to store: it does not reveal the key)."""
    return hmac.new(key, b"ectd-ledger-key-fingerprint", hashlib.sha256).hexdigest()[:16]


# ---------- hashing and signing ----------

def compute_hash(prev_hash, seq, ts, actor, event_type, payload_text):
    """entry_hash = SHA-256(prev_hash + canonical JSON of the row's own fields)."""
    fields = json.dumps(
        {"seq": seq, "ts": ts, "actor": actor, "event_type": event_type, "payload": payload_text},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    )
    return hashlib.sha256((prev_hash + fields).encode("ascii")).hexdigest()


def sign(key, entry_hash):
    """sig = HMAC-SHA256(key, entry_hash). Only someone with the key can make it."""
    return hmac.new(key, entry_hash.encode("ascii"), hashlib.sha256).hexdigest()


def make_row(key, seq, ts, actor, event_type, payload_text, prev_hash):
    """Build the full row tuple (seq, ts, actor, event_type, payload, prev_hash, entry_hash, sig)."""
    h = compute_hash(prev_hash, seq, ts, actor, event_type, payload_text)
    return (seq, ts, actor, event_type, payload_text, prev_hash, h, sign(key, h))


# ---------- table ----------

def _table(name):
    if not _TABLE_RE.match(name):
        raise LedgerError(f"bad table name: {name!r}")
    return sql.Identifier(name)


def ensure_table(conn, table=DEFAULT_TABLE):
    """Create the ledger table and the triggers that refuse UPDATE, DELETE and TRUNCATE."""
    t = _table(table)
    conn.execute(sql.SQL(
        "CREATE TABLE IF NOT EXISTS {} (seq bigint PRIMARY KEY, ts text NOT NULL, actor text NOT NULL, "
        "event_type text NOT NULL, payload text NOT NULL, prev_hash char(64) NOT NULL, "
        "entry_hash char(64) NOT NULL, sig char(64) NOT NULL)").format(t))
    conn.execute(
        "CREATE OR REPLACE FUNCTION ledger_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN RAISE EXCEPTION 'ledger rows are append-only: % refused', TG_OP; END $$")
    for kind, event, level in (("rows", "UPDATE OR DELETE", "ROW"), ("trunc", "TRUNCATE", "STATEMENT")):
        trig = sql.Identifier(f"{table}_no_{kind}")
        conn.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(trig, t))
        conn.execute(sql.SQL(
            "CREATE TRIGGER {} BEFORE " + event + " ON {} FOR EACH " + level +
            " EXECUTE FUNCTION ledger_refuse_change()").format(trig, t))
    conn.commit()


def drop_table(conn, table):
    """Remove a (test) ledger table. The trigger only blocks row changes, not DROP."""
    conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(_table(table)))
    conn.commit()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def append(conn, key, actor, event_type, payload, table=DEFAULT_TABLE, ts=None):
    """Add one event after the last row. Refuses floats. Returns the new row tuple."""
    if not actor or not event_type:
        raise LedgerError("actor and event_type are required")
    payload_text = canonical_json(payload)
    t = _table(table)
    conn.execute(sql.SQL("LOCK TABLE {} IN EXCLUSIVE MODE").format(t))
    last = conn.execute(sql.SQL("SELECT seq, entry_hash FROM {} ORDER BY seq DESC LIMIT 1").format(t)).fetchone()
    seq, prev = (1, GENESIS_PREV) if last is None else (last[0] + 1, last[1])
    row = make_row(key, seq, ts or _now(), actor, event_type, payload_text, prev)
    conn.execute(sql.SQL("INSERT INTO {} VALUES (%s,%s,%s,%s,%s,%s,%s,%s)").format(t), row)
    conn.commit()
    return row


def fetch_rows(conn, table=DEFAULT_TABLE):
    """All rows in seq order."""
    cur = conn.execute(sql.SQL(
        "SELECT seq, ts, actor, event_type, payload, prev_hash, entry_hash, sig FROM {} ORDER BY seq").format(_table(table)))
    return [tuple(r) for r in cur.fetchall()]


# ---------- anchors ----------

def write_anchor(row, key, anchors_dir=None):
    """Pin one row in a write-once, read-only file anchors_dir/<seq>.json (never holds the key)."""
    d = Path(anchors_dir or DEFAULT_ANCHORS)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{row[0]}.json"
    text = json.dumps({"seq": row[0], "entry_hash": row[6], "key_fingerprint": key_fingerprint(key)},
                      sort_keys=True, indent=1) + "\n"
    try:
        f = open(path, "x", encoding="ascii", newline="\n")       # T-089: LF on every system, so the file bytes never depend on Windows
    except FileExistsError as e:
        raise LedgerError(f"anchor {path.name} already exists; anchors are never overwritten") from e
    with f:
        f.write(text)
    os.chmod(path, stat.S_IREAD)
    return path


def read_anchors(anchors_dir=None):
    """Return [(seq_from_filename, dict or None, path)] sorted by seq; None = unreadable."""
    d = Path(anchors_dir or DEFAULT_ANCHORS)
    out = []
    for p in d.glob("*.json") if d.is_dir() else []:
        if not p.stem.isdigit():
            continue
        try:
            data = json.loads(p.read_text(encoding="ascii"))
            if not isinstance(data, dict):
                data = None
        except (ValueError, OSError):
            data = None
        out.append((int(p.stem), data, p))
    return sorted(out, key=lambda x: x[0])


# ---------- verify ----------

def verify_rows(rows, key):
    """Check every row in order. Returns None if clean, else (seq, reason, message) of the first bad one."""
    expected_seq, prev = 1, GENESIS_PREV
    for row in rows:
        seq, ts, actor, event_type, payload, prev_hash, entry_hash, sig = row
        if seq != expected_seq:
            return seq, SEQ_GAP, f"expected seq {expected_seq} but found {seq} (a row is missing, added or out of order)"
        if prev_hash != prev:
            return seq, LINK_BROKEN, "prev_hash does not equal the entry_hash of the row before (rows reordered or replaced)"
        try:
            parse_payload_strict(payload)
        except LedgerError as e:
            return seq, BAD_PAYLOAD, f"payload refused: {e}"
        if compute_hash(prev_hash, seq, ts, actor, event_type, payload) != entry_hash:
            return seq, HASH_MISMATCH, "entry_hash does not match the row's own fields (row was edited)"
        if not hmac.compare_digest(sign(key, entry_hash), sig):
            return seq, SIG_MISMATCH, "signature does not match (wrong key, or hash recomputed without the key)"
        expected_seq, prev = seq + 1, entry_hash
    return None


def verify_anchors(rows, key, anchors_dir=None):
    """Every anchor must match its row and this key. Returns None if clean, else (seq, reason, message)."""
    anchors = read_anchors(anchors_dir)
    if not anchors:
        return None, "no anchor files found: the chain is not pinned"
    by_seq = {r[0]: r for r in rows}
    for seq, data, path in anchors:
        if data is None or data.get("seq") != seq or "entry_hash" not in data or "key_fingerprint" not in data:
            return (seq, ANCHOR_BAD, f"anchor file {path.name} cannot be read or is malformed"), ""
        row = by_seq.get(seq)
        if row is None:
            return (seq, ANCHOR_ROW_MISSING, f"anchor {path.name} pins seq {seq} but that row is gone (tail deleted?)"), ""
        if data["entry_hash"] != row[6]:
            return (seq, ANCHOR_MISMATCH, f"anchor {path.name} entry_hash differs from the row (row or anchor changed)"), ""
    return None, ""


def wrong_key_anchor(key, anchors_dir=None):
    """If an anchor was made with another key, return (seq, WRONG_KEY, message); else None."""
    fp = key_fingerprint(key)
    for seq, data, path in read_anchors(anchors_dir):
        if data is not None and data.get("key_fingerprint", fp) != fp:
            return seq, WRONG_KEY, f"anchor {path.name} was made with a different key than the one given"
    return None


def verify(conn, key, table=DEFAULT_TABLE, anchors_dir=None):
    """Full check: rows, then anchors. Result.ok only if everything is clean."""
    rows = fetch_rows(conn, table)
    if not rows:
        return Result(False, None, EMPTY, "the ledger has no rows")
    bad = wrong_key_anchor(key, anchors_dir) or verify_rows(rows, key)
    if bad:
        return Result(False, bad[0], bad[1], bad[2], len(rows))
    bad, note = verify_anchors(rows, key, anchors_dir)
    if bad is None and note:
        return Result(False, None, NO_ANCHOR, note, len(rows))
    if bad:
        return Result(False, bad[0], bad[1], bad[2], len(rows))
    return Result(True, None, "", "all rows, signatures and anchors are clean", len(rows),
                  len(read_anchors(anchors_dir)))


# ---------- commands ----------

def init(conn, table=DEFAULT_TABLE, key_file=None, anchors_dir=None):
    """Create key (once), table, genesis row and its anchor. Refuses to run twice."""
    key = load_key(key_file, create=True)
    ensure_table(conn, table)
    if fetch_rows(conn, table):
        raise LedgerError(f"table {table} already has rows; init runs once")
    row = append(conn, key, "system", "genesis", {"note": "ledger created"}, table)
    write_anchor(row, key, anchors_dir)
    return row


def anchor(conn, table=DEFAULT_TABLE, key_file=None, anchors_dir=None):
    """Pin the newest row, but only if the whole chain verifies first."""
    key = load_key(key_file)
    res = verify(conn, key, table, anchors_dir)
    if not res.ok:
        raise LedgerError(f"chain is not clean, not anchoring: seq {res.seq} {res.reason}: {res.message}")
    rows = fetch_rows(conn, table)
    return write_anchor(rows[-1], key, anchors_dir)
