# Local API (T-087, C4.4)

**Read this first: local demo, not a validated Part 11 system. There is no identity provider and no session-timeout policy.** A password is re-typed for every signature, but nothing here has been through IQ/OQ/PQ, and a signature written here is not a legal electronic signature.

## In plain words
One door for the review screen (C4.5+) to ask for data. It reads the ledger and the saved run files, and it records e-signatures. A signature says who signed, when (UTC), what it means (`author`, `review`, `approve`), and which exact file version (the docx sha256). If the docx changes after signing, the approval stops counting.

## Start it
```
python -m ectd_engine.api adduser --user-id alice --name "Alice Example"   # asks for the password twice (hidden); never typed in the command
python -m ectd_engine.api serve                                             # http://127.0.0.1:8087 , this computer only
```
It binds to `127.0.0.1` only; there is no option to change that. Users are made only by `adduser` (never by the API). Table `api_users`: user id, printed name, random salt, scrypt settings (n=16384, r=8, p=1), scrypt hash. No plain password anywhere. Needs Postgres and the ledger key as for `python -m ectd_engine.ledger`.

## Endpoints
| Call | Answer |
|---|---|
| `GET /runs` | every run id with started time, mode, model, status (`COMPLETED`, `FAILED`, `NOT_ENDED`) |
| `GET /runs/{id}` | the run's ledger events + the `verify --run` result (`ok`, `reason`, `message`) |
| `GET /sections/{run_id}` | units with `accepted` / `rejected` (last draft), drafts asked, gates fired; totals |
| `GET /facts/{fact_id}[?run_id=]` | one fact. With `run_id`: from that run's saved graph snapshot; without: from the stability CSV + specification store |
| `GET /sources/{fact_id}[?run_id=]` | where the fact comes from: `csv_row` (file, row number, the CSV cells) or `pdf_page` (file, page) |
| `GET /verdicts/{run_id}` | VALIDATOR and CROSSCHECK events, the verify result, and the cross-check number table |
| `POST /sign` | `{run_id, record_sha256, meaning, user_id, password}` -> writes a `SIGNATURE` ledger event |
| `GET /approval/{run_id}` | `approved` true/false, why, `signatures` (only those for the current record: seq, user, meaning, time), approvers, stale count, verify result |

Every value is a string (or null), never a float; ledger counts that are ints stay ints.

## POST /sign, in order
1. `meaning` must be `author`, `review` or `approve` (else 400). A password longer than 1024 characters is refused with 400 **before any hashing** (`adduser` refuses it too).
2. **Lock-out (T-088):** 5 wrong passwords for one user id within 15 minutes lock that user for 15 minutes. Locked = 423 even with the right password (the password is not looked at). The 5th wrong attempt itself answers 423; attempts 1-4 answer 401. Each wrong attempt writes a `SIGN_FAILED` ledger row (`user_id`, `reason` = `BAD_USER_OR_PASSWORD`, `attempt`), the lock writes `SIGN_LOCKED`; never the password. An unknown user id is counted and locked the same way (so the answer does not tell whether a user exists); an id that is not a plain id is written as `(invalid id)`. The count is read from the ledger, so a server restart forgets nothing; a good signature clears the count. Attempts made while locked write no new rows.
3. The password is checked **every time** against the scrypt hash (else 401; same answer for an unknown user).
4. The run must exist and have a RENDER (404 / 409).
5. `record_sha256` must equal the docx sha256 in that run's RENDER **and** the sha256 of the docx on disk now (else 409, nothing written).
6. `verify --run` must pass for that run now (else 409 with its reason, e.g. `RUN_INCOMPLETE` for a FAILED run, `GRAPH_MISMATCH`, `RENDER_MISMATCH`). A signature on a broken or changed record is never written. The row is written with actor = user id and payload `user_id, printed_name, meaning, record_sha256, signed_at_utc, run_id`, then anchored at once. **No password, no hash, no salt in the ledger or in any answer or log.** A 422 for a bad body lists only where and what, never the input.

Signing is not blocked by the content rules beyond `verify --run` (full rules come in C4.9).

## GET /approval, the rule
`approved` only if (1) `verify --run` passes for the run now (chain, anchors, files unchanged), and (2) at least one `approve` SIGNATURE names the **current** docx sha256. The same user signing `approve` twice is one approval (`approval_count` counts people). A signature for an older hash is `stale` and never counts.

| Planted case (tests/test_api.py) | Result |
|---|---|
| (a) no signature | not approved, `NO_APPROVE_SIGNATURE` |
| (b) wrong password | 401, nothing written |
| (c) unknown meaning | 400, nothing written |
| (d) record hash of an older / edited docx | 409, nothing written |
| (e) docx edited after signing | approved flips to false, verify `RENDER_MISMATCH`; restored = true again |
| (f) SIGNATURE row edited in the database | false, verify `HASH_MISMATCH` |
| (g) same user `approve` twice | `approval_count` "1" |
| (h) password in any answer, log, ledger row or user row | test fails (and the leak check is itself shown to fire) |

T-088 planted cases (`tests/test_api_t088.py`): sign a FAILED run, an unfinished run, an old hash, a docx edited after the run, a deleted docx, a changed graph snapshot: all 409, no row. 5 wrong passwords then the right one: 423, with 5 `SIGN_FAILED` + 1 `SIGN_LOCKED` rows. A 5000-character password: 400, nothing hashed, nothing written. A CRLF-converted `graph_snapshot.json`: `verify --run` gives `GRAPH_MISMATCH`.

## Review queue (T-095)
A review **session** is kept in server memory (lost when the server restarts). All logic is in `ectd_engine/api/review.py`; the page only sorts and shows.

| Call | What it does |
|---|---|
| `POST /review/{run}/session` `{user_id}` | builds the queue and picks the hidden challenge items; answers `session_id`, `items`, `count` |
| `GET /review/{run}/queue?session_id=` | the same items again (values as the session first showed them) |
| `POST /review/{run}/blind` `{session_id,item_id,typed}` | `{match, tries_left}`; compared as a string with the fact's value; the right value is never returned; 3 wrong tries lock the item (423 `BLIND_LOCKED`) |
| `POST /review/{run}/accept` / `reject` `{session_id,item_id}` | a blind item is accepted only after a matching entry (409 `BLIND_REQUIRED`) |
| `POST /review/{run}/finish` `{session_id}` | only when every item has a decision (409 `UNDECIDED_ITEMS`); answers `challenges` "n/m" |
| `GET /review/{run}/summary?session_id=` | the same summary, only after finish (409 `SESSION_OPEN`) |

**Queue items** (only what needs a human; empty when everything is green): a chip that is not VERIFIED (MISMATCH, UNTRACED, STALE, HUMAN_REVIEW), a highlight with `CHECK_FAILED` (or a source that cannot be shown), a value outside its limit (OOS), within 5% of a limit (NEAR_LIMIT; Decimal, 4 of 80 = exactly 5% counts), or a fact marked extrapolated (`extrapolated = yes`, or "extrapolat" in its definition/attribute: no store has a field for it yet).

**Risk** = sum of integer weights per reason: MISMATCH 100, UNTRACED 90, OOS 85, CHECK_FAILED 80, STALE 70, HUMAN_REVIEW 60, EXTRAPOLATED 50, DRAFT_UNCHECKED 40, NEAR_LIMIT 30. Items are sorted by risk (high first), ties by item id. **Blind** = a fact item with risk >= 80: the answer holds its `location` (file, locator, page) and `value: null`.

**Challenges:** per session the server picks up to 3 non-blind fact items (never a blind one) and shows a deliberately wrong value from a perturbation table (last digit +1, first two digits swapped, decimal point moved). The marker is a random token kept only in the server's memory: it is in no response, ledger row or log line (tested), and a challenge item has exactly the same JSON keys as any other. Accepting a challenge fails it; rejecting it catches it. The summary says only "caught n/m".

**Ledger rows** (run id in the payload; they are not steps of the run, so `verify --run` ignores them like signatures): `REVIEW_BLIND` {fact_id, match, typed}, `REVIEW_ACCEPT` / `REVIEW_REJECT` {item_id, fact_id}, `REVIEW_CHALLENGE_RESULT` {session_id, caught, total}. A row never says whether an item was a challenge. Actor = the user id typed at session start (no password: signing is unchanged and still re-checks the password).

Fold-in: a highlight check whose fact row has no `limit_kind` (limit cell) or no condition (condition cell) is `CHECK_FAILED` with reason `MISSING_FIELD`.

## Limits, said plainly
- Local demo. No identity provider, no session policy (the lock-out above is the only guessing protection; the 127.0.0.1 binding is the other), no password reset, no roles (anyone with a user may sign any meaning).
- The read endpoints need no login (localhost only).
- A signature binds to the docx hash only; html and other files are covered by `verify --run`, not by the signature.
- Someone with the ledger key and database admin rights can rewrite the chain (see docs/LEDGER.md).
