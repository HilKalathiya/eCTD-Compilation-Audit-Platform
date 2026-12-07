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
| `POST /review/{run}/session` `{user_id, password}` | **T-096: signs in** (same scrypt check, same 5-wrong-in-15-minutes lock-out and `SIGN_FAILED` / `SIGN_LOCKED` rows as `/sign`; an unregistered user or wrong password = 401, locked = 423, password > 1024 chars = 400). Then builds the queue and picks the hidden challenge items; answers `session_id`, `session_ref`, `items`, `count` |
| `GET /review/{run}/queue?session_id=` | the same items again (values as the session first showed them) |
| `POST /review/{run}/blind` `{session_id,item_id,typed}` | `{match, tries_left}`; compared as a string with the fact's value; the right value is never returned; 3 wrong tries lock the item (423 `BLIND_LOCKED`) |
| `POST /review/{run}/accept` / `reject` `{session_id,item_id}` | a blind item is accepted only after a matching entry (409 `BLIND_REQUIRED`) |
| `POST /review/{run}/finish` `{session_id}` | only when every item has a decision (409 `UNDECIDED_ITEMS`); answers the score (below) |
| `GET /review/{run}/summary?session_id=` | the same score, only after finish (409 `SESSION_OPEN`) |

**Queue items** (only what needs a human; empty when everything is green): a chip that is not VERIFIED (MISMATCH, UNTRACED, STALE, HUMAN_REVIEW), a highlight with `CHECK_FAILED` (or a source that cannot be shown), a value outside its limit (OOS), close to a limit (NEAR_LIMIT), or a fact marked extrapolated (`extrapolated = yes`, or "extrapolat" in its definition/attribute: no store has a field for it yet).

**Limits (T-096 fix):** a limit is checked only for the attribute it belongs to. A dissolution time point (the 15 of "Dissolution (15 min)") and a value read out of a condition text (derived = yes) are never compared with a limit (before, the 15 minutes against `NLT 80` gave a false OOS). **NEAR_LIMIT** = distance to the bound <= 5% of the spec width for a two-sided limit (`95.0-105.0` is 10.0 wide: within 0.5 of a bound), <= 5% of the bound for a one-sided limit (`NLT 80`: within 4). Decimal only. On the real latest run (`run-af661ef4fddb`) the queue is empty.

**Risk** = sum of integer weights per reason: MISMATCH 100, UNTRACED 90, OOS 85, CHECK_FAILED 80, STALE 70, HUMAN_REVIEW 60, EXTRAPOLATED 50, DRAFT_UNCHECKED 40, NEAR_LIMIT 30. Items are sorted by risk (high first), ties by item id. **Blind** = a fact item with risk >= 80: the answer holds its `location` (file, locator, page) and `value: null`.

**Challenges:** per session the server picks up to 3 non-blind fact items (never a blind one) and shows a deliberately wrong value that **looks exactly like a real one**: same decimals, same digit count, same sign and unit, moved by 1 to 50 units of its last decimal, never the true value, and plausible. **T-097: it is drawn from the item's own sibling distribution**: the other facts with the same attribute and unit (any condition or month) give a range, and the value lies inside it (and inside the spec range when the fact has one). With no sibling, or siblings that leave no room, it lies within 10% of the true value instead (a two-sided spec range replaces that band; a one-sided limit also keeps the value on the right side of the bound). Tested with an oddness bot (decimals, distance from the median) and a 3 x MAD bot over 30 sessions: the catch rate of planted values stays within 5 points of the flag rate of normal items. No x10 and no digit swap: those test the eye for oddness, not the reading of the source. The marker is a random token kept only in the server's memory: it is in no response, ledger row or log line (tested), and a challenge item has exactly the same JSON keys as any other. A fact with no same-looking wrong value (0, `9`, text) is never a challenge.

**Score (T-096):** `challenges` "caught n/k" (planted values rejected) **and** `wrong_rejections` "n/m" (normal items, whose value is the true one, that were rejected; a blind item rejected after only wrong entries does not count, because a locked item can only be rejected; one rejected with no entry tried does). `result` = `PASS` only if caught == k **and** wrong == 0. Accepting everything fails (0/k); rejecting everything fails (wrong > 0). A queue with no normal item cannot tell a careful reviewer from a reject-all one: that is a limit of the test. The answer also has `caught`, `total`, `wrong`, `normal`, `accepted`, `rejected`. Never which items were challenges.

**Masking while a session is open (T-097, local-demo protection):** ONE middleware (`mask_open_sessions` in `app.py`, rules in `review.mask_response`) runs on **every JSON answer of every route, GET and POST** while any review session is open. It turns into `null` (a) every value field (`value`, `value_text`, `month`, `number`, `numbers`, `text`, `v23`, `v32_graph`, `v32_saved`, `typed`) of an object that names a queue item (its fact id or item id), (b) a leaf equal to a queue value (a decimal or 4+ characters anywhere; a short whole number such as `36` only next to its fact id or in a value field), and (c) a text that contains a queue value as a standalone number (the MISMATCH reason, a sentence). The values are both the one the page shows and the true one. **Allow-list (`review.SHOWS_VALUES`): `/evidence/*`, `/evidence-file/*`, `/sources/*`** (where a reviewer reads the source) **and `/review/*`** (the review page itself, which shows exactly what the page needs, and holds the session id as a key). No route is named anywhere else, so a route added later is masked without a change; `tests/test_api_review.py::RouteWalk` walks `app.routes`, calls every GET route during an open session and fails on any queue value in an answer (planted: switching the mask off for `/verdicts` alone makes it fail). A finished session releases its items. This is not access control: a short whole number outside those places can still slip through (the walk is what finds it), and any local user can read the ledger and files.

**T-098 (challenges unbeatable without the source; this replaces the older lines above where they differ):**
- **One open session per user and run.** Signing in again closes the older session of that user and run (its calls then answer 409 `SESSION_FINISHED`); another user's session stays open. (A 409 on sign-in would lock a user out after a closed browser tab, and the ledger gets no new row type.)
- **The same traps every session.** Which items are planted, and their wrong values, come from a seed = HMAC-SHA256 of user id and run id under the ledger key (`Settings.review_seed` replaces it in tests only). A new session shows the same traps, so a diff bot and a majority-vote bot over 5 sessions find nothing (tested; planted: with a new seed each session both bots do find them).
- **Opaque refs.** In a session, items are named by `item_id` = `i-` + 12 random hex characters, new in every session. The answers carry no `fact_id`; an internal id is refused (404 `NO_SUCH_ITEM`). Ledger rows still hold the fact id (it is the audit trail, not a response).
- **Plausible values.** The wrong value is drawn like the siblings of its family (same attribute, unit, kind): with the siblings' repeat rate it is an existing value, otherwise a new one 1..j units from a sibling (j = the typical gap). Needs 3 siblings, else the 10% band. Four detector bots (odd decimals + 3xMAD, nearest the median, never repeats, always repeats) over 30 sessions, and over 600, catch planted values no more often than normal ones + 5 points (30 sessions: sampling noise of about 5 points is allowed on top).
- **Blind only if unreadable.** An item is blind only if its true value stands in no label, unit, item id, fact id, location or shown value (a fixpoint at session start; if it does, the item is shown with its value, not blind). A planted item is never one whose true value is readable there either.
- **Mask.** It compares numbers, not strings (98.5 = 98.50), and covers `95.0-98.5`, `98.5/99.1`, `+-98.5`, ranges, JSON numbers, forms without trailing zeros, and `text/plain` and CSV bodies. Allow-list: `/evidence/`, `/evidence-file/`, `/sources/` only. `/review/` is masked too, except the shown value of a non-blind item; a blind item never has one. `RouteWalk` (independent Decimal finder, fills every fact id and path parameter, searches every form of every queue value) fails when the "-" rule or the JSON-number rule is switched off.
- **Condition cell:** a range with no word still compares the cell's word with the fact's (`20-25C CRT` against a fact with `20-25C` fails `CONDITION`).

**T-099 (assignments, no score oracle, realistic traps; this replaces older lines above where they differ):**
- **A review is assigned.** An admin runs `python -m ectd_engine.api.review assign --run <run id> --user <user id>`; it logs `REVIEW_ASSIGNED` {run_id, user_id, assignment} (actor `admin`; 404 `NO_SUCH_RUN` if the run has no RENDER row, 400 `BAD_ID` for an unsafe id). `POST /review/{run}/session` needs an open assignment of that user and run (else 409 `NO_ASSIGNMENT` with the way to get one). An assignment stays open until a `REVIEW_CHALLENGE_RESULT` row names it: **one finished attempt per assignment**; a retry needs a new assignment, which is logged.
- **Values are hidden from the assignment until the finish**, with or without a session or a sign-in, on every route (the same one middleware). If the queue of an open assignment cannot be built, every route except the source routes answers 503 (fail closed). A session that is not finished keeps the assignment open and keeps hiding.
- **Only PASS or FAIL leaves the server.** `/finish` and `/summary` answer `{"result": "PASS"|"FAIL"}`. The counts (`caught`, `total`, `wrong`, `normal`, `misses`) are in the `REVIEW_CHALLENGE_RESULT` row and in `python -m ectd_engine.api.review report [--run R] [--user U]` (admin). `GET /runs/{id}` strips the counts from that row **always**, not only during an assignment, so a reviewer cannot read them between attempts. Score: `result` is PASS only if every planted value was rejected, no normal item was rejected, **and no blind entry was wrong** (a wrong entry counts as a miss even if the item is then rejected, so reject-after-guessing cannot be used to learn the value). `REVIEW_*` payloads in `/runs` are masked while an assignment is open.
- **Traps do not depend on the run.** Seed = HMAC-SHA256(key, "review-seed|user|hash of the queue's fact ids and true values"). A new run of the same facts shows the same traps (a re-roll bot finds nothing); other facts or another user give other traps.
- **Traps have the structure of the real data** (`_draw_like_siblings`). A true value alone at an end of its group gets a planted value at the same end; one inside the group stays inside and repeats an existing value as often as the group's members do; its place inside a gap, its distance to the nearest sibling and its last digit follow the group (a lattice such as "all multiples of 0.03" is kept; a last digit nobody else uses appears as often as it does for real members). A true value that ties at an end cannot be matched (the trap cannot be that very value): it gets a new value just past that end by a small step. Ten bots run on the facts of the **real run** (odd decimals + 3xMAD, nearest the median, never repeats, always repeats, nearest sibling too close, too far, unseen last digit, low/high not at the edge, low/high at the edge, and a logistic bot trained on half the sessions and tested on the other half), 300 sessions: each catches planted values no more than it flags normal ones + 5 points. Only groups with at least 6 other facts are judged (a smaller group is not a distribution a bot can use). The run's numbers are printed by `tests/test_api_review_t099.py -s`.
- **Mask forms:** comma decimals (`98,5`), scientific notation (`9.85e1`), dict keys (renamed `[hidden]`), numbers glued to letters (`mg98.5`), and numbers in a list (`12,24,36`). Rule switches: `MASK_RULES` (`comma`, `exponent`, `keys`, `glued`); the route walk fails when one is off.
- **Other answers are refused during an assignment:** any answer that is not JSON, `text/plain` or `text/csv` (HTML, PDF, images, ...) is 406, except on the source routes. A number cannot hide in a body the mask cannot read.
- **No reviewer table:** if the users table does not exist, sign-in and `/sign` answer 503 with the fix, not a 500. Create the table and a user with `python -m ectd_engine.api adduser --user-id <id> --name <name>` (it asks for the password and creates the table when missing; the table name is `Settings.users_table`).

**Ledger rows** (run id in the payload; they are not steps of the run, so `verify --run` ignores them like signatures): `REVIEW_ASSIGNED` {run_id, user_id, assignment} (T-099), `REVIEW_SESSION_START` {count, assignment}, `REVIEW_BLIND` {fact_id, match, typed}, `REVIEW_ACCEPT` / `REVIEW_REJECT` {item_id, fact_id}, `REVIEW_CHALLENGE_RESULT` {assignment, caught, total, wrong, normal, misses, result}. **Every REVIEW_* row carries `session_id`** = the session's public reference (`S-` + 16 hex of the sha256 of the real session id, the same as `session_ref` in the start answer), never the real id, because the real id works as a key to the session. A row never says whether an item was a challenge. Actor = the signed-in user id; the password is in no row.

Fold-in: a highlight check whose fact row has no `limit_kind` (limit cell) or no condition (condition cell) is `CHECK_FAILED` with reason `MISSING_FIELD`.
**Condition cell (T-097):** the fact's condition (its own field, else the one inside its id) is read as a range with an optional word (`20-25C CRT`: the word is compared when the fact has one) or as a plain storage condition (`25C/60%RH`, `25C CRT`: the cell's word must equal the fact's, here none, else `CONDITION`). A condition that is neither (`see protocol`) is `CHECK_FAILED` with `MISSING_FIELD`, never a pass. With no fact row given, only the cell is parsed (as before).

## Limits, said plainly
- Local demo. No identity provider, no session policy (the lock-out above is the only guessing protection; the 127.0.0.1 binding is the other), no password reset, no roles (anyone with a user may sign any meaning).
- The read endpoints need no login (localhost only).
- A signature binds to the docx hash only; html and other files are covered by `verify --run`, not by the signature.
- Someone with the ledger key and database admin rights can rewrite the chain (see docs/LEDGER.md).
