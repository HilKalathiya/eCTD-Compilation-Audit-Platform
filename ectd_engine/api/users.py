"""API users: a Postgres table with scrypt password hashes (standard library only); users are made by the command line, never through the API."""
import hashlib
import hmac
import os
import re
from datetime import datetime, timezone

from psycopg import sql

DEFAULT_USERS_TABLE = "api_users"
_TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")
_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
SCRYPT_N, SCRYPT_R, SCRYPT_P, DKLEN = 2 ** 14, 8, 1, 32
MIN_PASSWORD = 8
MAX_PASSWORD = 1024        # T-088: longer passwords are refused before any hashing (hashing a huge text is a cheap way to slow the server)


class UserError(Exception):
    """Something the user store refuses (bad id, short password, id already taken, bad table name)."""


def _t(name):
    if not _TABLE_RE.match(name):
        raise UserError(f"bad table name: {name!r}")
    return sql.Identifier(name)


def ensure_table(conn, table=DEFAULT_USERS_TABLE):
    """Create the users table (user id, printed name, salt, scrypt settings, hash, created time). No plain password column exists."""
    conn.execute(sql.SQL(
        "CREATE TABLE IF NOT EXISTS {} (user_id text PRIMARY KEY, printed_name text NOT NULL, salt text NOT NULL, "
        "n integer NOT NULL, r integer NOT NULL, p integer NOT NULL, pw_hash text NOT NULL, created_at text NOT NULL)").format(_t(table)))
    conn.commit()


def drop_table(conn, table):
    """Remove a (test) users table."""
    conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(_t(table)))
    conn.commit()


def _scrypt(password, salt, n, r, p):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=DKLEN, maxmem=128 * n * r * 2).hex()


def add_user(conn, user_id, printed_name, password, table=DEFAULT_USERS_TABLE):
    """Make one user. The password is hashed with a fresh random salt and then forgotten."""
    if not _ID_RE.match(user_id or ""):
        raise UserError("user id: 1-40 characters from letters, digits . _ -")
    if not (printed_name or "").strip():
        raise UserError("printed name is required (it is written next to every signature)")
    if len(password or "") < MIN_PASSWORD:
        raise UserError(f"password must have at least {MIN_PASSWORD} characters")
    if len(password) > MAX_PASSWORD:
        raise UserError(f"password must have at most {MAX_PASSWORD} characters")
    ensure_table(conn, table)
    salt = os.urandom(16)
    try:
        conn.execute(sql.SQL("INSERT INTO {} VALUES (%s,%s,%s,%s,%s,%s,%s,%s)").format(_t(table)),
                     (user_id, printed_name.strip(), salt.hex(), SCRYPT_N, SCRYPT_R, SCRYPT_P, _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P),
                      datetime.now(timezone.utc).isoformat(timespec="seconds")))
        conn.commit()
    except Exception as e:
        conn.rollback()
        if getattr(e, "sqlstate", "") == "23505":
            raise UserError(f"user {user_id} already exists") from e
        raise


_DUMMY_SALT = b"\0" * 16


def check_password(conn, user_id, password, table=DEFAULT_USERS_TABLE):
    """Return the printed name if user and password are right, else None. Costs the same time for an unknown user (a dummy hash is computed)."""
    row = conn.execute(sql.SQL("SELECT printed_name, salt, n, r, p, pw_hash FROM {} WHERE user_id = %s").format(_t(table)), (user_id or "",)).fetchone()
    if row is None:
        _scrypt(password or "", _DUMMY_SALT, SCRYPT_N, SCRYPT_R, SCRYPT_P)
        return None
    name, salt, n, r, p, stored = row
    got = _scrypt(password or "", bytes.fromhex(salt), n, r, p)
    return name if hmac.compare_digest(got, stored) else None
