# Ledger (T-080, C4.1): a tamper-evident logbook

**Read this first: this is a local stand-in for a real key service (KMS). It is NOT a validated system.** It shows the idea of a Part 11 style audit trail and catches edits, deletes and reordering. It has not gone through any validation (IQ/OQ/PQ), and nothing here is a legal electronic record or signature.

## In plain words
Every event is one row. Each row carries the SHA-256 fingerprint of the row before it, so changing one row breaks every row after it. Each row is also signed with a secret key (HMAC-SHA256) that is **not in the database**. A database admin can edit rows, but cannot make a matching signature without the key. A few **anchor files** pin the chain from outside the database, so cutting off the end of the chain is noticed too.

## What is stored
Table `ledger_entries(seq, ts, actor, event_type, payload, prev_hash, entry_hash, sig)`.
- `payload` is canonical JSON text (sorted keys, no spaces). **Floats are refused** (write numbers as strings, ints, or Decimal; Decimal is stored as a string).
- `entry_hash = SHA-256(prev_hash + canonical JSON of seq, ts, actor, event_type, payload)`. The first row (seq 1, event `genesis`) uses 64 zeros as `prev_hash`.
- `sig = HMAC-SHA256(key, entry_hash)`, standard library only.
- A database trigger refuses UPDATE, DELETE and TRUNCATE. An admin can switch a trigger off, so the trigger is a speed bump; the hashes, key and anchors are the real protection.

## Key and anchors (both outside the database)
- Key: `%USERPROFILE%\.ectd_keys\ledger.key` (change it with env `ECTD_LEDGER_KEY_FILE` or `--key-file`). Made once by `init`, never printed, never replaced. The code refuses a key path inside the repository. Do not commit it; losing it means old rows can no longer be verified.
- Anchors: `ledger_anchors/<seq>.json` = `seq`, `entry_hash`, key fingerprint (never the key). Made with exclusive-create and set read-only; the program refuses to overwrite one. `init` writes the genesis anchor; `anchor` pins the newest row (and only after the whole chain verifies).

## Commands
```
python -m ectd_engine.ledger init                                   # key (once), table, genesis row + anchor
python -m ectd_engine.ledger append --actor X --type Y --payload "{\"k\":\"v\"}"
python -m ectd_engine.ledger anchor
python -m ectd_engine.ledger verify                                 # exit 0 only if all clean
```
Options for trying it on a throw-away table: `--table NAME --anchors DIR --key-file FILE`.
`verify` checks, in order for each row: seq has no gap or reorder, `prev_hash` links, payload has no float, hash matches, signature matches; then every anchor matches its row and the key. It prints the first bad seq and a reason, and exits 1. Exit 2 = it could not run (database down, key missing).

## Reasons verify can give (each planted case in `tests/test_ledger.py` has its own)
| Planted error | Reason |
|---|---|
| (a) one payload edited | `HASH_MISMATCH` |
| (b) payload edited and hash recomputed without the key | `SIGNATURE_MISMATCH` |
| (c) a middle row deleted | `SEQ_GAP_OR_ORDER` |
| (d) tail deleted past an anchor | `ANCHOR_ROW_MISSING` |
| (e) two rows swapped | `PREV_HASH_BROKEN` |
| (f) wrong key | `WRONG_KEY` (the anchors carry the key fingerprint; checked before the rows) |
| (g) anchor overwritten / edited | refused by the program; a forced edit gives `ANCHOR_MISMATCH` |
| (h) float in payload | refused on write; a row written behind the program's back gives `BAD_PAYLOAD` |

Also tested: a clean chain of 1000 rows passes; no anchors, an empty ledger, and a damaged chain at `anchor` time all fail.

## Limits, said plainly
- Local stand-in for KMS, not a validated system (see top).
- Someone who has **both** the key file and database admin rights can rewrite the chain, and can also rewrite anchors if they can change read-only files. Real protection needs a key service and anchors stored somewhere the admin cannot reach.
- The last rows after the newest anchor can be removed without notice until the next `anchor`. Anchor often.
- The tests use throw-away tables and a random key; the real `ledger_entries` table is not created by the tests.
- **Not wired in yet**: the writer, gates and validator do not write to the ledger. That is C4.2.
