# Dossier view (T-089, C4.5)

**Local demo, not a validated system.** One web page that shows the dossier as a tree. It uses only `GET /dossier` of the local API (docs/API.md). Section editing is described below (T-090) and the evidence panel (T-092, C4.7).

## In plain words
Each row is a Module, a section (2.3, 3.2.P.5 ...) or the newest run of a section. Each row shows:
- **Status chip:** `Blocked`, `Needs review` or `Approved`. Rows are sorted blockers first (Blocked, then Needs review, then Approved) at every level.
- **Proof bar:** numbers traced to a source / numbers in the document, e.g. `65/66 (98.5%)`.
- **Checks:** checks passed / checks run, e.g. `10/11`.
- **Owner:** printed name of the last `author` or `approve` signer, else `unassigned`.
- **Blockers:** reason codes, e.g. `UNTRACED_NUMBERS`.

A parent shows the worst status of its children and the summed scores.

## Who works out what
Python only (`ectd_engine/api/dossier.py`). The page never adds, divides or rounds: it prints the strings the API sends and uses the API's percent text as the bar width. All values are strings, no floats.

| Status | Rule (newest run of the section) |
|---|---|
| BLOCKED | `verify --run` fails (edited docx, failed or unfinished run ...), or any validator gate failed (`GATE_B_FAILED` ...), or the cross-check failed (`CROSSCHECK_FAIL`), or a number is not traced (`UNTRACED_NUMBERS`) |
| NEEDS_REVIEW | verified, nothing blocked, but no valid `approve` signature for the current docx (`/approval` is false) |
| APPROVED | `/approval` is true |

- Proof score = `traced / traced_total` of the run's CROSSCHECK event (runs without a source trace use matched / checked numbers). Percent = exact Decimal, one place, half-up; no numbers = `n/a`.
- Checks = gates passed + cross-check passed + `verify --run` passed, out of (number of gates + 2).
- Which section a run belongs to: from the rendered file name (`M23.docx` = 2.3). Only the 2.3 writer exists today, so only Module 2 / 2.3 appears. Module 3 sections show up when their writers write runs (add the file stem to `SECTION_OF_STEM` in `dossier.py`).

## Section workspace (T-090, C4.6)
Click **Open** on a section row and the page shows that section's newest run: the rendered text on a serif "paper" canvas in a Tiptap editor, an outline (headings) and a checklist on the left. Calls: `GET /sections/{run_id}/doc` and `POST /sections/{run_id}/draft-text` (docs/API.md style, local only). Not in this task: evidence panel / click-to-source (C4.7), signing changes.

**Every number is a locked fact chip** (a node that is `atom`: no cursor inside). While a chip is selected, typing, pasting and printable keys do nothing. Backspace/Delete remove the WHOLE chip; the check then answers `CHIP_REMOVED` and the page shows "Chip removed (blocker)". **A chip is a pointer, never a value (T-091).** The page sends a chip as `{t:"chip", fact_id}` and nothing else; a number with no fact id goes as plain text (its digits are then checked). The API answers 400 to any chip with a `value`, `state`, `unit` or other field, and to a chip with no fact id (nothing is saved). Saved drafts (`draft_text.json`, `draft_text.txt`) hold `[[fact_id]]` only; a reader fills the value from the run's fact store (`section_doc.fill_values`), so a forged value cannot live in a file. The chips must be the run's chips: same fact ids, same count, same order, else the check fails with `CHIP_REMOVED`, `CHIP_DUPLICATED` or `CHIP_ORDER_CHANGED`; a fact id that is not one of the run's gives `UNKNOWN_FACT`. **Limits:** a body over 200 KB, or over 500 parts in all, is 413 (decided before the JSON is parsed or any run file is read).

| Chip state | Decided by Python when | Colour |
|---|---|---|
| VERIFIED | shown value = fact store of the run = cross-check MATCH | green |
| MISMATCH | shown value differs from the store, the cross-check FAILed it or never traced it, or the fact id is not in the store | red |
| UNTRACED | no fact id (a number with no span, or plain text digits) | orange |
| STALE | the fact store of NOW holds another value than the run used (a fact that cannot be found now is not called stale; if the store cannot be read, nothing is stale) | yellow |
| HUMAN_REVIEW | the number sits in a block that starts `HUMAN REVIEW REQUIRED:` and has no worse state | purple |
| DRAFT_UNCHECKED (T-093, only in `draft-text` answers) | a chip of an edited draft: the value is read from the store, but the run's `crosscheck.csv` has no MATCH row for that fact and value (the cross-check never traced it) | amber, never green; listed in the checklist counts |

Order when several apply: UNTRACED, MISMATCH, STALE, HUMAN_REVIEW, DRAFT_UNCHECKED, VERIFIED. **Green means checked by an independent second path (T-093):** a draft chip is VERIFIED only if the run's cross-check has a MATCH row for that fact and value; a FAIL row for the fact gives MISMATCH; no row gives DRAFT_UNCHECKED. Reading the value from the store is not a check. The page only maps a state name to a colour; it never works out a state. **Checklist counts (T-094)** come from the view that is shown: the run's own document until a draft answer arrives, then the `chips` of the last draft answer (so DRAFT_UNCHECKED is counted after a fix click). The page only counts the states the API sent.

**Typed digits.** After each edit (350 ms pause) the page sends the text with `dry_run: true`. The API runs the writer's own digit rule (`render/numbers.find_numbers`, number words included) and answers the positions; the page underlines them. No digit rule exists in JavaScript. A chip with no fact id counts as typed text. Offsets count a chip as one character; positions are counted in Python characters, so text outside the basic plane could shift a mark.

**Save as new draft** (`dry_run: false`): writes `drafts/<run_id>/edit_<n>/draft_text.json` and `draft_text.txt` (chips written `[[label]]`, the writer's placeholder name), always a NEW folder, never inside a run folder. It does not touch the run, the ledger or any signature (signing = C4.9). The verdict (`PASS`/`FAIL`, problem codes) comes back and is shown. The check is the digit rule + the validator's `FORBIDDEN` form rule + the chip rules; the full per-unit writer gates (pattern and vocabulary) need the writer's task objects, which a run folder does not keep, so they do not run on edited text yet.

**Dossier fix.** A run whose docx stem is not in `SECTION_OF_STEM` is shown as section `UNMAPPED` (module "Unmapped runs") with blocker `UNMAPPED_SECTION`; it is never placed under 2.3. Only the newest unmapped run is listed.

**Guard.** `npm run test|build|dev|lint` is allowed only while `web/package.json` scripts equal the strings pinned in `tools/bash_guard.py` (`NPM_SCRIPT_PINS`). Changing a script needs a task card that changes the pin. Since T-091 `npm ci` and every `npm run X` are also refused unless `scripts` holds ONLY those 4 names (any `pre*`/`post*`/`install`/`prepare`/other script is refused) and `package.json` has no `allowScripts` or `overrides` key; `npm ci` also needs all 4 values pinned.

CORS now also allows `POST` with `Content-Type`, still only from the two dev origins.

### Sign-off box (T-106, C4.9)
Under the checklist, the workspace asks `GET /sign-blockers/{run_id}` and shows the answer. **The Sign button is disabled while the server lists any reason**; each reason is shown as its code and message (`CHIP_MISMATCH`, `REVIEW_OPEN`, `DOCX_CHANGED` ...; list in docs/API.md). The page works out nothing: a red chip in the text does not switch the button off and a clean-looking text does not switch it on (a test shows both), an answer that is not a sign-off check keeps the button off ("Sign stays off"), and a server that says `can_sign` but also lists a reason is still disabled. When the list is empty the button opens a small form (user id, password, meaning); `POST /sign` is sent with the record hash the server gave and nothing about checks, the password field is emptied after every try, and the box asks the server again afterwards. A refusal (409) shows the server's own words. After a good sign the box says where the export was written (`export/<run_id>/`) or why it was not. T-107: the page shows the two new reasons (`DRAFT_NEWER_THAN_DOCX` now decided by ledger order, `DRAFT_NOT_IN_LEDGER`) like any other; nothing in the page changed. The highlight check (evidence panel) now also says `CONDITION` or `ATTRIBUTE` when the row's own condition or attribute cell is another label than the fact's: spaces, case and the degree sign are ignored (`25 °C/60% RH` = `25C/60%RH`), a substring is not equal; spec rows are not compared this way.

## Evidence panel (T-092, C4.7)
Click a chip (or arrow onto it): a side panel opens with where the number comes from. Every chip state can be opened. Calls: `GET /evidence/{fact_id}?run_id=` and `GET /evidence-file/{pdf id}` (local only, GET).
- **CSV source:** the file name, the row number and the exact row as a one-row table; the cell the number was read from is highlighted (yellow). Column: `value`; `limit` for a limit read from the limit column (the cell `NMT 0.50` equals the fact `0.50`; only the limit-kind word is ignored); `condition` for a temperature read from the condition text (`20-25C CRT` -> 20 and 25, the row of `expiry_period_proposed` is shown); a lowest/highest result (`M23-STAT|...|min`) shows the stability row it was picked from. **Highlight check (T-093):** every answer carries `check` (`PASS` or `CHECK_FAILED`, never null) and `check_reason`. A `value` cell must be string-equal to the fact's value; a `limit` cell must be string-equal after dropping ONE allowlisted word (`NLT`, `NMT`, `NLT.`, `NMT.`, `not less than`, `not more than`; any other word, e.g. `min. 80`, fails); a `condition` or `attribute` cell must full-match a pattern (`20-25C CRT`, `Dissolution (15 min)`) and give exactly the chip's value (storage_low = first number, storage_high = second, time point = the minutes). **Meaning checks (T-094):** the check also gets the fact row. Limit: the word is mapped by an allowlist to a direction (`NLT` / `not less than` = min, `NMT` / `not more than` = max) and must equal the fact's `limit_kind`, else `CHECK_FAILED` with reason `LIMIT_DIRECTION` (a bare number, or an unknown kind, fails too when the fact has a kind). Attribute: the name before `(` must equal the fact's attribute name exactly, case as stored, else `ATTRIBUTE`. Condition: low must not be above high (`CONDITION_ORDER`), and the word after `C` must equal the fact's condition label and be present when the fact has one (`CONDITION`). The reason text starts with its code. A cell that cannot be read is `CHECK_FAILED`. `cell_equals_fact` stays for value/limit cells. The panel only shows the result. An unknown fact id is echoed in the 404 for at most 64 characters.
- **PDF source:** PDF.js (`pdfjs-dist` 5.4.149, exact pin; the worker file is bundled by Vite, no CDN, no network address) draws the page and, if the fact stores a box (`bbox` = `x0,y0,x1,y1` in PDF points, top-left origin), a red frame. No box stored today: the API says `"box": null` and the panel says "page only, no box stored". A box is never guessed.
- **No source:** a chip without a fact id (UNTRACED) shows "No source"; so does a fact whose file is not on the list (`kind: none`).
- **Files are chosen by id, never by path.** CSVs: `finerenone_stability.csv`, `lek_spec.csv`. PDFs: the ids of `ectd_engine.knowledge.chunk.DOCS` (`Q3B_R2` ...). A query other than `run_id`, a `run_id` or file id with other characters, = 400. Nothing outside the list can be opened.
- **SOURCE_CHANGED (409):** a CSV is checked against the sha256 in the fact's `doc_version`; a PDF against the sha256 in `data/public/SOURCES.md`. A changed file is refused, for the evidence and for the PDF bytes, and the panel says "Source changed".
- **One-click fix:** on a MISMATCH chip the panel offers **Use source value**. It sends the same `draft-text` request as "Save as new draft" (chips = fact ids only, `dry_run` false). The API saves a NEW draft and answers `chips`: for each chip the value READ FROM THE RUN'S FACT STORE and a state (MISMATCH if the fact is not in the run, STALE if the store of now differs, HUMAN_REVIEW in the review route, DRAFT_UNCHECKED if the run's cross-check has no MATCH row for it, MISMATCH if it has a FAIL row, else VERIFIED). The page puts the API's value into the chip. No value ever travels from the browser. The cross-check is not run again on a draft; a fixed chip is green only if the run's own cross-check already traced that fact and value (T-093), so a chip whose number was wrong in the run (FAIL row) stays MISMATCH and a value the run never showed is amber.
- **Typed `[[` or `]]`** in a text part = 400 `TOKEN_IN_TEXT` (the saved file marks chips with them). A body that is nested too deeply (`RecursionError`) = 400, never 500.
- Not in this task: signing, the ledger (a draft is never written to it).

## Start it
```
python -m ectd_engine.api serve                  # the API, http://127.0.0.1:8087 (Postgres and the ledger key needed, see docs/API.md)
npm --prefix web ci                              # once: install the pinned packages from package-lock.json
npm --prefix web run dev                         # the page, http://127.0.0.1:5173
```
Other commands: `npm --prefix web run test` (Vitest), `npm --prefix web run build`, `npm --prefix web run lint` (type check). The API base can be changed with `VITE_API_BASE` (default `http://127.0.0.1:8087`).

The API allows cross-origin calls (CORS) only from `http://127.0.0.1:5173` and `http://localhost:5173` (GET, plus POST for the editor's draft check).

## Review queue page (T-095)
"Review queue" in an opened section starts a session: you sign in with your user id and password (T-096; the same check and lock-out as signing; the page clears the password once the API has checked it, and a refused sign-in shows the API's message and no list). The list holds only items that need a human, riskiest first (the page sorts by the API's `risk`, nothing else). A normal item shows its value, Accept and Reject. A **blind** item shows only where to look (file, row/page) and an empty box: type the value from the source, "Check entry" asks the API, and Accept stays off until it matches. When every item has a decision, "Finish review" shows "Challenges caught n/k · Wrong rejections n/m · PASS or FAIL" exactly as the API sent it (never which items; the page works out no result). While a session is open no page gets a value for the session's items from any route except `/evidence`, `/sources` and the review page's own `/review` calls (one middleware sends `null`, T-097): the review page and the source panel are the only places to see them. **T-098:** the page now names every item by the opaque ref in `item_id` (new in each session, no `fact_id` anywhere; every request sends that ref), and signing in again closes your older session. An item whose value could be read from its label or place is shown with its value instead of blind. Endpoints and the risk table: docs/API.md. **T-099:** a review must be assigned first (an admin runs `python -m ectd_engine.api.review assign --run R --user U`); signing in without one shows the API's message and no list. From the assignment until the finish the values are hidden everywhere. "Finish review" now shows only "Review finished: PASS" or "FAIL" (no counts); a retry needs a new assignment. Vitest: queue sorted, blind field shows no value, wrong entry keeps Accept off, empty queue, finish shows no counts, sign-in without an assignment.

**T-100 (review queue page):** a value that is due for review is hidden everywhere (document, facts, run list) from the moment the queue is built until a finished review covers it, not only during a session; if the server cannot read the ledger it answers 503 and the page shows that message. A second sign-in under the same assignment replaces the first session: the older one can no longer finish or show a result, and blind entries already tried still count (a lock stays). The page changed nothing: it still shows only the API's PASS or FAIL.

**T-101 (review queue page):** the page changed nothing. If a run's queue cannot be built the server answers 503 on every request until it can (the page shows that message). `retire --run R` ends the wait for a run nobody will review (see docs/API.md).

### Known limits (traps vs bots, T-101)
**T-105 status: measured; one gate, on the trap-maker.** How real the planted values look to a bot that sees only the page is a known, written-down limit, not a pass/fail test. Both tables below come from one fresh run (T-105: 300 seeds, 900 planted values per mix, wrong values always real store values of the same unit). The one gate is the planted bad generator. It is plugged into the code the app really calls (`ReviewStore._plan` with `_page_real` replaced by the bad generator; the real `_page_pick`, the page matching, stays on; the test checks each was called). Rule: the worst bot's gap on the bad traps must be at least 10 points above its gap on the real traps of the same 120 seeds. Measured on the 1-in-6 mix: real traps +21.2 (last digit not 0 or 5); traps from inside the range +52.3 (not at the edge), a difference of +31.2; traps with a fake last digit 3 +78.3 (last digit not 0 or 5), a difference of +57.2. Calls per gate run: `_plan` 120, `_page_real` 2040, `_page_pick` 1800. A third test uses the real generator as the "bad" one: its difference is +0.0 and the gate goes red, so the gate can fail. (Before T-105 the gate replaced a function the app does not call, so it passed whatever the traps were.) Run: `python -m pytest tests/test_api_review_t101.py -s -k "PageGroup"`.

**(T-103 text, kept for the reason:) the gate was STILL NOT met (the table below is the T-103 run: every wrong value is a real fact-store value of the same unit, drawn with odds fitted to the real items' look rates).** Why it cannot be met on this data: the run's fact store holds only about 19 values with a `%` unit, so an item has about 14 real candidates; of the 211 (item, value) pairs only 7% lie at an end of their page group while real items sit at an end 57% of the time, and only 33% end in 0 or 5 against 64% for real items. The fit hits its limit (e**14) and cannot reach those rates, so "not at the edge" and "last digit not 0 or 5" stay 19 to 21 points over. A bigger fact store, or a card that allows another source of real values, is the way out. The table below is that run; the older T-102 table is replaced.

**(T-102 text, kept for the setup:)** Real run's document, all 30 chips forced into the queue, 300 seeds, 900 planted values, on two mixes: the 1-in-6 mix (about 1 fact in 6 has a failing source check, 7% blind) and the app's own mix (the check `app.review_check` runs: 0% blind on this run). A **page-only** bot sees only the values the page shows for the other items with the same unit. **Measured** (T-104 on): the catch rate is compared with the normal flag rate, for the bot and for its opposite (the table shows the bot; its opposite has the same gap with the sign changed). A gap above 5 points is a known limit; no test is red for it.

| Page-only bot (measured, T-105 run) | 1-in-6 mix: catches / flags / gap | App mix: catches / flags / gap |
|---|---|---|
| not at the edge | 48.6% / 28.1% / +20.4 | 54.0% / 35.1% / +18.9 |
| repeats a shown value | 48.6% / 56.7% / -8.1 | 49.2% / 51.3% / -2.1 |
| never repeats | 51.4% / 43.3% / +8.1 | 50.8% / 48.7% / +2.1 |
| nearest the median | 37.8% / 39.4% / -1.6 | 31.8% / 23.5% / +8.3 |
| unseen last digit | 41.4% / 33.0% / +8.4 | 30.7% / 32.2% / -1.6 |
| in the biggest gap | 18.7% / 14.7% / +3.9 | 13.3% / 15.1% / -1.8 |
| odd decimals or more than 3 MAD from the median | 9.4% / 16.1% / -6.7 | 5.2% / 15.0% / -9.8 |
| too close to a neighbour | 2.2% / 0.0% / +2.2 | 10.6% / 5.1% / +5.4 |
| too far from every value | 12.8% / 10.6% / +2.1 | 9.8% / 17.2% / -7.4 |
| last digit not 0 or 5 | 43.8% / 23.0% / +20.8 | 28.7% / 22.9% / +5.7 |

(Each bot also has an opposite bot; its gap is the same with the sign changed. The 1-in-6 mix has 4527 normal items, the app mix 5100. The largest gaps are "not at the edge" (+20 / +19) and "last digit not 0 or 5" (+21 / +6).)

What was tried (so the next card does not repeat it): candidates from real values of the same unit, strict priority scoring, whole-look matching (worse: +17 to +24), real values only (worse: planted values repeat too often and never fall in the biggest gap). T-103: real values only again, now with exact-look matching (worse, +41: only the items at an end can match) and with odds fitted per look feature (the table above: best of the real-only tries, still 6 bots over the bar per mix, and 10 older tests whose fixtures have no real values of their own now plant nothing). The T-102 table (5 bots over) was a little better. The shown table is the best measured state. The cause is that real normal values end in 0 or 5 about 75% of the time and are rarely close to a neighbour; a made-up value near the true one is not.

**Measured only, no gate** (these bots use what only the server knows; each is a real way to tell a trap, and the numbers are the honest state; 1-in-6 mix, same T-105 run):

| Bot | Catches planted | Flags normal | Difference |
|---|---|---|---|
| family grouping: odd decimals + 3xMAD | 23.4% | 26.0% | -2.6 |
| family grouping: nearest the median | 19.1% | 0.0% | +19.1 |
| family grouping: never repeats / always repeats | 0.0% / 100.0% | 29.0% / 71.0% | -29.0 / +29.0 |
| family grouping: nearest sibling too close / too far | 0.0% / 0.0% | 0.0% / 21.7% | +0.0 / -21.7 |
| family grouping: unseen last digit | 0.0% | 0.0% | +0.0 |
| family grouping: low/high at the edge / not at the edge | 51.9% / 48.1% | 76.7% / 23.3% | -24.8 / +24.8 |
| `/facts` history: outside what `/facts` still shows | 70.0% | 89.0% | -19.0 |
| logistic, trained on half the items (way 1 / way 2) | 17.5% / 23.7% | 70.6% / 58.2% | -53.0 / -34.4 |
| item id (the value the item showed most often over earlier sessions) | 100.0% | 0.0% | +100.0 |

What this means (T-102 text: only partly true; several page-only bots above show a gap of more than 5 points on one or both mixes; these are measured, see the table): the traps look like real items to the simple page-only bots (edge, repeats, median, digits, gap) but not yet to the last-digit, closeness and spread bots. Someone who knows which results belong to the same attribute (the server's grouping) or who has seen the same user's earlier sessions (the traps are fixed per user, so this needs another user's session) can still tell traps apart; the last row is that attack in its simplest form. Planted-error check (T-105): with a bad generator that always draws inside the range (the real page matching still on), the most telling page-only bot is +52.3 points against +21.2 on the real traps, so the gate can fail. Printed by `python -m pytest tests/test_api_review_t101.py -s -k PageGroup`.

## Limits, said plainly
- No login on the read calls (localhost only), same as the rest of the API.
- Status reflects the newest run per section only; older runs are not listed.
- The page does not refresh by itself: reload it after a run or a signature.
- `npm ci` runs the install scripts of the pinned packages; `package-lock.json` is committed so the same versions come every time.
