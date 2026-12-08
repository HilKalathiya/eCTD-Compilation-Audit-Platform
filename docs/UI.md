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

## Limits, said plainly
- No login on the read calls (localhost only), same as the rest of the API.
- Status reflects the newest run per section only; older runs are not listed.
- The page does not refresh by itself: reload it after a run or a signature.
- `npm ci` runs the install scripts of the pinned packages; `package-lock.json` is committed so the same versions come every time.
